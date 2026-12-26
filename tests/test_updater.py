"""Updates: finding, downloading and unpacking a version, and changing the files of the program.

Everything happens in new temporary folders with small stand-ins, and with a web server on this PC.
No window opens and no sound plays.
"""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import http.server
import io
import json
import msvcrt
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import zipfile
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from voicecaptions import update_helper as helper  # noqa: E402
from voicecaptions import updater  # noqa: E402
from voicecaptions.updater import Updater, UpdateStatus  # noqa: E402

ctypes.windll.kernel32.SetErrorMode(3)  # no error boxes of Windows
OLD, NEW = "1.3.0-dev", "1.4.0-dev"
PLUGIN = "libs/PySide6/plugins/platforms/qwindows.dll"
SERVER = "engine/bin/Release/whisper-server.exe"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def version_file(version: str) -> bytes:
    return f'"""Voice Captions."""\n\n__version__ = "{version}"\n'.encode()


# What a program folder has. The names in PERSON never belong to a release.
OLD_FILES = {
    "Voice Captions.exe": b"old exe", "Start Voice Captions.bat": b"start", "README.md": b"old readme",
    "LICENSE": b"licence", "run.py": b"old run", "setup.py": b"old setup",
    "python/python.exe": b"python", "python/python312.dll": b"old dll", "python/gone.pyd": b"old part",
    "voicecaptions/__init__.py": version_file(OLD), "voicecaptions/app.py": b"old app",
    "voicecaptions/updater.py": b"old updater", "voicecaptions/update_helper.py": b"helper",
    "voicecaptions/gone.py": b"old code", "voicecaptions/__pycache__/app.cpython-312.pyc": b"old cache",
    "voicecaptions/__pycache__/update_helper.cpython-312.pyc": b"good cache",
    "libs/installed.txt": b"parts", PLUGIN: b"plugin", "libs/numpy/core.py": b"old numpy",
    "libs/numpy/old/table.dat": b"old table", "libs/numpy/old/deep/gone.py": b"old code",
    "libs/numpy-1.dist-info/RECORD": b"numpy/core.py,sha256=x,9\r\nnumpy/old/table.dat,,\r\n../../bin/f2py.exe,,\r\n",
    "libs/numpy-1.dist-info/METADATA": b"numpy 1", "licenses/Gone.txt": b"old licence", "licenses/MIT.txt": b"MIT",
    SERVER: b"old server", "engine/bin/Release/gone.dll": b"old engine", "models/yamnet.onnx": b"old model",
}
PERSON = {
    "settings.json": b"{}", "log.txt": b"log", "log.txt.1": b"log 1", "crash.txt": b"crash", "my notes.txt": b"notes",
    "models/ggml-large-v3.bin": b"big model", "models/Hy-MT3-1.8B-Q4_K_M.gguf": b"translator",
    "models/other.onnx": b"other", "engine/whisper-bin-x64-vulkan.zip": b"zip",
    "engine/translator/runtime/llama-server.exe": b"server", "engine/translator/llama.zip": b"zip",
    "Bilder/Übung ✓.png": b"picture", "libs/my notes.txt": b"notes", "python/photo.png": b"picture",
    "tools/make_exe.py": b"tool",
}
NEW_FILES = {
    "Voice Captions.exe": b"new exe", "Start Voice Captions.bat": b"start", "README.md": b"new readme",
    "LICENSE": b"licence", "run.py": b"new run", "setup.py": b"new setup", "assets/deep/new.txt": b"new",
    "python/python.exe": b"python", "python/python312.dll": b"new dll", "python/added.pyd": b"new part",
    "voicecaptions/__init__.py": version_file(NEW), "voicecaptions/app.py": b"new app",
    "voicecaptions/updater.py": b"new updater", "voicecaptions/update_helper.py": b"helper",
    "voicecaptions/added.py": b"new code", "libs/installed.txt": b"parts", PLUGIN: b"plugin",
    "libs/numpy/core.py": b"new numpy", "libs/numpy/fresh/table.dat": b"new table",
    "libs/numpy-2.dist-info/RECORD": b"numpy/core.py,,\r\n", "licenses/MIT.txt": b"MIT", "licenses/New.txt": b"new",
    SERVER: b"new server", "models/yamnet.onnx": b"new model",
}
KEPT_CACHE = "voicecaptions/__pycache__/update_helper.cpython-312.pyc"
OLD_FOLDER = OLD_FILES | PERSON
NEW_FOLDER = NEW_FILES | PERSON | {KEPT_CACHE: OLD_FILES[KEPT_CACHE]}
# The same with one or two examples of each kind, for tests that repeat everything very often.
FEW = {"Voice Captions.exe", "run.py", "voicecaptions/__init__.py", "voicecaptions/gone.py", "libs/installed.txt",
       "libs/numpy/old/deep/gone.py", "assets/deep/new.txt", "python/added.pyd", "settings.json", "libs/my notes.txt",
       "models/yamnet.onnx", "models/ggml-large-v3.bin"}


def few(files: dict[str, bytes]) -> dict[str, bytes]:
    return {name: data for name, data in files.items() if name in FEW}


def write_all(root: Path, files: dict[str, bytes]) -> None:
    for name, data in files.items():
        path = helper.long(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def read_all(root: Path) -> dict[str, bytes]:
    root = helper.long(root)
    return {name: path.read_bytes() for path in root.rglob("*")
            if path.is_file() and not (name := path.relative_to(root).as_posix()).startswith("update/")}


def make_zip(files: dict[str, bytes], top: str = "VoiceCaptions/") -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(top + name, data)
    return out.getvalue()


def release(version: str, data: bytes = b"zip", url: str = "https://github.com/x/VoiceCaptions.zip", **more) -> dict:
    return {"tag_name": f"v{version}", "draft": False, "prerelease": True, "body": "# New\n\n- **Fast** [words](http://x)",
            "assets": [{"name": "notes.txt", "size": 1, "digest": None, "browser_download_url": "x"},
                       {"name": "VoiceCaptions.zip", "size": len(data), "digest": f"sha256:{sha(data)}",
                        "browser_download_url": url}]} | more


class ReleaseListTests(unittest.TestCase):
    def found(self, *releases, version: str = OLD) -> str:
        found = updater.newest(list(releases), version)
        return found.version if found else ""

    def test_the_newest_complete_version_is_found(self) -> None:
        self.assertEqual(self.found(release("1.3.1"), release("1.10.0-dev"), release("1.9.9")), "1.10.0-dev")
        self.assertEqual(self.found(release("1.3.0")), "1.3.0")         # it comes after 1.3.0-dev
        self.assertEqual(self.found(release("1.3.0-dev"), version="1.3.0"), "")
        self.assertEqual(self.found(release("1.3.0-dev"), release("1.2.9")), "")
        self.assertEqual(self.found(), "")

    def test_unfinished_and_strange_releases_are_left_out(self) -> None:
        good = release("1.4.0")
        for change in ({"draft": True}, {"draft": None}, {"tag_name": "1.9.0"}, {"tag_name": "v1.9"},
                       {"tag_name": "v1.9.0-beta"}, {"tag_name": "v1.9.0\n"}, {"tag_name": None}, {"assets": []},
                       {"assets": None}):
            self.assertEqual(self.found(release("1.9.0") | change, good), "1.4.0", change)
        for change in ({"digest": None}, {"digest": "md5:1"}, {"digest": "sha256:" + "g" * 64}, {"size": 0},
                       {"size": "5"}, {"size": True}, {"size": 2_000_000_000}, {"name": "other.zip"},
                       {"browser_download_url": None}):
            strange = release("1.9.0")
            strange["assets"][1].update(change)
            self.assertEqual(self.found(strange, good), "1.4.0", change)
        self.assertEqual(self.found("text", None, {}, good), "1.4.0")
        for answer in ({"message": "Not Found"}, None, "text"):
            with self.assertRaises(ValueError):
                updater.newest(answer, OLD)

    def test_notes_are_plain_text(self) -> None:
        self.assertEqual(updater.plain(
            "## What is **new**\r\n\r\n* Replies in _102_ `languages`\r\n  - see [this page](https://x.y/z_1)\r\n"
            "![picture](https://x/p.png)\r\n---\r\n<!-- hidden -->\r\n> <b>Bold</b> 2 * 3 * 4 snake_case_name 1\\. ok\r\n"
            "```py\r\ncode()\r\n```"),
            "What is new\n\n• Replies in 102 languages\n  • see this page\n\nBold 2 * 3 * 4 snake_case_name 1. ok\n\ncode()")
        self.assertEqual(updater.plain("a\u202eb\x00c\x1b[1m"), "abc[1m")
        long = updater.plain("word " * 1000)
        self.assertTrue(len(long) <= 1500 and long.endswith("word…"), long[-20:])
        for nasty in ("[" * 30_000, "<!--" * 9_000, "**" * 20_000, "_a" * 20_000, "- " * 20_000, "\n" * 40_000,
                      "> " * 20_000, "<a" * 20_000):
            started = time.monotonic()
            updater.plain(nasty)
            self.assertLess(time.monotonic() - started, 2.0, nasty[:4])

    def test_only_github_over_https(self) -> None:
        self.assertEqual(updater.API, "https://api.github.com/repos/DannyDISC/VoiceCaptions/releases?per_page=20")
        with mock.patch.object(updater, "NOTE_AFTER", 999):
            real, test = Updater(Path("x"), OLD, print), Updater(Path("x"), OLD, print, _test=["x"])
        self.addCleanup(real.stop)
        self.addCleanup(test.stop)
        for url in (updater.API, "https://github.com/a", "https://release-assets.githubusercontent.com/a?b=c"):
            self.assertTrue(real._allowed(url), url)
        for url in ("http://github.com/a", "https://github.com.evil.com/a", "https://evilgithubusercontent.com/a",
                    "https://github.com@evil.com/a", "https://user@github.com/a", "https://github.com:8443/a",
                    "ftp://github.com/a", "file:///C:/a", "http://127.0.0.1:80/a", "https://127.0.0.1/a", "", "https://[x"):
            self.assertFalse(real._allowed(url), url)
        self.assertTrue(test._allowed("http://127.0.0.1:80/a"))
        self.assertFalse(test._allowed("http://localhost/a"))


class Site(http.server.ThreadingHTTPServer):
    """GitHub, on this PC. `behave` changes the answers for the file."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), SiteHandler)
        self.releases: object = []
        self.data = b""
        self.behave = ""
        self.status = 200
        self.asked: list[tuple[str, dict]] = []
        self.gate = threading.Event()
        self.gate.set()
        self.address = f"http://127.0.0.1:{self.server_port}"
        threading.Thread(target=self.serve_forever, args=(0.02,), daemon=True).start()

    def offer(self, data: bytes, version: str = NEW) -> None:
        self.data = data
        self.releases = [release(version, data, self.address + "/go")]

    def handle_error(self, request, address) -> None:
        pass  # a stopped download


class SiteHandler(http.server.BaseHTTPRequestHandler):
    server: Site

    def log_message(self, *_words) -> None:
        pass

    def do_GET(self) -> None:
        site = self.server
        site.asked.append((self.path, dict(self.headers)))
        if self.path.startswith("/api"):
            site.gate.wait(10)
            body = site.releases if isinstance(site.releases, bytes) else json.dumps(site.releases).encode()
            self.answer(site.status, body)
        elif self.path == "/go":
            self.send_response(302)
            self.send_header("Location", {"away": "http://example.invalid/x", "file": "file:///C:/Windows/win.ini",
                                          "local": "http://localhost/x"}.get(site.behave, "/file"))
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.file()

    def answer(self, status: int, body: bytes, length: int | None = None, **headers: str) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body) if length is None else length))
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def file(self) -> None:
        site, data, wanted = self.server, self.server.data, self.headers.get("Range")
        behave, start = site.behave, int(wanted[6:-1]) if wanted else 0
        if behave == "gone":
            return self.answer(404, b"")
        if behave == "changed":
            data = data[:-1] + b"?"
        if behave == "longer":
            data += b"more"
        if behave == "416" and wanted:
            return self.answer(416, b"")
        if behave == "no ranges" or not wanted:
            start = 0
        body = data[start:]
        if behave == "cut once" and len([1 for path, _ in site.asked if path == "/file"]) == 1 or behave == "cut":
            body = body[:len(body) // 2]
        if behave == "slow":
            self.answer(200, body[:1000], len(body))
            self.wfile.flush()
            site.gate.wait(10)
            return self.wfile.write(body[1000:])
        if start:
            shown = 0 if behave == "wrong range" else start
            return self.answer(206, body, len(data) - start, Content_Range=f"bytes {shown}-{len(data) - 1}/{len(data)}")
        self.answer(200, body, len(data))


class FolderCase(unittest.TestCase):
    def setUp(self) -> None:
        # A blank, letters that are not English, and a real folder like the one of a person.
        self.place = Path(tempfile.mkdtemp(prefix="Übung ключ ")).resolve()
        self.addCleanup(self.delete, self.place)
        self.root = self.place / "Voice Captions 音"
        write_all(self.root, OLD_FOLDER)
        self.update = helper.folder(self.root)
        self.enterContext(mock.patch.multiple(updater, PAUSES=(0.01, 0.01), NOTE_AFTER=999))

    def delete(self, place: Path) -> None:
        for _ in range(50):
            shutil.rmtree(helper.long(place), ignore_errors=True)
            if not place.exists():
                return
            time.sleep(0.1)
        self.fail(f"{place} is still in use")


class DownloadTests(FolderCase):
    def setUp(self) -> None:
        super().setUp()
        self.site = Site()
        self.addCleanup(self.site.server_close)
        self.addCleanup(self.site.shutdown)
        self.site.offer(make_zip(NEW_FILES))
        self.news: list[UpdateStatus] = []
        self.updater = self.make()

    def make(self, root: Path | None = None) -> Updater:
        made = Updater(root or self.root, OLD, self.news.append, self.site.address + "/api", _test=["no program"])
        self.addCleanup(made.stop)
        return made

    def wait(self, *states: str, seconds: float = 20) -> UpdateStatus:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self.news and self.news[-1].state in states:
                return self.news[-1]
            time.sleep(0.005)
        self.fail(f"{states} did not come: {self.news[-3:]}")

    def find(self) -> None:
        self.updater.check()
        self.assertEqual(self.wait("available", "error").state, "available", self.news)

    def get(self) -> UpdateStatus:
        if not self.updater._found:
            self.find()
        self.updater.download()
        return self.wait("ready", "error")

    def test_the_way_from_the_question_to_ready(self) -> None:
        self.find()
        self.assertEqual(self.news[0], UpdateStatus("checking"))
        self.assertEqual(self.news[1], UpdateStatus("available", NEW, "New\n\n• Fast words", len(self.site.data)))
        (path, headers), = self.site.asked
        self.assertEqual(path, "/api")
        self.assertEqual(headers, {"Accept-Encoding": "identity", "Host": self.site.address[7:],
                                   "User-Agent": "VoiceCaptions-update/1.0", "Connection": "close"})
        self.assertFalse(self.update.exists())
        self.updater.download()
        ready = self.wait("ready", "error")
        self.assertEqual((ready.state, ready.version, ready.percent, ready.asked), ("ready", NEW, 100, True), ready)
        self.assertEqual({n.state for n in self.news[2:-1]}, {"downloading"})
        self.assertEqual([n.percent for n in self.news[2:]], sorted(n.percent for n in self.news[2:]))
        self.assertEqual({n: (self.update / "new" / n).read_bytes() for n in NEW_FILES}, NEW_FILES)
        self.assertEqual(json.loads((self.update / "files.json").read_text()), {n: sha(d) for n, d in NEW_FILES.items()})
        self.assertTrue((self.update / "helper" / "update_helper.py").is_file())
        self.assertEqual(read_all(self.root), OLD_FOLDER)
        count = len(self.site.asked)
        self.updater.download()   # and again
        self.updater.check()      # the daily look
        self.updater.check(asked=True)
        self.assertEqual([n.state for n in self.news[-3:]], ["ready", "ready", "ready"][:3])
        self.assertEqual(len(self.site.asked), count)
        self.updater.stop()
        # The next start of the program deletes what it does not need, but not the good zip.
        self.assertFalse(helper.repair(self.root, self.fail))
        self.assertEqual([p.name for p in self.update.iterdir()], [f"{NEW}-{sha(self.site.data)[:12]}.zip"])
        self.updater = self.make()
        self.assertEqual(self.get().state, "ready")
        self.assertEqual([path for path, _ in self.site.asked[count:]], ["/api"])  # no second download

    def test_nothing_new(self) -> None:
        self.site.offer(b"x", OLD)
        self.update.mkdir()
        (self.update / "1.2.0-dev-0.zip").write_bytes(b"an old download")
        self.updater.check()
        self.assertEqual(self.wait("none"), UpdateStatus("none"))
        self.assertEqual(list(self.update.glob("*.zip")), [])
        self.updater.check(asked=True)
        self.assertEqual(self.news[-1].state, "checking")
        self.assertEqual(self.wait("none"), UpdateStatus("none", asked=True))

    def test_the_person_asks_while_it_looks(self) -> None:
        self.site.gate.clear()
        self.site.status = 500
        with self.assertLogs("voicecaptions.updater", "WARNING"):
            self.updater.check()
            self.updater.check(asked=True)
            self.site.gate.set()
            answer = self.wait("error")
        self.assertEqual((answer.asked, answer.message), (True, updater.NO_ANSWER))
        self.assertEqual(len(self.site.asked), 1)

    def test_problems_with_the_question(self) -> None:
        for status, body, message in ((500, b"", updater.NO_ANSWER), (404, b"{}", updater.NO_ANSWER),
                                      (403, b"", updater.BUSY), (429, b"", updater.BUSY), (200, b"<html>", updater.NO_ANSWER),
                                      (200, b"{}", updater.NO_ANSWER), (200, b"[" * 100_000, updater.NO_ANSWER)):
            self.site.status, self.site.releases = status, body
            self.news.clear()
            with self.assertLogs("voicecaptions.updater", "WARNING") as logged:
                self.updater.check()
                answer = self.wait("error")
            self.assertEqual((answer.message, answer.asked), (message, False), (status, body[:9]))
            self.assertNotIn(self.place.name, str(logged.output))
        self.site.shutdown()
        self.site.server_close()
        self.news.clear()
        with self.assertLogs("voicecaptions.updater", "WARNING"):
            self.updater.check()
            self.assertEqual(self.wait("error").message, updater.NO_ANSWER)

    def test_a_stopped_download_goes_on(self) -> None:
        self.site.behave = "cut once"
        self.assertEqual(self.get().state, "ready")
        half = len(self.site.data) // 2
        self.assertEqual([h.get("Range") for p, h in self.site.asked if p == "/file"], [None, f"bytes={half}-"])

    def test_no_internet_in_the_middle(self) -> None:
        self.site.behave = "cut"
        with self.assertLogs("voicecaptions.updater", "WARNING"):
            self.assertEqual(self.get().message, updater.STOPPED)
        part, = self.update.glob("*.zip.part")
        self.assertGreater(part.stat().st_size, 0)
        self.site.behave = ""
        self.assertEqual(self.get().state, "ready")
        self.assertEqual(read_all(self.root), OLD_FOLDER)

    def test_sites_that_cannot_go_on(self) -> None:
        self.find()
        self.update.mkdir()
        for behave in ("no ranges", "416", "wrong range"):
            for file in self.update.glob("*.zip"):
                file.unlink()
            (self.update / (self.updater._found.file + ".part")).write_bytes(self.site.data[:100])
            self.site.behave = behave
            self.updater.download()
            self.assertEqual(self.wait("ready", "error").state, "ready", behave)
            self.updater.stop()
            self.updater = self.make()
            self.find()

    def test_a_changed_download_is_refused(self) -> None:
        self.find()
        for behave, message in (("changed", updater.WRONG_FILE), ("longer", updater.WRONG_FILE), ("gone", updater.NO_ANSWER),
                                ("away", updater.NO_ANSWER), ("file", updater.NO_ANSWER), ("local", updater.NO_ANSWER)):
            self.site.behave = behave
            self.news.clear()
            with self.assertLogs("voicecaptions.updater", "WARNING"):
                self.updater.download()
                answer = self.wait("ready", "error")
            self.assertEqual((answer.state, answer.message, answer.asked), ("error", message, True), behave)
            self.assertEqual(list(self.update.glob("*.zip")), [], behave)
            self.assertFalse((self.update / "new").exists())
        # A part from another file with the same size is found at the end.
        self.site.behave = ""
        (self.update / (self.updater._found.file + ".part")).write_bytes(b"?" * 100)
        with self.assertLogs("voicecaptions.updater", "WARNING"):
            self.assertEqual(self.get().message, updater.WRONG_FILE)
        self.assertEqual(self.get().state, "ready")
        self.assertEqual(read_all(self.root), OLD_FOLDER)

    def test_cancel_and_go_on(self) -> None:
        self.site.offer(make_zip(NEW_FILES | {"libs/big.dat": os.urandom(50_000)}))
        self.site.behave = "slow"
        self.site.gate.clear()
        self.find_open()
        self.updater.download()
        self.assertEqual(self.wait("downloading").percent, 0)
        self.updater.cancel()
        self.assertEqual((self.news[-1].state, self.news[-1].version), ("available", NEW))
        count = len(self.news)
        self.site.behave = ""
        self.updater.download()  # the first worker still waits for the site
        self.site.gate.set()
        self.assertEqual(self.wait("ready", "error").state, "ready")
        self.assertEqual({n.state for n in self.news[count:-1]}, {"downloading"})
        self.updater.cancel()    # too late: nothing happens
        self.assertEqual(self.news[-1].state, "ready")

    def find_open(self) -> None:
        self.site.gate.set()
        self.find()
        self.site.gate.clear()

    def test_stop_ends_quietly(self) -> None:
        self.site.behave = "slow"
        self.find_open()
        self.updater.download()
        self.wait("downloading")
        with mock.patch.object(self.updater._thread, "join"):
            self.updater.stop()
        count = len(self.news)
        self.site.gate.set()
        self.updater._thread.join(10)
        self.updater.check(asked=True)
        self.updater.download()
        self.updater.cancel()
        self.assertEqual(len(self.news), count)
        self.assertFalse(self.updater.launch())

    def test_the_developers_folder_is_refused(self) -> None:
        self.find()
        for make in (lambda git: git.write_text("gitdir: x"), lambda git: git.mkdir()):
            git = self.root / ".git"
            make(git)
            with self.assertLogs("voicecaptions.updater", "WARNING"):
                self.assertIn(updater.RELEASES, self.get().message)
            self.assertFalse(self.update.exists())
            git.unlink() if git.is_file() else git.rmdir()
        self.assertEqual(len(self.site.asked), 1)

    def test_a_folder_that_windows_protects(self) -> None:
        """Like "Program Files": this user may read it, but not change it."""
        self.find()
        user = f"{os.environ['USERDOMAIN']}\\{os.environ['USERNAME']}"
        for name in ("", "python"):
            before = read_all(self.root)
            place = str(self.root / name)
            run = lambda *words: subprocess.run(["icacls", place, *words], check=True, capture_output=True,
                                                creationflags=subprocess.CREATE_NO_WINDOW)
            run("/deny", f"{user}:(WD,AD,DC)")
            try:
                with self.assertLogs("voicecaptions.updater", "WARNING"):
                    answer = self.get()
                self.assertEqual((answer.state, answer.message), ("error", updater.NO_ACCESS))
                self.assertIn(updater.RELEASES, answer.message)
            finally:
                run("/remove:d", user)
            self.assertFalse(self.update.exists(), name)
            self.assertEqual(read_all(self.root), before)
        self.assertEqual(len(self.site.asked), 1)

    def test_not_enough_space(self) -> None:
        self.find()
        size = len(self.site.data)
        usage = mock.Mock(free=4 * size - 1)
        with mock.patch.object(updater.shutil, "disk_usage", return_value=usage):
            with self.assertLogs("voicecaptions.updater", "WARNING"):
                self.assertEqual(self.get().message, updater.NO_SPACE.format(1))
            self.assertEqual(len(self.site.asked), 1)
            usage.free = 10_000_000  # enough for the zip, not for everything that is in it
            with self.assertLogs("voicecaptions.updater", "WARNING"):
                self.assertEqual(self.get().message, updater.NO_SPACE.format(51))
        self.assertFalse((self.update / "new").exists())
        with (mock.patch.object(helper, "make_helper", side_effect=OSError(28, "full")),
              self.assertLogs("voicecaptions.updater", "WARNING")):
            self.assertIn("not enough free space", self.get().message)
        self.assertEqual(self.get().state, "ready")

    def test_only_one_update_works_in_a_folder(self) -> None:
        self.find()
        self.update.mkdir()
        lock = helper.take_lock(self.update)
        with mock.patch.object(threading.Event, "wait", lambda _event, _seconds=None: False):
            with self.assertRaisesRegex(updater._Problem, "another update"):
                self.updater._download(threading.Event())
        os.close(lock)
        self.assertEqual(self.get().state, "ready")

    def test_an_update_that_is_not_finished_keeps_its_way_back(self) -> None:
        self.find()
        self.update.mkdir()
        (self.update / "update.json").write_text(json.dumps({"state": "mixed"}))
        with self.assertLogs("voicecaptions.updater", "WARNING"):
            self.assertEqual(self.get().message, updater.NOT_FINISHED)

    def test_the_note_of_the_helper(self) -> None:
        self.update.mkdir()
        self.assertTrue(helper._leave_note(self.update, NEW, "", "test"))
        with mock.patch.object(updater, "NOTE_AFTER", 0.05), self.assertLogs("voicecaptions.updater", "WARNING"):
            self.updater = self.make()
            self.assertEqual(self.wait("error"), UpdateStatus(
                "error", NEW, message="The update did not work. Your old version is back.", asked=True))
            time.sleep(0.1)
            self.news.clear()
            self.make()
            time.sleep(0.2)
        self.assertEqual(self.news, [])  # only once
        self.updater.check()             # the same version does not come back by itself every day
        self.assertEqual(self.wait("none", "available"), UpdateStatus("none"))
        self.updater.check(asked=True)
        self.assertEqual(self.wait("none", "available").state, "available")
        self.site.offer(self.site.data, "1.5.0")
        self.updater.check()
        self.assertEqual(self.wait("none", "available").version, "1.5.0")

    def test_a_missing_certificate_is_fetched_by_windows(self) -> None:
        import ssl
        import urllib.request
        problem = urllib.error.URLError(ssl.SSLCertVerificationError("missing"))
        with (mock.patch.object(urllib.request.OpenerDirector, "open", side_effect=[problem, "answer"]),
              mock.patch.object(updater.subprocess, "run") as run):
            self.assertEqual(self.updater._open("https://api.github.com/x?y"), "answer")
        self.assertEqual(run.call_args.args[0][-1], "https://api.github.com/")


class ZipTests(FolderCase):
    """Zips that the right person signed, but that are wrong or bad."""

    def setUp(self) -> None:
        super().setUp()
        self.updater = Updater(self.root, OLD, lambda _status: None)
        self.addCleanup(self.updater.stop)
        self.update.mkdir()

    def unpack(self, data: bytes, version: str = NEW) -> None:
        file = self.update / "test.zip"
        file.write_bytes(data)
        self.updater._found = found = updater._Release(version, "", "", len(data), sha(data))
        self.updater._unpack(file, found, threading.Event())

    def refused(self, data: bytes, **more) -> str:
        with self.assertRaises(updater._Problem) as raised:
            self.unpack(data, **more)
        self.assertEqual(raised.exception.message, updater.BAD_RELEASE)
        self.assertFalse((self.update / "files.json").exists())
        self.assertEqual(sorted(path.name for path in self.place.iterdir()), [self.root.name])
        self.assertEqual(read_all(self.root), OLD_FOLDER)
        return str(raised.exception)

    def test_names_that_lead_to_other_places(self) -> None:
        good = make_zip(NEW_FILES)
        self.unpack(good)
        (self.update / "files.json").unlink()
        for name in ("VoiceCaptions/../evil.txt", "../evil.txt", "/evil.txt", "C:/evil.txt", "evil.txt",
                     "VoiceCaptions/C:evil.txt", "VoiceCaptions//evil.txt", "VoiceCaptions/a/../../../evil.txt",
                     "VoiceCaptions/a.txt:stream", "VoiceCaptions/NUL", "VoiceCaptions/libs/con.txt", "VoiceCaptions",
                     "VoiceCaptions/evil.", "VoiceCaptions/evil ", "VoiceCaptions/a./b", "VoiceCaptions/a\nb", "voicecaptions/x",
                     "VoiceCaptions/settings.json", "VoiceCaptions/Log.txt", "VoiceCaptions/log.txt.1", "VoiceCaptions/crash.txt",
                     "VoiceCaptions/update/new/x", "VoiceCaptions/.git/config", "VoiceCaptions/engine/translator/x.dll",
                     "VoiceCaptions/models/ggml-large-v3.bin", "VoiceCaptions/models/x.gguf",
                     "VoiceCaptions/SETTIN~1.JSO", "VoiceCaptions/engine/TRANSL~1/x.dll"):
            out = io.BytesIO(good)
            with zipfile.ZipFile(out, "a") as archive:
                archive.writestr(name, b"evil")
            self.assertIn("does not belong", self.refused(out.getvalue()), name)
        out = io.BytesIO(good)
        with zipfile.ZipFile(out, "a") as archive:  # Windows also takes this as a folder
            info = zipfile.ZipInfo("VoiceCaptions/x")
            info.filename = "VoiceCaptions\\..\\..\\evil.txt"
            archive.writestr(info, b"evil")
        self.refused(out.getvalue())

    def test_links_secrets_and_doubles(self) -> None:
        good = make_zip(NEW_FILES)
        for mode, flag in ((stat.S_IFLNK, 0), (stat.S_IFREG, 1)):
            out = io.BytesIO(good)
            with zipfile.ZipFile(out, "a") as archive:
                info = zipfile.ZipInfo("VoiceCaptions/link")
                info.external_attr = (mode | 0o777) << 16
                archive.writestr(info, b"C:/Windows")
                info.flag_bits |= flag
            self.refused(out.getvalue())
        out = io.BytesIO(good)
        with zipfile.ZipFile(out, "a") as archive:
            archive.writestr("VoiceCaptions/RUN.py", b"a second run.py")
        self.assertIn("damaged", self.refused(out.getvalue()))

    def test_bombs(self) -> None:
        with mock.patch.object(updater, "MAX_FILES", len(NEW_FILES)):
            self.unpack(make_zip(NEW_FILES))
            (self.update / "files.json").unlink()
            self.assertIn("too large", self.refused(make_zip(NEW_FILES | {"one more": b""})))
        with mock.patch.object(updater, "MAX_BYTES", 1_000_000):
            self.assertIn("too large", self.refused(make_zip(NEW_FILES | {"zeros": bytes(1_000_000)})))
        self.assertEqual((updater.MAX_FILES, updater.MAX_BYTES), (5000, 1_000_000_000))

    def test_damaged_zips(self) -> None:
        good = make_zip(NEW_FILES | {"libs/big.dat": bytes(range(256)) * 200})
        broken = bytearray(good)
        broken[good.index(b"libs/big.dat") + 40] ^= 255
        for data in (b"", b"no zip", good[:-30], bytes(broken)):
            self.refused(data)

    def test_the_wrong_or_an_incomplete_version(self) -> None:
        self.assertIn("another version", self.refused(make_zip(NEW_FILES), version="1.5.0"))
        for name in updater.NEEDED:
            files = {key: data for key, data in NEW_FILES.items() if key != name}
            self.assertIn("is not in the zip", self.refused(make_zip(files)))
        self.assertIn("is not in the zip", self.refused(make_zip({})))
        with locked_folder(self.update / "new"):
            with self.assertRaises(updater._Problem) as raised:
                self.unpack(make_zip(NEW_FILES))
            self.assertEqual(raised.exception.message, updater.FAILED)
        ran = self.place / "ran"
        code = f"open({str(ran)!r}, 'w')\n".encode() + version_file(NEW)
        self.unpack(make_zip(NEW_FILES | {"voicecaptions/__init__.py": code}))
        self.assertFalse(ran.exists())  # only read, never run

    def test_the_real_release_has_the_needed_files(self) -> None:
        """The list here must fit to tools/make_exe.py."""
        import setup
        from tools import make_exe
        self.assertEqual({name.split("/")[0] for name in make_exe.IN_RELEASE} | {"libs", "engine"}, helper.KNOWN)
        packed = {*make_exe.IN_RELEASE, *(f"engine/bin/Release/{name}" for name in setup.ENGINE_FILES),
                  *(f"libs/{part}/{name}" for part, names in make_exe.QT.items() for name in names)}
        for name in updater.NEEDED:
            self.assertTrue(name in packed or name == "python/python.exe" or name.startswith("voicecaptions/")
                            and (ROOT / name).is_file(), name)


class Killed(BaseException):
    """The power is off."""


class PowerCut:
    """Counts each change on the disk, and stops everything before number `at`."""

    NAMES = ("replace", "link", "unlink", "rmdir", "mkdir", "fsync")

    def __init__(self, test: unittest.TestCase, at: int, root: Path) -> None:
        self.test, self.at, self.count, self.dead = test, at, 0, False
        self.root = helper.long(root)
        self.safe: set[int] = set()   # files that Windows has really written

    def __enter__(self) -> "PowerCut":
        self.real = {name: getattr(os, name) for name in self.NAMES}
        for name in self.NAMES:
            setattr(os, name, self.guard(name, self.real[name]))
        return self

    def __exit__(self, *_problem) -> None:
        for name, function in self.real.items():
            setattr(os, name, function)

    def guard(self, name: str, function):
        def call(*arguments, **more):
            self.count += 1
            if self.dead or self.count == self.at:
                if name == "fsync" and not self.dead and os.fstat(arguments[0]).st_ino not in self.safe:
                    os.ftruncate(arguments[0], 0)  # the data was not on the disk yet
                self.dead = True
                raise Killed
            if name == "fsync":  # much faster than the real one
                self.safe.add(os.fstat(arguments[0]).st_ino)
                return None
            if name == "replace":
                source, target = map(Path, arguments)
                if target.is_relative_to(self.root) and not target.is_relative_to(self.root / "update"):
                    self.test.assertIn(source.stat().st_ino, self.safe | self.first, f"{target.name} can be empty")
            return function(*arguments, **more)

        return call

    first: set[int] = set()  # what was there before


class Program:
    """A program that the helper started."""

    def __init__(self, code: int | None) -> None:
        self.code = code

    def poll(self) -> int | None:
        return self.code

    def kill(self) -> None:
        self.code = 1

    def wait(self, _seconds: float) -> int:
        return self.code


class HelperCase(FolderCase):
    """The helper, inside of this process."""

    before, release, after = OLD_FOLDER, NEW_FILES, NEW_FOLDER

    def setUp(self) -> None:
        super().setUp()
        self.good = True            # whether the new version works
        self.started: list[str] = []
        self.shown: list[str] = []
        for name in ("WAIT_FOR_LOCKS", "WAIT_FOR_MARK"):
            self.enterContext(mock.patch.object(helper, name, 0.0))
        self.enterContext(mock.patch.object(helper.time, "sleep"))
        self.enterContext(mock.patch.object(helper, "_start", self.start))
        self.enterContext(mock.patch.object(helper, "start_helper", self.start_helper))
        self.prepare()

    def prepare(self) -> None:
        """Just after launch()."""
        write_all(self.update / "new", self.release)
        (self.update / "files.json").write_text(json.dumps({name: sha(data) for name, data in self.release.items()}))
        (self.update / "9.zip").write_bytes(b"zip")
        write_all(self.update / "helper", {"python.exe": b"python"})
        (self.update / "update.json").write_text(json.dumps(
            {"state": "ready", "version": NEW, "old_version": OLD, "new": ["new"], "old": ["old"]}))

    def start(self, command: list[str], _root: Path) -> Program:
        self.started += command
        if command != ["new"]:
            return Program(None)
        self.assertEqual(read_all(self.root), self.after)  # never a mixed one
        if self.good:
            helper.mark(self.root, "started")
        return Program(None if self.good else 1)

    def start_helper(self, root: Path, version: str) -> bool:
        self.assertEqual(version, NEW)
        helper.work(root)
        return True

    def recover(self) -> None:
        """The person opens the program, as often as it needs."""
        for _ in range(5):
            if not helper.repair(self.root, self.shown.append):
                return
        self.fail("the program never opened")

    def check_result(self, files: dict[str, bytes]) -> None:
        present = read_all(self.root)
        self.assertEqual({name for name in files if present.get(name) != files[name]}, set())
        self.assertEqual(set(present) - set(files), set())
        self.assertFalse([p.name for p in self.root.iterdir() if p.is_dir() and not any(p.iterdir())])
        self.assertFalse([p.name for p in self.update.glob("*") if p.name not in ("9.zip", "note.json")])

    def note(self) -> dict:
        return json.loads((self.update / "note.json").read_text())

    def reset(self) -> None:
        for path in self.root.iterdir():
            shutil.rmtree(helper.long(path)) if path.is_dir() else path.unlink()
        write_all(self.root, self.before)
        self.prepare()


class ChangeTests(HelperCase):
    def test_a_good_new_version(self) -> None:
        self.assertEqual(helper.work(self.root), [])
        self.assertEqual(self.started, ["new"])
        self.assertEqual(read_all(self.root), NEW_FOLDER)
        self.assertEqual([p.name for p in self.update.iterdir()], ["helper"])
        for gone in ("libs/numpy/old", "libs/numpy-1.dist-info"):
            self.assertFalse((self.root / gone).exists(), gone)
        self.recover()
        self.assertFalse(self.update.exists())

    def test_a_bad_new_version(self) -> None:
        for number, code in enumerate((1, 0, None)):  # it crashes, it ends, it hangs
            with self.subTest(code=code), mock.patch.object(helper, "_start", return_value=Program(code)) as start:
                self.assertEqual(helper.work(self.root), ["old"])
                self.assertEqual(start.call_count, 1)
                if code is None:
                    self.assertEqual(start.return_value.code, 1)  # stopped
                self.assertEqual(self.note()["message"], "The update did not work. Your old version is back.")
                self.recover()
                self.check_result(OLD_FOLDER)
                self.assertFalse((self.root / "assets").exists())
                self.prepare()

    def test_the_new_version_cannot_start(self) -> None:
        for problem in (FileNotFoundError(2, "gone"), PermissionError(13, "blocked"), OSError(193, "no program")):
            with mock.patch.object(helper, "_start", side_effect=problem):
                self.assertEqual(helper.work(self.root), ["old"])
            self.assertIn("Your old version is back.", self.note()["message"])
            self.recover()
            self.check_result(OLD_FOLDER)
            self.prepare()

    def test_the_program_does_not_end(self) -> None:
        self.assertEqual(helper.work(self.root, ended=False), ["old"])
        self.assertIn("did not close", self.note()["message"])
        self.recover()
        self.check_result(OLD_FOLDER)

    def test_new_files_that_changed_after_the_download(self) -> None:
        for harm in (lambda new: (new / "run.py").write_bytes(b"evil"), lambda new: (new / "libs/installed.txt").unlink()):
            harm(self.update / "new")
            self.assertEqual(helper.work(self.root), ["old"])
            self.assertIn("damaged", self.note()["message"])
            self.recover()
            self.check_result(OLD_FOLDER)
            self.prepare()
        listing = json.loads((self.update / "files.json").read_text())
        write_all(self.update / "new", {"settings.json": b"evil"})
        (self.update / "files.json").write_text(json.dumps(listing | {"settings.json": sha(b"evil")}))
        self.assertEqual(helper.work(self.root), ["old"])
        self.recover()
        self.check_result(OLD_FOLDER)

    def test_something_is_in_the_way(self) -> None:
        for name in ("assets", "voicecaptions/added.py/x"):
            write_all(self.root, {name: b"of the person"})
            self.assertEqual(helper.work(self.root), ["old"])
            self.assertIn("in the way", self.note()["message"])
            self.recover()
            self.check_result(OLD_FOLDER | {name: b"of the person"})
            (self.root / name).unlink()
            shutil.rmtree(self.root / "voicecaptions/added.py", ignore_errors=True)
            self.prepare()

    def test_a_file_of_the_person_with_a_new_name_stays(self) -> None:
        for helper_dies in (False, True):
            write_all(self.root, {"assets/deep/new.txt": b"of the person"})
            if helper_dies:
                with mock.patch.object(helper, "_works", side_effect=Killed), contextlib.suppress(Killed):
                    helper.work(self.root)
                self.recover()
            else:
                self.assertEqual(helper.work(self.root), [])
            self.assertEqual(read_all(self.root), NEW_FOLDER | {"assets/deep/new.txt.old": b"of the person"})
            self.reset()

    def test_the_exe_is_the_program(self) -> None:
        """Also after the person moved the folder, because the job has no names of folders."""
        exe = [str(self.root / "Voice Captions.exe")]
        job = json.loads((self.update / "update.json").read_text())
        (self.update / "update.json").write_text(json.dumps(job | {"new": [], "old": []}))
        with mock.patch.object(helper, "_start", return_value=Program(1)) as start:
            self.assertEqual(helper.work(self.root), exe)
            start.assert_called_once_with(exe, self.root)

    def test_not_a_program_folder(self) -> None:
        (self.root / "run.py").unlink()
        self.assertEqual(helper.work(self.root), ["old"])
        self.assertEqual(self.started, [])
        self.assertEqual(read_all(self.root), {n: d for n, d in OLD_FOLDER.items() if n != "run.py"})

    def test_a_damaged_job(self) -> None:
        with PowerCut(self, 110, self.root), contextlib.suppress(Killed):
            helper.work(self.root)
        self.assertEqual(helper.read_job(self.update)["state"], "mixed")
        self.assertNotEqual(read_all(self.root), OLD_FOLDER)
        for text in ("", "\0" * 500, "[]", '{"state": 5}'):
            (self.update / "update.json").write_text(text)
            self.assertEqual(helper.read_job(self.update)["state"], "mixed")
        with mock.patch.object(self, "start_helper", lambda root, _version: [helper.work(root)]):
            with mock.patch.object(helper, "start_helper", self.start_helper):
                self.recover()
        self.assertEqual({n: d for n, d in read_all(self.root).items() if n in OLD_FOLDER}, OLD_FOLDER)

    def test_a_disk_that_gets_full(self) -> None:
        """Every write fails from some moment on, but renaming still works."""
        real, places = helper.save, set()
        for number in range(1, 7):
            count = 0

            def save(path: Path, text: str) -> None:
                nonlocal count
                count += 1
                if count >= number:
                    places.add(path.name)
                    raise OSError(28, "No space left on device")
                real(path, text)

            with mock.patch.object(helper, "save", save):
                with contextlib.suppress(OSError):  # main() starts the old version then
                    helper.work(self.root)
            self.recover()
            self.check_result(NEW_FOLDER if number > 4 else OLD_FOLDER)
            self.reset()
        self.assertTrue({"update.json", "note.json", "started"} <= places, places)

    def test_a_locked_file_changes_nothing(self) -> None:
        for name in ("libs/numpy/core.py", "Voice Captions.exe", "voicecaptions/gone.py"):
            with locked(self.root / name):
                self.assertEqual(helper.work(self.root), ["old"])
            self.assertIn("Another program uses", self.note()["message"])
            self.assertEqual(self.started, [])
            self.recover()
            self.check_result(OLD_FOLDER)
            self.prepare()

    def test_a_file_that_is_locked_in_the_middle(self) -> None:
        """Forward, and also on the way back: then the program says it and tries again."""
        for name, stuck in (("run.py", False), ("voicecaptions/app.py", True)):
            locks = contextlib.ExitStack()
            real = helper._replace

            def replace(source: Path, target: Path) -> None:
                if target.name == Path(name).name and not locks._exit_callbacks:
                    locks.enter_context(locked(self.root / name))
                    if stuck:
                        locks.enter_context(locked(self.root / "libs/numpy/core.py"))
                real(source, target)

            with mock.patch.object(helper, "_replace", replace), locks:
                self.assertEqual(helper.work(self.root), ["old"])
                if stuck:
                    self.assertEqual(helper.read_job(self.update)["state"], "stuck")
                    self.assertTrue(helper.repair(self.root, self.shown.append))
                    self.assertEqual(self.shown, [helper.STUCK])
                    self.assertEqual(read_all_free(self.root, "libs/numpy/core.py", name), {
                        n: d for n, d in OLD_FOLDER.items() if n not in ("libs/numpy/core.py", name)})
            self.recover()
            self.assertIn("Your old version is back.", self.note()["message"])
            self.check_result(OLD_FOLDER)
            self.shown.clear()
            self.prepare()

    def test_a_program_in_use_moves_away_when_it_must_go_back(self) -> None:
        """A running program cannot be replaced, but Windows lets it change its name."""
        self.good = False
        real, running = helper.undo, []
        exe = self.root / "python" / "python312.dll"

        def undo(*arguments, **more) -> bool:
            shutil.copyfile(Path(sys.executable).with_name("python3.dll"), exe)
            running.append(ctypes.WinDLL(str(exe)))
            return real(*arguments, **more)

        with mock.patch.object(helper, "undo", undo):
            self.assertEqual(helper.work(self.root), ["old"])
        self.assertEqual(read_all(self.root), OLD_FOLDER)
        api = ctypes.WinDLL("kernel32")
        api.FreeLibrary.argtypes = (wintypes.HMODULE,)
        api.FreeLibrary(running[0]._handle)
        self.recover()
        self.check_result(OLD_FOLDER)

    def test_files_that_may_only_be_read(self) -> None:
        for name in ("README.md", "voicecaptions/gone.py", "libs/numpy/core.py"):
            os.chmod(self.root / name, stat.S_IREAD)
        self.good = False
        self.assertEqual(helper.work(self.root), ["old"])
        self.assertEqual(read_all(self.root), OLD_FOLDER)
        for name in ("README.md", "voicecaptions/gone.py", "libs/numpy/core.py"):
            os.chmod(self.root / name, stat.S_IREAD)
        self.prepare()
        self.good = True
        self.assertEqual(helper.work(self.root), [])
        self.assertEqual(read_all(self.root), NEW_FOLDER)

    def test_disks_without_second_names(self) -> None:
        for good, files in ((False, OLD_FOLDER), (True, NEW_FOLDER)):
            self.good = good
            with mock.patch.object(os, "link", side_effect=OSError(1, "Incorrect function")):
                helper.work(self.root)
            self.assertEqual(read_all(self.root), files)
            self.reset()

    def test_models_on_another_disk(self) -> None:
        """People move the big models and leave a link behind."""
        import _winapi
        away = self.place / "other disk"
        shutil.move(self.root / "models", away)
        _winapi.CreateJunction(str(away), str(self.root / "models"))
        real, elsewhere = os.replace, []

        def replace(source, target) -> None:
            if ("models" in Path(source).parts and "new" in Path(source).parts or "old" in Path(source).parts) \
                    and Path(target).name == "yamnet.onnx":
                elsewhere.append(target)
                error = OSError(18, "different disk", None, 17)
                raise error
            real(source, target)

        for good, model in ((False, b"old model"), (True, b"new model")):
            self.good = good
            with mock.patch.object(os, "replace", replace), mock.patch.object(self, "start", self.start_any):
                with mock.patch.object(helper, "_start", self.start_any):
                    helper.work(self.root)
            self.assertEqual((away / "yamnet.onnx").read_bytes(), model)
            self.assertEqual((away / "ggml-large-v3.bin").read_bytes(), b"big model")
            self.assertEqual({p.name for p in away.iterdir()}, {"yamnet.onnx", "ggml-large-v3.bin", "other.onnx",
                                                                "Hy-MT3-1.8B-Q4_K_M.gguf"})
            self.prepare()
        self.assertEqual(len(elsewhere), 3)
        os.rmdir(self.root / "models")

    def start_any(self, command: list[str], _root: Path) -> Program:
        if command == ["new"] and self.good:
            helper.mark(self.root, "started")
        return Program(None if self.good else 1)

    def test_a_link_inside_libs_is_not_followed(self) -> None:
        import _winapi
        away = self.place / "of the person"
        write_all(away, {"mine.py": b"mine"})
        _winapi.CreateJunction(str(away), str(self.root / "libs" / "link"))
        helper.work(self.root)
        self.assertEqual((away / "mine.py").read_bytes(), b"mine")
        os.rmdir(self.root / "libs" / "link")

    def test_the_person_unzips_another_version_by_hand(self) -> None:
        with PowerCut(self, 110, self.root), contextlib.suppress(Killed):
            helper.work(self.root)
        by_hand = {name: data.replace(b"new", b"third") for name, data in NEW_FILES.items()}
        by_hand["voicecaptions/__init__.py"] = version_file("1.5.0")
        write_all(self.root, by_hand)
        before = read_all(self.root)
        self.recover()
        self.assertEqual(read_all(self.root), before)
        self.assertFalse(self.update.exists())

    def test_the_person_unzips_the_new_version_when_nothing_helps(self) -> None:
        for state in ("mixed", "stuck"):
            for lost in ("run.py", "into the present files", ""):
                with self.subTest(state=state, lost=lost):
                    with PowerCut(self, 110, self.root), contextlib.suppress(Killed):
                        helper.work(self.root)
                    helper.set_state(self.update, helper.read_job(self.update), state)
                    if lost == "run.py":
                        (self.update / "old" / "run.py").unlink()
                    if lost != "into the present files":
                        for name in NEW_FILES:
                            (self.root / name).unlink(missing_ok=True)
                    write_all(self.root, NEW_FILES)
                    self.recover()
                    if lost:  # there is no way back, so it opens without a trial
                        self.assertEqual(self.started, [])
                        self.assertEqual({n: d for n, d in read_all(self.root).items() if n in NEW_FOLDER}, NEW_FOLDER)
                        self.assertFalse(self.update.exists())
                    else:
                        self.check_result(OLD_FOLDER)
                    self.reset()
                    self.started.clear()
        with PowerCut(self, 110, self.root), contextlib.suppress(Killed):  # not everything was unzipped
            helper.work(self.root)
        (self.update / "old" / "run.py").unlink()
        write_all(self.root, NEW_FILES | {"voicecaptions/app.py": b"half"})
        self.assertTrue(helper.repair(self.root, self.shown.append))
        self.assertEqual(helper.read_job(self.update)["state"], "stuck")

    def test_the_helper_dies_while_the_new_version_starts(self) -> None:
        for word, files in (("started", NEW_FOLDER), ("", NEW_FOLDER)):
            with mock.patch.object(helper, "_works", side_effect=Killed), contextlib.suppress(Killed):
                helper.work(self.root)
            self.assertEqual(helper.read_job(self.update)["state"], "trying")
            (self.update / "started").write_text(word)
            self.recover()
            self.check_result(files)
            self.reset()
        # The PC goes off each time that the new version starts.
        self.good = False
        for _ in range(2):
            with mock.patch.object(helper, "_works", side_effect=Killed), contextlib.suppress(Killed):
                helper.work(self.root)
        self.recover()
        self.check_result(OLD_FOLDER)
        self.assertIn("never finished", self.note()["reason"])

    def test_no_endless_circle_when_the_helper_cannot_work(self) -> None:
        with PowerCut(self, 110, self.root), contextlib.suppress(Killed):
            helper.work(self.root)
        with mock.patch.object(helper, "start_helper", return_value=True) as start:
            for _ in range(3):  # it is stopped each time, by a virus scanner for example
                self.assertTrue(helper.repair(self.root, self.fail))
            self.assertTrue(helper.repair(self.root, self.fail))
            self.assertEqual(start.call_count, 3)
        self.assertEqual(self.started, ["old"])
        self.recover()
        self.check_result(OLD_FOLDER)

    def test_two_starts_at_the_same_time(self) -> None:
        """The helper of the other start was faster. This one must not work in the same files."""
        with PowerCut(self, 110, self.root), contextlib.suppress(Killed):
            helper.work(self.root)
        before, locks = read_all(self.root), []

        def other_works(*_) -> bool:
            locks.append(helper.take_lock(self.update))
            return False

        def other_is_done(*_) -> bool:
            self.start_helper(self.root, NEW)
            return False

        with mock.patch.object(helper, "start_helper", other_works):
            self.assertTrue(helper.repair(self.root, self.fail))
        os.close(locks[0])
        self.assertEqual((read_all(self.root), self.started), (before, []))
        with mock.patch.object(helper, "start_helper", other_is_done):
            self.assertTrue(helper.repair(self.root, self.fail))
        self.assertEqual(self.started, [])  # the other one opens it
        self.recover()
        self.check_result(OLD_FOLDER)

    def test_the_only_copy_of_a_file_never_moves_away(self) -> None:
        with PowerCut(self, 110, self.root), contextlib.suppress(Killed):
            helper.work(self.root)

        def replace(source: Path, target: Path) -> None:
            os.replace(source, target)
            raise FileNotFoundError(2, "another program did the same at this moment")

        with mock.patch.object(helper, "_replace", replace), mock.patch.object(helper, "WAIT_FOR_LOCKS", 0.0):
            self.assertTrue(helper.undo(helper.long(self.root), self.update, helper.read_job(self.update)))
        self.assertEqual(read_all(self.root), OLD_FOLDER)

    def test_when_nothing_helps_the_person_is_told(self) -> None:
        with PowerCut(self, 110, self.root), contextlib.suppress(Killed):
            helper.work(self.root)
        with (mock.patch.object(helper, "start_helper", return_value=False), locked(self.root / "README.md")):
            self.assertTrue(helper.repair(self.root, self.shown.append))
        self.assertEqual(self.shown, [helper.UNZIP])
        self.recover()
        self.check_result(OLD_FOLDER)

    def test_the_program_is_opened_while_the_helper_works(self) -> None:
        lock = helper.take_lock(self.update)
        for state, ends in (("ready", True), ("mixed", True), ("trying", False), ("stuck", True), ("done", False)):
            (self.update / "update.json").write_text(json.dumps({"state": state}))
            self.assertEqual(helper.repair(self.root, self.fail), ends, state)
        self.assertTrue((self.update / "new").is_dir())
        self.assertIsNone(helper.take_lock(self.update))
        os.close(lock)

    def test_the_program_waits_for_the_person(self) -> None:
        """A new version that first needs a download shows it, and gets all the time that it needs."""
        words = iter(["", *["asking"] * 50, "started"])
        clock = iter(range(0, 100_000, 40))
        with (mock.patch.object(helper, "_marked", lambda _update: next(words)),
              mock.patch.object(helper, "WAIT_FOR_MARK", 90), mock.patch.object(helper.time, "monotonic", lambda: next(clock))):
            self.assertTrue(helper._works(self.root, self.update, Program(None)))
        with mock.patch.object(helper, "_marked", return_value="asking"):
            self.assertFalse(helper._works(self.root, self.update, Program(0)))

    def test_another_copy_took_over(self) -> None:
        """The person was faster than the helper: the program of the helper says "already open" and ends."""
        self.assertIn('name = "VoiceCaptions-" + hashlib.sha256(str(root).lower().encode()).hexdigest()',
                      (ROOT / "voicecaptions" / "app.py").read_text("utf-8"))
        self.assertFalse(helper._other_copy(self.root))
        with opened(self.root):
            self.assertTrue(helper._other_copy(self.root))
            words = iter(["", "", "started"])
            with (mock.patch.object(helper, "_marked", lambda _update: next(words)),
                  mock.patch.object(helper, "WAIT_FOR_MARK", 9)):
                self.assertTrue(helper._works(self.root, self.update, Program(0)))

    def test_a_second_start_keeps_the_update_that_is_ready(self) -> None:
        before = read_all(self.place)
        with opened(self.root):
            self.assertFalse(helper.repair(self.root, self.fail))
        after = read_all(self.place)
        after.pop(f"{self.root.name}/update/lock", None)
        self.assertEqual(after, before)
        self.assertEqual(helper.work(self.root), [])
        self.assertEqual(read_all(self.root), NEW_FOLDER)

    def test_repair_never_stops_a_normal_start(self) -> None:
        with mock.patch.object(helper, "read_job", side_effect=RuntimeError):
            self.assertFalse(helper.repair(self.root, self.fail))
        shutil.rmtree(self.update)
        self.assertFalse(updater.repair(self.root))
        updater.mark_started(self.root)
        self.assertFalse(self.update.exists())

    def test_a_long_folder(self) -> None:
        """Longer than Windows allows without help."""
        self.root = self.place / "/".join(["a long name of a folder " + "x" * 30] * 6)
        self.update = helper.folder(self.root)
        write_all(self.root, OLD_FOLDER)
        self.prepare()
        self.assertGreater(len(str(self.root)), 300)
        self.assertEqual(helper.work(self.root), [])
        self.assertEqual(read_all(self.root), NEW_FOLDER)


class PowerCutTests(HelperCase):
    """The power goes off before each single change on the disk."""

    before, release, after = few(OLD_FOLDER), few(NEW_FILES), few(NEW_FOLDER)

    def setUp(self) -> None:
        super().setUp()
        with PowerCut(self, 0, self.root):
            self.reset()

    def cut(self, at: int) -> bool:
        """The helper works until the power goes off. False: it was ready before."""
        PowerCut.first = {path.stat().st_ino for path in helper.long(self.root).rglob("*")
                          if path.is_file() and not path.is_relative_to(self.update)}
        with PowerCut(self, at, self.root) as power, contextlib.suppress(Killed):
            helper.work(self.root)
        return power.dead

    def test_at_every_step(self) -> None:
        steps, always = {}, set(self.before) & set(self.after)
        for self.good in (True, False):
            at, cut, results = 0, True, []
            while cut:
                at += 1
                cut = self.cut(at)
                # The program can always start: no file that both versions have is missing.
                self.assertEqual({name for name in always if not (self.update.parent / name).is_file()}, set(), at)
                with PowerCut(self, 0, self.root):
                    self.recover()
                    results.append(helper.version_in(self.root))
                    self.check_result(self.after if results[-1] == NEW else self.before)
                    self.reset()
            self.assertEqual(results, sorted(results))  # from one moment on it is the new version, and before never
            self.assertEqual(set(results), {OLD, NEW} if self.good else {OLD})
            steps[self.good] = at
        self.assertEqual(self.shown, [])
        self.assertTrue(steps[True] > 60 and steps[False] > steps[True], steps)

    def test_again_while_it_goes_back(self) -> None:
        self.good = False
        for first in (45, 75):
            again, cut = 0, True
            while cut:
                again += 1
                self.assertTrue(self.cut(first), first)
                PowerCut.first |= {path.stat().st_ino for path in helper.long(self.root).rglob("*") if path.is_file()}
                with PowerCut(self, again, self.root) as second, contextlib.suppress(Killed):
                    self.recover()
                cut = second.dead
                with PowerCut(self, 0, self.root):
                    self.recover()
                    self.check_result(self.before)
                    self.reset()
            self.assertGreater(again, 20)


@contextlib.contextmanager
def opened(root: Path):
    """As if Voice Captions were open from this folder."""
    api = ctypes.WinDLL("kernel32")
    api.CreateMutexW.restype = ctypes.c_void_p
    api.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = api.CreateMutexW(None, False, "VoiceCaptions-" + sha(str(root).lower().encode()))
    try:
        yield
    finally:
        api.CloseHandle(handle)


@contextlib.contextmanager
def locked(path: Path):
    """No other program may even look at the file, as with some virus scanners."""
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateFileW.restype = wintypes.HANDLE
    api.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = api.CreateFileW(str(path), 0x80000000, 0, None, 3, 0, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        api.CloseHandle(handle)


# "run.py" of the stand-in for the program. It uses the real updater of its own folder, and writes down what it does.
FAKE_PROGRAM = """
import ctypes, json, os, queue, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PLACE = ROOT.parent
sys.path.insert(0, str(ROOT))

def tell(*words):
    with open(PLACE / "program.log", "a", encoding="utf-8") as out:
        out.write(json.dumps([os.getpid(), *words]) + "\\n")

from voicecaptions import updater, __version__
if updater.repair(ROOT, lambda text: tell("message", text)):
    tell("repair")
    sys.exit(0)
tell("open", __version__, os.getcwd() == str(ROOT), ctypes.windll.kernel32.GetConsoleWindow())
behave = json.loads((PLACE / "behave.json").read_text())
if __version__ == behave["version"]:
    if behave["does"] == "crash":
        sys.exit(3)
    if behave["does"] == "hang":
        time.sleep(60)
news = queue.SimpleQueue()
one = updater.Updater(ROOT, __version__, news.put, behave["api"], _test=[sys.executable, "-I", "-B", __file__])
updater.mark_started(ROOT)
if "update" in sys.argv:
    one.check(asked=True)
end = time.monotonic() + 60
while time.monotonic() < end and not (PLACE / "quit").exists():
    try:
        status = news.get(timeout=0.05)
    except queue.Empty:
        continue
    if status.state != "downloading":
        tell(status.state, status.message)
    if status.state == "available":
        one.download()
    if status.state == "ready":
        tell("launch", one.launch())
        sys.exit(0)
"""
# For the helper in these tests: shorter times, and a real, hard end of the process before change number N.
KILLED = """
def _guard(function):
    def call(*arguments, **more):
        global _left
        _left -= 1
        if _left == 0:
            os._exit(9)
        return function(*arguments, **more)
    return call


if __name__ == "__main__" and (_file := Path(__file__).parents[3] / "kill at.txt").is_file():
    _left = int(_file.read_text())
    _file.unlink()
    for _name in ("replace", "link", "unlink", "rmdir", "mkdir", "fsync"):
        setattr(os, _name, _guard(getattr(os, _name)))
"""


class RealTests(unittest.TestCase):
    """Real processes: the program, the helper with its own copy of Python, and the new program."""

    def setUp(self) -> None:
        self.site = Site()
        self.addCleanup(self.site.server_close)
        self.addCleanup(self.site.shutdown)
        source = (ROOT / "voicecaptions" / "update_helper.py").read_text("utf-8")
        for name, seconds in (("WAIT_FOR_END", 15), ("WAIT_FOR_LOCKS", 2), ("WAIT_FOR_MARK", 5)):
            source, count = re.subn(rf"(?m)^{name} = [0-9.]+", f"{name} = {seconds}.0", source)
            self.assertEqual(count, 1)
        source = source.replace('\nif __name__ == "__main__":\n', KILLED + '\nif __name__ == "__main__":\n')
        program = {"run.py": FAKE_PROGRAM.encode(), "voicecaptions/update_helper.py": source.encode(),
                   "voicecaptions/updater.py": (ROOT / "voicecaptions" / "updater.py").read_bytes().replace(
                       b"NOTE_AFTER = 2.0", b"NOTE_AFTER = 0.1")}
        self.release = NEW_FILES | program | {"run.py": program["run.py"] + b"# new\n", "python/python.exe": b"new python"}
        self.python = {f"python/{file.name}": file.read_bytes() for file in Path(sys.executable).parent.iterdir()
                       if file.is_file()}
        self.release["python/LICENSE.txt"] = self.python["python/LICENSE.txt"]
        self.old = OLD_FOLDER | self.python | program
        self.new = self.release | PERSON
        self.processes: list[subprocess.Popen] = []
        for name in ("python/python312.dll", "python/python.exe"):
            self.assertIn(name, self.python)
        self.site.offer(make_zip(self.release))

    def place(self, does: str = "") -> Path:
        place = Path(tempfile.mkdtemp(prefix="Übung ключ ")).resolve()
        self.addCleanup(FolderCase.delete, self, place)
        self.addCleanup(self.quit, place)
        write_all(place / "Voice Captions 音", self.old)
        (place / "behave.json").write_text(json.dumps({"version": NEW, "does": does, "api": self.site.address + "/api"}))
        return place

    def start(self, place: Path, *arguments: str, **more) -> subprocess.Popen:
        root = place / "Voice Captions 音"
        self.processes.append(process := subprocess.Popen(
            [sys.executable, "-I", "-B", str(root / "run.py"), *arguments], cwd=root,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW | more.get("flags", 0)))
        return process

    def log(self, place: Path) -> list[list]:
        try:
            lines = (place / "program.log").read_text("utf-8").splitlines()
            return [json.loads(line) for line in lines]
        except (OSError, ValueError):  # just being written
            return []

    def wait(self, place: Path, *wanted, count: int = 1, seconds: float = 40) -> int:
        """Until the line came `count` times. The answer is the process of the last one."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            found = [line[0] for line in self.log(place) if line[1:len(wanted) + 1] == list(wanted)]
            if len(found) >= count:
                return found[-1]
            time.sleep(0.05)
        self.fail(f"{wanted} did not come: {[line[1:] for line in self.log(place)]}")

    def idle(self, place: Path) -> None:
        """Until the helper is at its end."""
        update = helper.folder(place / "Voice Captions 音")
        end = time.monotonic() + 30
        while update.is_dir():
            lock = helper.take_lock(update)
            if lock is not None:
                os.close(lock)
                return
            self.assertLess(time.monotonic(), end, "the helper does not end")
            time.sleep(0.05)

    def quit(self, place: Path) -> None:
        """Only programs of this test read this file."""
        (place / "quit").touch()
        self.idle(place)
        for number in {line[0] for line in self.log(place)}:
            self.assertTrue(helper._Program(number).ended(15))
        for process in self.processes:
            if process.args[3].startswith(str(place)):
                process.wait(15)

    def files(self, place: Path) -> dict[str, bytes]:
        return {name: data for name, data in read_all(place / "Voice Captions 音").items()}

    def test_a_good_update(self) -> None:
        place = self.place()
        first = self.start(place, "update")
        pid = self.wait(place, "open", NEW)
        self.idle(place)
        self.assertEqual(first.wait(10), 0)
        self.assertEqual([line[1:] for line in self.log(place)], [
            ["open", OLD, True, 0], ["checking", ""], ["available", ""], ["ready", ""], ["launch", True],
            ["open", NEW, True, 0]])  # the right folder, and no window for text
        self.assertFalse(helper._Program(pid).ended(0.5))  # it goes on without the helper
        self.assertEqual({n: d for n, d in self.files(place).items() if "__pycache__" not in n}, self.new)
        self.assertEqual([p.name for p in (place / "Voice Captions 音" / "update").iterdir()], ["helper", "lock"])
        self.quit(place)
        (place / "quit").unlink()
        self.start(place)
        self.wait(place, "open", NEW, count=2)
        self.assertFalse((place / "Voice Captions 音" / "update").exists())

    def test_a_new_version_that_never_says_that_it_works(self) -> None:
        def once(does: str) -> None:
            place = self.place(does)
            self.start(place, "update")
            pid = self.wait(place, "open", NEW)
            if does == "hang":  # a second helper leaves at once
                place_of_helper = place / "Voice Captions 音" / "update" / "helper"
                second = subprocess.run([place_of_helper / "python.exe", "-I", "-B", place_of_helper / "update_helper.py",
                                         place / "Voice Captions 音", "0", NEW], capture_output=True, timeout=20,
                                        creationflags=subprocess.CREATE_NO_WINDOW)
            self.wait(place, "open", OLD, count=2)
            self.assertTrue(helper._Program(pid).ended(0))
            if does == "hang":
                self.assertEqual((second.returncode, second.stdout), (2, b""))
            self.wait(place, "error", helper.FAILED)
            self.assertEqual({n: d for n, d in self.files(place).items() if "__pycache__" not in n or n in OLD_FOLDER},
                             self.old)
            self.assertEqual([line[2] for line in self.log(place) if line[1] == "open"], [OLD, NEW, OLD])

        with ThreadPoolExecutor(2) as pool:
            list(pool.map(once, ("hang", "crash")))

    def test_files_in_use(self) -> None:
        place = self.place()
        with locked(place / "Voice Captions 音" / "libs" / "numpy" / "core.py"):
            self.start(place, "update")
            self.wait(place, "error", f"{helper.FAILED} {helper.IN_USE}")
        self.assertEqual(self.files(place), self.old)
        self.assertEqual([line[2] for line in self.log(place) if line[1] == "open"], [OLD, OLD])
        # A virus scanner that lets go soon does not stop the update.
        place = self.place()
        with locked(place / "Voice Captions 音" / "Voice Captions.exe"):
            self.start(place, "update")
            self.wait(place, "launch", True)
            time.sleep(0.7)
        self.wait(place, "open", NEW)

    def test_a_killed_helper(self) -> None:
        """The process ends hard before change N. Then the person opens the program again."""
        def once(at: int) -> str:
            place = self.place()
            (place / "kill at.txt").write_text(str(at))
            self.start(place, "update").wait(40)
            self.wait(place, "launch", True)
            self.idle(place)
            time.sleep(0.3)  # a program that it could have started writes its first line
            before = len([line for line in self.log(place) if line[1] == "open"])
            self.start(place)
            self.wait(place, "open", count=max(before, 1) + 1)
            self.idle(place)
            time.sleep(0.3)
            version = [line[2] for line in self.log(place) if line[1] == "open"][-1]
            files = {n: d for n, d in self.files(place).items() if "__pycache__" not in n or n in OLD_FOLDER}
            self.assertEqual({n for n in files if files[n] != (wanted := self.new if version == NEW else self.old).get(n)},
                             {KEPT_CACHE} if version == NEW and KEPT_CACHE in files else set(), (at, version))
            self.assertEqual(set(wanted) - set(files), set(), at)
            return version

        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(once, (3, 60, 130, 190, 240, 290, 340, 400)))
        self.assertEqual(results, sorted(results))
        self.assertEqual(set(results), {OLD, NEW})

    def test_two_starts_after_a_killed_helper(self) -> None:
        """A double click, or an impatient second one, while files are mixed. No file may get lost."""
        def once(pause: float) -> None:
            place = self.place()
            (place / "kill at.txt").write_text("240")
            self.start(place, "update").wait(40)
            self.wait(place, "launch", True)
            self.idle(place)
            self.start(place)
            time.sleep(pause)
            self.start(place)
            self.wait(place, "open", OLD, count=2)
            self.idle(place)
            files = {n: d for n, d in self.files(place).items() if "__pycache__" not in n or n in OLD_FOLDER}
            self.assertEqual({n for n in {*files, *self.old} if files.get(n) != self.old.get(n)}, set(), pause)
            self.assertNotIn("message", [line[1] for line in self.log(place)])

        with ThreadPoolExecutor(8) as pool:
            list(pool.map(once, (0, 0.02, 0.03, 0.05, 0.08, 0.1, 0.15, 0.2)))

    def in_a_job(self, flags: int) -> bool:
        """Some starters put the program into a job. When it closes, Windows ends everything that is still in it."""
        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.CreateJobObjectW.restype = wintypes.HANDLE
        api.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        api.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        api.CloseHandle.argtypes = (wintypes.HANDLE,)
        job = api.CreateJobObjectW(None, None)
        limits = (ctypes.c_byte * 144)()
        ctypes.c_uint32.from_buffer(limits, 16).value = 0x2000 | flags
        self.assertTrue(api.SetInformationJobObject(job, 9, limits, 144))
        place = self.place()
        process = self.start(place, "update", flags=0x00000004)  # it stands still until it is in the job
        self.assertTrue(api.AssignProcessToJobObject(job, int(process._handle)))
        ctypes.WinDLL("ntdll").NtResumeProcess(wintypes.HANDLE(int(process._handle)))
        new = helper._Program(self.wait(place, "open", NEW))
        self.idle(place)
        api.CloseHandle(job)
        return not new.ended(1)

    def test_a_job_that_lets_nothing_out(self) -> None:
        self.assertFalse(self.in_a_job(0))  # the update works, but Windows allows no more than this

    def test_the_end_of_a_job_does_not_end_the_new_program(self) -> None:
        try:
            subprocess.run([sys.executable, "-I", "-c", ""], check=True, creationflags=
                           subprocess.CREATE_BREAKAWAY_FROM_JOB | subprocess.CREATE_NO_WINDOW)
        except PermissionError:
            self.skipTest("this console is itself in a job that lets nothing out")
        self.assertTrue(self.in_a_job(0x0800))


class StartTests(unittest.TestCase):
    def test_the_first_thing_that_run_py_does(self) -> None:
        import run
        with (mock.patch.object(updater, "repair", return_value=True) as repair,
              mock.patch.object(sys, "path", list(sys.path)),
              mock.patch.object(run, "bad_files", side_effect=AssertionError), mock.patch.object(run, "show_error")):
            self.assertEqual(run.main(), 0)
            repair.assert_called_once_with(run.ROOT, run.show_error)

    def test_repair_needs_no_other_parts_of_python(self) -> None:
        """While an update mixes two versions of Python, the .pyd files of one do not work with the other."""
        code = ("import sys, importlib.machinery as m\n"
                "def no(self, *more): raise ImportError('from another Python: ' + self.name)\n"
                "m.ExtensionFileLoader.create_module = no\n"
                "try: import _ctypes\n"
                "except ImportError: pass\n"
                "else: sys.exit('the test does not work')\n"
                "from pathlib import Path\n"
                "sys.path[:0] = [sys.argv[1]]\n"
                "import run\n"
                "from voicecaptions import update_helper as helper, updater\n"
                "root = Path(sys.argv[2])\n"
                "helper._start = lambda command, root, **more: print(command[0]) or sys.exit(0)\n"
                "updater.repair(root, print)\n")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            write_all(root, {"python/python.exe": b"", "voicecaptions/__init__.py": version_file(OLD)})
            write_all(root / "update", {"update.json": json.dumps({"state": "mixed", "version": NEW, "old_version": OLD}).encode()})
            result = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(ROOT), folder], capture_output=True,
                                    text=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=30)
            self.assertEqual((result.stderr, result.returncode), ("", 0))
            self.assertEqual(result.stdout.strip().lower(), str(root / "update/helper/python.exe").lower())

    def test_the_commands_for_both_versions(self) -> None:
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(updater, "NOTE_AFTER", 999):
            root = Path(folder)
            exe = str(root / "Voice Captions.exe")
            for running, old in ((exe, []), (exe.upper(), []),
                                 (r"C:\Python312\pythonw.exe", [r"C:\Python312\pythonw.exe", "-I", str(root / "run.py")])):
                one = Updater(root, OLD, lambda _status: None)
                self.addCleanup(one.stop)
                self.assertFalse(one.launch())  # nothing is ready
                (root / "update").mkdir(exist_ok=True)
                one._found, one._last = updater._Release(NEW, "", "", 1, ""), UpdateStatus("ready")
                with mock.patch.object(sys, "executable", running), \
                        mock.patch.object(helper, "start_helper", return_value=True) as start:
                    self.assertTrue(one.launch())
                start.assert_called_once_with(root, NEW)
                job = helper.read_job(root / "update")
                self.assertEqual((job["state"], job["version"], job["old_version"], job["new"], job["old"]),
                                 ("ready", NEW, OLD, [], old))
                one._last = UpdateStatus("ready")
                with (mock.patch.object(helper, "start_helper", return_value=False),
                      self.assertLogs("voicecaptions.updater", "WARNING")):
                    self.assertFalse(one.launch())
                self.assertEqual(helper.read_job(root / "update")["state"], "")

    def test_the_helper_gets_a_whole_python(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root, update = Path(folder), Path(folder, "update")
            with self.assertRaises(FileNotFoundError):
                helper.make_helper(root)
            write_all(root, {"update/new/python/python.exe": b"new", "update/new/python/python312.zip": b"new"})
            helper.make_helper(root)  # a folder without its own Python uses the new one
            self.assertEqual((update / "helper/python.exe").read_bytes(), b"new")
            write_all(root, {"python/python.exe": b"old", "python/python312.zip": b"old", "python/sub/x": b"1"})
            helper.make_helper(root)
            self.assertEqual((update / "helper/python.exe").read_bytes(), b"new")  # complete, so it stays
            (update / "helper/python312.zip").write_bytes(b"")
            helper.make_helper(root)
            self.assertEqual({n: d for n, d in read_all(update / "helper").items() if n[-1] not in "yn"},
                             {"python.exe": b"old", "python312.zip": b"old", "sub/x": b"1"})
            self.assertEqual((update / "helper/update_helper.py").read_bytes(), Path(helper.__file__).read_bytes())

    def test_long_names(self) -> None:
        self.assertEqual(str(helper.long(Path("C:/a/../b"))), r"\\?\C:\b")
        self.assertEqual(str(helper.long(Path(r"\\server\share\a"))), r"\\?\UNC\server\share\a")
        self.assertEqual(str(helper.long(helper.long(Path("C:/a")))), r"\\?\C:\a")

    def test_free_from_the_helper(self) -> None:
        for allowed in (True, False):
            tried = []

            def popen(command, **how):
                tried.append(how["creationflags"])
                if not allowed and how["creationflags"] & subprocess.CREATE_BREAKAWAY_FROM_JOB:
                    raise PermissionError(13, "this job lets nothing out")
                self.assertEqual((command, how["cwd"]), (["x"], ROOT))
                self.assertEqual({how[name] for name in ("stdin", "stdout", "stderr")}, {subprocess.DEVNULL})
                return "process"

            with mock.patch.object(helper.subprocess, "Popen", popen):
                self.assertEqual(helper._start(["x"], ROOT), "process")
            self.assertTrue(all(flags & subprocess.CREATE_NO_WINDOW for flags in tried))
            self.assertEqual([bool(flags & subprocess.CREATE_BREAKAWAY_FROM_JOB) for flags in tried],
                             [True] if allowed else [True, False])


@contextlib.contextmanager
def locked_folder(path: Path):
    path.mkdir(exist_ok=True)
    (path / "in use").write_bytes(b"")
    with locked(path / "in use"):
        yield


def read_all_free(root: Path, *without: str) -> dict[str, bytes]:
    root = helper.long(root)
    return {name: path.read_bytes() for path in root.rglob("*") if path.is_file()
            and not (name := path.relative_to(root).as_posix()).startswith("update/") and name not in without}


if __name__ == "__main__":
    unittest.main()
