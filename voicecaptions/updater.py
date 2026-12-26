"""Looks for a new version on GitHub and gets it, but only when the person says so.

GitHub sees that somebody asks for the list of versions, and nothing else about the person or the PC.
The change of the files themselves is the work of update_helper.py.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path, PureWindowsPath

from . import update_helper as helper

# Not here: urllib and ssl. run.py needs repair() also while the files of two versions are mixed, see update_helper.py.

log = logging.getLogger("voicecaptions.updater")

API = "https://api.github.com/repos/DannyDISC/VoiceCaptions/releases?per_page=20"
RELEASES = "https://github.com/DannyDISC/VoiceCaptions/releases"
ASSET = "VoiceCaptions.zip"
TOP = "VoiceCaptions/"           # the only folder at the top of the zip
USER_AGENT = "VoiceCaptions-update/1.0"

MAX_FILES = 5_000                # limits for the zip
MAX_BYTES = 1_000_000_000
MAX_NOTES = 1500                 # characters
NEEDED = (helper.PROGRAM, "run.py", "setup.py", "python/python.exe", "voicecaptions/__init__.py",
          "voicecaptions/app.py", "voicecaptions/updater.py", "voicecaptions/update_helper.py",
          "libs/installed.txt", "libs/PySide6/plugins/platforms/qwindows.dll", "engine/bin/Release/whisper-server.exe")
PAUSES = (1, 3, 10)              # seconds before the download tries again by itself
NOTE_AFTER = 2.0                 # seconds; the window is there then
_CHUNK = 256 * 1024

BY_HAND = f"You can get the new version here: {RELEASES}"
DEVELOPER = f"This is the folder of a developer (it has a .git folder), so nothing was changed. {BY_HAND}"
NO_ACCESS = ("Windows does not let Voice Captions change files in its own folder, so nothing was changed. "
             f"Move the whole folder to another place, for example your Desktop. Or update by hand: {RELEASES}")
NO_SPACE = "There is not enough free space for the update. It needs {} MB. Make some space, then try again."
NO_ANSWER = "GitHub did not answer. Check your internet, then try again."
BUSY = "GitHub is busy. Try again in one hour."
STOPPED = "The download stopped. Check your internet, then try again. It goes on where it stopped."
WRONG_FILE = "The downloaded file was not the right one, so it was deleted. Try again."
BAD_RELEASE = f"Something is wrong with this new version, so it was not installed. Your version did not change. {BY_HAND}"
NOT_FINISHED = "The last update is not finished. Close Voice Captions and open it again first."
OTHER_COPY = "Another update is still at work in this folder. Try again in a minute."
FAILED = "The update could not be prepared. Your version did not change. Try again."


@dataclass(frozen=True)
class UpdateStatus:
    state: str           # "none" (this is the newest), "checking", "available", "downloading", "ready", "error"
    version: str = ""    # "1.4.0-dev"
    notes: str = ""      # what is new, as plain text
    size: int = 0        # bytes to download
    percent: int = 0
    message: str = ""    # simple English for the person
    asked: bool = False  # the person asked for this, so also "none" and "error" are shown


@dataclass(frozen=True)
class _Release:
    version: str
    notes: str
    url: str
    size: int
    sha256: str

    @property
    def file(self) -> str:
        return f"{self.version}-{self.sha256[:12]}.zip"


class _Stopped(Exception):
    pass


class _Problem(Exception):
    """`kind` is for the log, `message` for the person. Errors of Windows can contain private paths."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(kind)
        self.message = message


def _version_key(version: str) -> tuple[int, ...] | None:
    """1.3.0-dev comes before 1.3.0."""
    found = re.fullmatch(r"([0-9]{1,5})\.([0-9]{1,5})\.([0-9]{1,5})(-dev)?", version)
    return (*map(int, found.group(1, 2, 3)), 0 if found[4] else 1) if found else None


def plain(text: str) -> str:
    """The words of a Markdown text, without its marks."""
    text = text[:20 * MAX_NOTES].replace("\r\n", "\n")
    for marks, words in (
        (r"<!--[^>]*-->|</?[a-zA-Z][^<>]*>", ""),
        (r"!\[[^\[\]]*\]\([^()]*\)", ""),                        # pictures
        (r"\[([^\[\]]*)\]\([^()]*\)", r"\1"),                    # links
        (r"(?m)^[ \t]*(?:```|~~~).*$", ""),                      # code
        (r"(?m)^[ \t]*[-*_](?:[ \t]*[-*_]){2,}[ \t]*$", ""),     # lines between parts
        (r"(?m)^[ ]{0,3}(?:#{1,6}[ \t]+|(?:>[ \t]?)+)", ""),     # titles, quotes
        (r"(?m)^([ \t]*)[*+-][ \t]+", r"\1• "),
        (r"\*\*|~~|`", ""),
        (r"(?<![\w*])([*_]{1,2})(?=\S)([^*_\n]+)(?<=\S)\1(?![\w*])", r"\2"),
        (r"\\([^\w\s])", r"\1"),
        ("[\0-\x08\x0b-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]", ""),  # nothing that hides or turns text
        (r"[ \t]+\n", "\n"),
        (r"\n{3,}", "\n\n"),
    ):
        text = re.sub(marks, words, text)
    text = text.strip()
    return text if len(text) <= MAX_NOTES else text[:MAX_NOTES - 1].rstrip() + "…"


def newest(releases: object, version: str) -> _Release | None:
    """The newest release that is newer than `version` and complete."""
    best, best_key = None, _version_key(version)
    if not isinstance(releases, list) or best_key is None:
        raise ValueError("not a list of releases")
    for release in releases:
        try:
            tag = release["tag_name"]
            key = _version_key(tag[1:]) if tag.startswith("v") else None
            if release["draft"] is not False or key is None or key <= best_key:
                continue
            asset = next(asset for asset in release["assets"] if asset["name"] == ASSET)
            sha256 = re.fullmatch(r"sha256:([0-9a-f]{64})", asset["digest"])[1]
            size, url = asset["size"], asset["browser_download_url"]
            if type(size) is not int or not 0 < size <= MAX_BYTES or not isinstance(url, str):
                continue
            best, best_key = _Release(tag[1:], plain(release.get("body") or ""), url, size, sha256), key
        except (KeyError, TypeError, AttributeError, StopIteration):
            continue  # an upload that is not finished, for example
    return best


def _name_in_folder(info: zipfile.ZipInfo) -> str:
    """Where the file belongs in the program folder. Refuses each name that could lead to another place,
    also short names: for Windows "SETTIN~1.JSO" is settings.json."""
    name = info.filename.removesuffix("/")
    parts = name.split("/")
    if (info.orig_filename != info.filename or not (name + "/").startswith(TOP) or (len(parts) < 2 and not info.is_dir())
            or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG, stat.S_IFDIR)   # links
            or info.flag_bits & 0x1 or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
            or any(part in ("", ".", "..") or part.endswith((" ", ".")) or re.search(r'[<>:"|?*\\\0-\x1f]|~\d', part)
                   or PureWindowsPath(part).is_reserved() for part in parts)
            or helper.protected(name[len(TOP):])):
        raise _Problem("the zip has a file that does not belong there", BAD_RELEASE)
    return name[len(TOP):]


class Updater:
    """One worker at a time looks or downloads. `status` is called from any thread."""

    def __init__(self, root: Path, version: str, status: Callable[[UpdateStatus], None], api: str = API, *,
                 _test: list[str] | None = None) -> None:
        """`_test` is only for tests: the command that starts the program. It also allows http to this PC."""
        self._root = root
        self._version = version
        self._status = status
        self._api = api
        self._test = _test
        self._lock = threading.RLock()  # held during `status`, so that the last news is always the right one
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()  # of the present worker
        self._busy = ""                 # "", "checking" or "downloading"
        self._asked = False
        self._closed = False
        self._found: _Release | None = None
        self._last: UpdateStatus | None = None
        self._note = threading.Timer(NOTE_AFTER, self._tell_note)
        self._note.daemon = True
        self._note.start()

    # From the window

    def check(self, asked: bool = False) -> None:
        with self._lock:
            if self._closed:
                return
            if self._busy == "checking":
                self._asked |= asked
            elif self._busy or (self._last and self._last.state == "ready"):
                if asked:
                    self._status(self._last)
                return
            else:
                self._asked = asked
                self._begin("checking", self._check)
            self._status(UpdateStatus("checking", asked=self._asked))

    def download(self) -> None:
        with self._lock:
            if self._closed or self._busy == "downloading":
                return
            if self._last and self._last.state == "ready":
                self._status(self._last)
            elif self._found is None:
                self.check(asked=True)
            else:
                self._begin("downloading", self._download)
                self._progress(self._stop, 0)

    def cancel(self) -> None:
        with self._lock:
            if self._busy == "downloading":
                self._stop.set()
                self._busy = ""
                self._last = self._news("available", asked=True)
                self._status(self._last)

    def launch(self) -> bool:
        """Start the helper. After True the program must end, because the helper waits for that."""
        with self._lock:
            if self._found is None or self._last is None or self._last.state != "ready":
                return False
            self._last, version = None, self._found.version
        update, root = helper.folder(self._root), Path(os.path.abspath(self._root))
        with_exe = Path(sys.executable).name.lower() == helper.PROGRAM.lower()
        new = self._test or []  # the exe
        old = self._test or ([] if with_exe else [sys.executable, "-I", str(root / "run.py")])
        try:
            helper.save(update / helper.JOB, json.dumps(
                {"state": "ready", "version": version, "old_version": self._version, "new": new, "old": old}))
            if helper.start_helper(root, version):
                return True
        except OSError:
            pass
        log.warning("update: the helper did not start")
        helper.tidy(update)
        return False

    def stop(self) -> None:
        with self._lock:
            self._closed = True
            self._busy = ""
            self._stop.set()
            self._note.cancel()
            thread = self._thread
        if thread:
            thread.join(2)  # it may wait for the internet. It ends together with the program

    # Workers

    def _begin(self, name: str, work: Callable[[threading.Event], UpdateStatus]) -> None:
        self._stop.set()
        before, self._stop, self._busy = self._thread, threading.Event(), name
        self._thread = threading.Thread(target=self._work, args=(work, self._stop, before), name="update", daemon=True)
        self._thread.start()

    def _work(self, work: Callable[[threading.Event], UpdateStatus], stop: threading.Event,
              before: threading.Thread | None) -> None:
        if before:
            before.join()  # it may still write into the same file
        try:
            status = work(stop)
        except _Stopped:
            return
        except _Problem as problem:
            log.warning("update: %s", problem)
            status = self._news("error", message=problem.message)
        except Exception as error:
            log.warning("update: %s", type(error).__name__)
            message = FAILED
            if isinstance(error, PermissionError):
                message = NO_ACCESS
            elif isinstance(error, OSError) and error.errno == errno.ENOSPC:
                message = NO_SPACE.format(self._space() // 1_000_000)
            status = self._news("error", message=message)
        with self._lock:
            if stop.is_set():
                return
            self._last = replace(status, asked=self._busy == "downloading" or self._asked)
            self._busy = ""
            self._status(self._last)

    def _news(self, state: str, **more) -> UpdateStatus:
        found = self._found
        if found is None:
            return UpdateStatus(state, **more)
        return UpdateStatus(state, found.version, found.notes, found.size, **more)

    def _progress(self, stop: threading.Event, percent: int, message: str = "") -> None:
        with self._lock:
            if stop.is_set():
                raise _Stopped
            self._last = self._news("downloading", percent=percent, message=message, asked=True)
            self._status(self._last)

    def _tell_note(self) -> None:
        """The helper cannot show anything, so it leaves a note when an update did not work."""
        note = self._read_note()
        if not note or note.get("shown"):
            return
        log.warning("update to %s did not work: %s", note["version"], note.get("reason"))
        with self._lock:
            if self._closed:
                return
            self._status(UpdateStatus("error", note["version"], message=note["message"], asked=True))
        try:
            helper.save(helper.folder(self._root) / helper.NOTE, json.dumps(note | {"shown": True}))
        except OSError:
            pass  # then it comes again

    def _read_note(self) -> dict | None:
        try:
            note = json.loads((helper.folder(self._root) / helper.NOTE).read_text("utf-8"))
            return note if isinstance(note["version"], str) and isinstance(note["message"], str) else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _check(self, stop: threading.Event) -> UpdateStatus:
        import http.client
        import urllib.error
        try:
            with self._open(self._api) as reply:
                found = newest(json.loads(reply.read(20_000_000)), self._version)
        except urllib.error.HTTPError as error:
            raise _Problem(f"GitHub answered {error.code}", BUSY if error.code in (403, 429) else NO_ANSWER) from None
        except (OSError, http.client.HTTPException) as error:
            raise _Problem(f"no answer ({type(error).__name__})", NO_ANSWER) from None
        except (ValueError, RecursionError):
            raise _Problem("the answer was not a list of releases", NO_ANSWER) from None
        with self._lock:
            if stop.is_set():
                raise _Stopped
            self._found = found
            note = self._read_note()
            # Without this, a version that does not work on this PC would come back every day.
            failed = found and note and note["version"] == found.version and not self._asked
        self._delete_downloads(found.file if found else "")
        return UpdateStatus("none") if not found or failed else self._news("available")

    def _delete_downloads(self, keep: str) -> None:
        update = helper.folder(self._root)
        try:
            lock = helper.take_lock(update) if update.is_dir() else None
            if lock is None:
                return
            try:
                for file in (*update.glob("*.zip"), *update.glob("*.zip.part")):
                    if file.name not in (keep, keep + ".part"):
                        file.unlink()  # of an older version
            finally:
                os.close(lock)
        except OSError:
            pass  # next time

    def _download(self, stop: threading.Event) -> UpdateStatus:
        found, update = self._found, helper.folder(self._root)
        if (update.parent / ".git").exists():
            raise _Problem("a folder with .git", DEVELOPER)
        self._check_access()
        update.mkdir(exist_ok=True)
        try:
            lock = helper.take_lock(update)
            for _ in range(20):  # the helper of the last update may still tidy up
                if lock is not None:
                    break
                if stop.wait(0.5):
                    raise _Stopped
                lock = helper.take_lock(update)
        except PermissionError:
            raise _Problem("the folder cannot be changed", NO_ACCESS) from None
        if lock is None:
            raise _Problem("another update is at work", OTHER_COPY)
        try:
            if helper.read_job(update)["state"] in ("mixed", "stuck"):
                raise _Problem("the last update is not finished", NOT_FINISHED)
            file = update / found.file
            part = update / (found.file + ".part")
            have = next((path.stat().st_size for path in (file, part) if path.is_file()), 0)
            self._need(self._space() - have)
            if not self._right(file, found, stop):
                self._fetch(part, found, stop)
                helper.patient(os.replace, part, file)
            self._progress(stop, 100, "Unpacking the new version…")
            self._unpack(file, found, stop)
            helper.make_helper(self._root, fresh=True)
        finally:
            os.close(lock)
        return self._news("ready", percent=100)

    def _check_access(self) -> None:
        """Try it in every folder that changes. Windows has no reliable question for this."""
        root = helper.long(self._root)
        for name in ("", *helper.OWN_FOLDERS, "engine/bin/Release", "models"):
            place = root / name
            if not place.is_dir():
                continue
            first, second = (place / f"voicecaptions-test-{os.getpid()}.{end}" for end in ("tmp", "tmp2"))
            try:
                first.write_bytes(b"")
                os.replace(first, second)
                helper.patient(second.unlink)
            except PermissionError:
                raise _Problem("the folder cannot be changed", NO_ACCESS) from None

    def _space(self) -> int:
        """For the zip, the new files, the old files on a disk that needs copies, and a rest."""
        return 4 * self._found.size if self._found else 0

    def _need(self, count: int) -> None:
        if shutil.disk_usage(self._root).free < count:
            raise _Problem("not enough space", NO_SPACE.format(-(-count // 1_000_000)))

    # The internet

    def _allowed(self, url: str) -> bool:
        from urllib.parse import urlsplit
        try:
            parts = urlsplit(url)
            host, port = (parts.hostname or "").lower(), parts.port
        except ValueError:
            return False
        if self._test and parts.scheme == "http" and host == "127.0.0.1":
            return True
        return (parts.scheme == "https" and port in (None, 443) and parts.username is None
                and (host in ("github.com", "api.github.com") or host.endswith(".githubusercontent.com")))

    def _open(self, url: str, headers: dict[str, str] | None = None):
        """Only https, and only GitHub, also when the site sends us on to another address."""
        import ssl
        import urllib.error
        import urllib.request
        from urllib.parse import urlsplit
        last = url

        def visit(address: str) -> None:
            nonlocal last
            if not self._allowed(address):
                raise _Problem("an address that is not GitHub", NO_ANSWER)
            last = address

        class Redirects(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                visit(newurl)
                return super().redirect_request(req, fp, code, msg, headers, newurl)

        visit(url)
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT} | (headers or {}))
        opener = urllib.request.build_opener(Redirects())
        try:
            return opener.open(request, timeout=20)
        except urllib.error.URLError as error:
            if not isinstance(error.reason, ssl.SSLCertVerificationError):
                raise
        # A new Windows gets a missing certificate by itself, but only for its own programs. See setup.py.
        subprocess.run([str(Path(os.environ["SystemRoot"], "System32", "curl.exe")), "-sI", "-m", "20", "-o", "NUL",
                        "-A", USER_AGENT, f"https://{urlsplit(last).hostname}/"],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=subprocess.CREATE_NO_WINDOW, timeout=30)
        return opener.open(request, timeout=20)

    def _fetch(self, part: Path, found: _Release, stop: threading.Event) -> None:
        import http.client
        import ssl
        import urllib.error
        for pause in (*PAUSES, None):
            try:
                self._fetch_rest(part, found, stop)
                break
            except urllib.error.HTTPError as error:
                kind, code = f"GitHub answered {error.code}", error.code
                if code == 416:  # what we have does not fit to the file there
                    part.unlink(missing_ok=True)
                elif code < 500:
                    raise _Problem(kind, BUSY if code in (403, 429) else NO_ANSWER) from None
            except (ConnectionError, TimeoutError, ssl.SSLError, urllib.error.URLError, http.client.HTTPException,
                    subprocess.SubprocessError) as error:
                kind = f"the download stopped ({type(error).__name__})"
            if pause is None:
                raise _Problem(kind, STOPPED)
            if stop.wait(pause):
                raise _Stopped
        self._progress(stop, 100, "Checking the download…")
        if not self._right(part, found, stop):
            part.unlink(missing_ok=True)
            raise _Problem("the download was not the right file", WRONG_FILE)

    def _fetch_rest(self, part: Path, found: _Release, stop: threading.Event) -> None:
        have = part.stat().st_size if part.is_file() else 0
        if have > found.size:
            part.unlink()
            have = 0
        if have == found.size:
            return
        with self._open(found.url, {"Range": f"bytes={have}-"} if have else None) as reply:
            if reply.status == 206:
                if reply.headers.get("Content-Range") != f"bytes {have}-{found.size - 1}/{found.size}":
                    part.unlink(missing_ok=True)
                    raise ConnectionError("wrong range")
            elif reply.status == 200:
                have = 0  # the site does not know how to go on: from the start
            else:
                raise ConnectionError("no file")
            shown = -1
            with part.open("ab" if have else "wb") as out:
                while data := reply.read1(_CHUNK):
                    have += len(data)
                    if have > found.size:
                        out.truncate(0)
                        raise _Problem("the download was too large", WRONG_FILE)
                    out.write(data)
                    if stop.is_set():
                        raise _Stopped
                    if (percent := have * 100 // found.size) != shown:
                        shown = percent
                        self._progress(stop, percent)
        if have != found.size:
            raise ConnectionError("the end is missing")

    # The new files

    def _right(self, file: Path, found: _Release, stop: threading.Event) -> bool:
        if not file.is_file() or file.stat().st_size != found.size:
            return False
        digest = hashlib.sha256()
        with file.open("rb") as source:
            while data := source.read(4 * _CHUNK):
                if stop.is_set():
                    raise _Stopped
                digest.update(data)
        return digest.hexdigest() == found.sha256

    def _unpack(self, file: Path, found: _Release, stop: threading.Event) -> None:
        """Into update/new. Nothing of it runs before the person says so."""
        update = file.parent
        new = update / helper.NEW
        (update / helper.FILES).unlink(missing_ok=True)
        helper.delete_tree(new)
        if new.exists():
            raise _Problem("files of an older download are in use", FAILED)
        try:
            digests = self._unpack_all(file, new, stop)
        except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError, ValueError,
                FileExistsError):
            raise _Problem("the zip is damaged", BAD_RELEASE) from None
        there = {name.lower() for name in digests}
        if missing := [name for name in NEEDED if name.lower() not in there]:
            raise _Problem(f"{missing[0]} is not in the zip", BAD_RELEASE)
        if helper.version_in(new) != found.version:
            raise _Problem("the zip has another version", BAD_RELEASE)
        helper.save(update / helper.FILES, json.dumps(digests))

    def _unpack_all(self, file: Path, new: Path, stop: threading.Event) -> dict[str, str]:
        digests, total = {}, 0
        with zipfile.ZipFile(file) as archive:
            infos = archive.infolist()
            size = sum(info.file_size for info in infos)
            if len(infos) > MAX_FILES or size > MAX_BYTES:
                raise _Problem("the zip is too large", BAD_RELEASE)
            names = [(info, _name_in_folder(info)) for info in infos]  # all of them, before the first file
            self._need(size + 50_000_000)  # and the copy of Python for the helper
            new.mkdir()
            for info, name in names:
                if info.is_dir():
                    continue
                path, digest = new / name, hashlib.sha256()
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, path.open("xb") as out:
                    while data := source.read(4 * _CHUNK):
                        if stop.is_set():
                            raise _Stopped
                        total += len(data)
                        if total > MAX_BYTES:
                            raise _Problem("the zip is too large", BAD_RELEASE)
                        digest.update(data)
                        out.write(data)
                digests[name] = digest.hexdigest()
        return digests


def mark_started(root: Path, *, asking: bool = False) -> None:
    """The window is open, so a new version is good. Without this, the old version comes back after 90 seconds.

    `asking`: the program works, but it needs the person first. Then the helper waits as long as the program runs.
    """
    try:
        helper.mark(root, "asking" if asking else "started")
    except OSError:
        log.warning("update: the mark could not be written")


def repair(root: Path, show: Callable[[str], object] = lambda text: None) -> bool:
    """For run.py, before anything else. True: the program must end now, and the helper opens it again."""
    return helper.repair(root, show)
