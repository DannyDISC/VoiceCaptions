"""Puts a new version in the place of the old one, and the old one back when something goes wrong.

    python.exe update_helper.py <program folder> <process id of the program> <new version>

It runs with its own copy of Python in update/helper, because Windows does not replace files that are in use.
It must not import other parts of Voice Captions: they change while it works.

What makes it safe when the power goes off at any moment:
- update/update.json says what will change, and all old files have a second name in update/old, before the first change.
- One rename changes one file. So every file is always there, old or new, and the program can always start far
  enough to call repair().
- Going back only needs these two things. It can stop anywhere and start again.

The states in update.json:
  ready    nothing is changed yet
  mixed    some files are old and some are new: the only way is back
  trying   the new version is complete, but it must still show that it works
  stuck    a file is in use, so the old version could not come back yet
  done     only the rest must be deleted

Programs of other versions read these files too: do not change the names or the meaning of anything in "update".
"""

from __future__ import annotations

import csv
import hashlib
import json
import msvcrt
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path

# Not here: ctypes. While files are mixed, repair() may run between two versions of Python, and then the parts of
# Python in other files (.pyd) may not fit.

WAIT_FOR_HELPER = 30.0  # seconds; a virus scanner may look at the new copy of Python first
WAIT_FOR_END = 60.0
WAIT_FOR_LOCKS = 20.0
WAIT_FOR_MARK = 90.0
TRIES = 3               # starts of the helper for one update, before the program helps itself

# Names inside the folder "update"
JOB = "update.json"     # what changes, and how far it is
FILES = "files.json"    # the files in NEW with their SHA-256
NEW, OLD, ASIDE, HELPER = "new", "old", "aside", "helper"
MARK = "started"        # the new program writes it: "started", or "asking" while it waits for the person
NOTE = "note.json"      # why an update did not work, for the person
LOCK = "lock"           # held by the only helper or download that may work here

PROGRAM = "Voice Captions.exe"
FAILED = "The update did not work. Your old version is back."
IN_USE = "Another program uses a file of Voice Captions. Restart your PC, then try the update again."
STUCK = ("The update did not work, and the old version is not complete yet, because another program uses a file of "
         "Voice Captions.\n\nClose other copies of Voice Captions, then press OK to try again. If this message comes "
         "back, restart your PC.")
UNZIP = ("The update did not work, and the old version could not be put back.\n\nRestart your PC and open Voice "
         "Captions again. If this message comes back, unzip the full VoiceCaptions.zip again over this folder. "
         "Your settings and the big AI files stay.")

# Only here, files that the new version does not have are deleted: old code must not stay. Everywhere else, and for
# files of an unknown kind, they stay, because a person may have put them there.
OWN_FOLDERS = ("python", "libs", "voicecaptions", "licenses", "engine/bin")
CODE = (".py", ".pyw", ".pyc", ".pyi", ".pyd", ".dll", ".exe", ".zip", "._pth", ".pth", ".lib")
# These change last and close together, because repair() needs them.
STARTERS = ("voicecaptions", "python", "setup.py", "run.py", PROGRAM)
# All names at the top of a release, for _keep_strangers.
KNOWN = {*STARTERS, "libs", "licenses", "engine", "models", "Start Voice Captions.bat", "Download Files.bat",
         "README.md", "LICENSE", "THIRD-PARTY-NOTICES.md"}


class Problem(Exception):
    """The text is for the person."""


# Files

def folder(root: Path) -> Path:
    return long(root) / "update"


def long(path: Path) -> Path:
    """Without this start, Windows stops at 260 characters."""
    text = os.path.abspath(path)
    if text.startswith("\\\\?\\"):
        return Path(text)
    return Path("\\\\?\\UNC\\" + text[2:] if text.startswith("\\\\") else "\\\\?\\" + text)


def protected(name: str) -> bool:
    """Files of the person, and big files that no release has. An update never touches them."""
    name = name.lower()
    top = name.split("/")[0]
    return (top in ("update", ".git", "crash.txt", "problem-logs") or top.startswith(("settings.json", "log.txt"))
            or name.startswith("engine/translator") or (top == "engine" and name.endswith(".zip"))
            or (top == "models" and (name.endswith((".bin", ".gguf", ".part")) or name.startswith("models/voices/"))))


def patient(work: Callable, *arguments):
    """A virus scanner, or a program that is just ending, holds files for a moment."""
    end = time.monotonic() + WAIT_FOR_LOCKS
    while True:
        try:
            return work(*arguments)
        except PermissionError:
            if time.monotonic() >= end:
                raise
            time.sleep(0.2)


def digest(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def flush(path: Path) -> None:
    """Until Windows has really written a file, a power cut can empty it."""
    with path.open("r+b") as file:
        os.fsync(file.fileno())


def save(path: Path, text: str) -> None:
    """Afterwards the file is the old one or the new one, never a part of it, also after a power cut."""
    part = path.with_name(path.name + ".part")
    with part.open("w", encoding="utf-8") as out:
        out.write(text)
        out.flush()
        os.fsync(out.fileno())
    patient(os.replace, part, path)
    patient(flush, path)   # so that the new name is on the disk too, before anything else happens


def _allow_writing(path: Path) -> None:
    """Windows does not replace or delete a file with the mark "read-only"."""
    try:
        if not path.stat().st_mode & stat.S_IWRITE:
            path.chmod(stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass


def _replace(source: Path, target: Path) -> None:
    _allow_writing(target)
    try:
        os.replace(source, target)
    except OSError as error:
        if getattr(error, "winerror", None) != 17:
            raise
        # "models", for example, can be a link to another disk. Copy first, so that the change is one rename again.
        near = _near(target)
        shutil.copyfile(source, near)
        flush(near)
        os.replace(near, target)


def _near(target: Path) -> Path:
    return target.with_name(target.name + ".update-part")


def _delete(path: Path) -> None:
    _allow_writing(path)
    path.unlink(missing_ok=True)


def delete_tree(path: Path) -> None:
    """What cannot be deleted now is deleted at a later start."""
    def again(function, name, _error) -> None:
        try:
            _allow_writing(Path(name))
            function(name)
        except OSError:
            pass

    if path.is_dir():
        shutil.rmtree(path, onexc=again)


def _delete_empty(root: Path, names: Iterable[str]) -> None:
    """The deepest first. Windows refuses to delete a folder that still has something in it."""
    for name in sorted(names, key=lambda name: -name.count("/")):
        try:
            (root / name).rmdir()
        except OSError:
            pass


def _parents(name: str) -> list[str]:
    parts = name.split("/")[:-1]
    return ["/".join(parts[:count]) for count in range(1, len(parts) + 1)]


# What is in the folder "update"

def take_lock(update: Path) -> int | None:
    """None: another helper or download works here. Windows frees the lock when the program ends, also after a crash."""
    handle = os.open(update / LOCK, os.O_RDWR | os.O_CREAT)
    try:
        msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
    except OSError:
        os.close(handle)
        return None
    return handle


def read_job(update: Path) -> dict:
    """The state is "" when there is no update. An empty command in "new" or "old" means the exe of this folder."""
    job = {"state": "", "version": "", "old_version": "", "changed": {}, "added": [], "removed": [], "folders": [],
           "tries": 0, "repairs": 0, "new": [], "old": []}
    try:
        found = json.loads(patient((update / JOB).read_text, "utf-8"))
        if found["state"] in ("ready", "mixed", "trying", "stuck", "done"):
            return job | found
    except FileNotFoundError:
        return job
    except (ValueError, KeyError, TypeError):
        pass
    # Damaged by the disk. The old files know their places themselves.
    old = update / OLD
    names = [file.relative_to(old).as_posix() for file in old.rglob("*") if file.is_file()]
    return job | {"state": "mixed" if names else "ready", "changed": dict.fromkeys(names, "")}


def set_state(update: Path, job: dict, state: str) -> None:
    save(update / JOB, json.dumps(job | {"state": state}))
    job["state"] = state


def _leave_note(update: Path, version: str, hint: str, reason: str) -> bool:
    """The next program shows it. `reason` is only a kind of problem, for the log."""
    try:
        save(update / NOTE, json.dumps({"version": version, "message": f"{FAILED} {hint}".strip(),
                                        "reason": reason, "shown": False}))
        return True
    except OSError:
        return False


def mark(root: Path, word: str) -> None:
    update = folder(root)
    if (update / JOB).is_file():
        save(update / MARK, word)


def _marked(update: Path) -> str:
    try:
        return (update / MARK).read_text("utf-8").strip()
    except OSError:  # not there, or just being written
        return ""


def tidy(update: Path, *, keep_zip: bool = True, keep_helper: bool = False) -> None:
    """Delete what is left of an update. The job goes last: until then the next start tidies up again."""
    for name in (OLD, NEW, ASIDE, *(() if keep_helper else (HELPER,))):
        delete_tree(update / name)
    files = [update / name for name in (FILES, MARK, MARK + ".part", *(() if keep_helper else (LOCK,)))]
    files += update.glob("*.json.part")
    if not keep_zip:
        files += [*update.glob("*.zip"), *update.glob("*.zip.part"), update / NOTE]
    for file in (*files, update / JOB):
        try:
            _delete(file)
        except OSError:
            pass


def _settle(update: Path, job: dict, **what) -> None:
    """From now on nothing can go back any more, so the old files may go."""
    try:
        set_state(update, job, "done")
    except OSError:
        patient(_delete, update / JOB)
    tidy(update, keep_helper=True, **what)


def _settle_old(update: Path, job: dict, hint: str, reason: str) -> None:
    """The old version is complete."""
    noted = _leave_note(update, job["version"], hint, reason)
    _settle(update, job)
    if not noted:  # the disk was full, and now there is space again
        _leave_note(update, job["version"], hint, reason)


# From the old to the new version, and back

def _old_files(root: Path, files: Iterable[str], same: set[str]) -> list[str]:
    """What the old version had and the new one does not have."""
    new = {name.lower() for name in files}
    packages = set()  # the lists that pip made of everything in libs
    for record in (root / "libs").glob("*.dist-info/RECORD"):
        try:
            with record.open(encoding="utf-8", errors="replace", newline="") as lines:
                packages.update("libs/" + row[0].lower() for row in csv.reader(lines) if row)
        except (OSError, csv.Error):
            pass
    found = []
    for top in OWN_FOLDERS:
        for place, inner, names in os.walk(root / top):
            inner[:] = [name for name in inner if not (os.path.islink(path := os.path.join(place, name))
                                                       or os.path.isjunction(path))]
            for file in names:
                path = Path(place, file).relative_to(root).as_posix()
                name = path.lower()
                if name in new or protected(name):
                    continue
                parts = name.split("/")
                if len(parts) > 2 and parts[-2] == "__pycache__":
                    if "/".join([*parts[:-2], parts[-1].split(".")[0] + ".py"]) in same:
                        continue  # made from a file that does not change
                if (name.endswith(CODE) or name in packages or (top == "libs" and parts[1].endswith(".dist-info"))
                        or (top == "licenses" and Path(name).suffix in ("", ".txt", ".md"))):
                    found.append(path)
    return found


def _is_free(path: Path) -> None:
    """Changes nothing. A file that is in use gives a PermissionError."""
    if path.stat().st_mode & stat.S_IWRITE:
        path.open("r+b").close()


def _keep(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    _delete(target)
    try:
        os.link(source, target)
    except OSError:  # a disk, or a cloud folder, without second names
        shutil.copy2(source, target)
        flush(target)


def plan(root: Path, update: Path, job: dict) -> None:
    """Compare both versions and keep the old files. Nothing in the program folder changes here."""
    if not (root / "run.py").is_file() or not (root / "voicecaptions" / "__init__.py").is_file():
        raise Problem("This is not the folder of Voice Captions.")
    delete_tree(update / OLD)
    files = json.loads((update / FILES).read_text("utf-8"))
    changed: dict[str, str] = {}
    added: list[str] = []
    folders: set[str] = set()
    same: set[str] = set()
    for name, right in files.items():
        if protected(name) or not (update / NEW / name).is_file() or patient(digest, update / NEW / name) != right:
            raise Problem("The new files were damaged. Try the update again.")
        target = root / name
        if target.is_file():
            present = patient(digest, target)
            if present == right:
                same.add(name.lower())
            else:
                changed[name] = present
            continue
        added.append(name)
        missing = [place for place in _parents(name) if not (root / place).is_dir()]
        folders.update(missing)
        if any(os.path.lexists(root / place) for place in (*missing, name)):
            raise Problem("A file or folder with the same name is in the way.")
    removed = _old_files(root, files, same)
    for name in removed:
        changed[name] = patient(digest, root / name)
    for name in changed:
        patient(_is_free, root / name)
    for name in changed:
        _keep(root / name, update / OLD / name)
    for name in files:
        if name.lower() not in same:
            patient(flush, update / NEW / name)
    job.update(changed=changed, added=added, removed=removed, folders=sorted(folders))


def _order(job: dict) -> list[str]:
    """New names come before files that change, so that a new part finds everything that it needs."""
    removed, added = set(job["removed"]), set(job["added"])

    def place(name: str) -> tuple:
        top = name.split("/")[0]
        return STARTERS.index(top) + 1 if top in STARTERS else 0, name not in added, name

    return sorted((name for name in (*added, *job["changed"]) if name not in removed), key=place)


def change(root: Path, update: Path, job: dict) -> None:
    for name in _order(job):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        patient(_replace, update / NEW / name, root / name)
    for name in job["removed"]:
        patient(_delete, root / name)
    _delete_empty(root, {place for name in job["removed"] for place in _parents(name) if place.count("/")})


def undo(root: Path, update: Path, job: dict, wait: float | None = None) -> bool:
    """Put the old version back. True: every old file is there again and right."""
    def back(name: str) -> None:
        target = root / name
        _delete(_near(target))
        if name not in job["changed"]:
            _delete(target)
        elif (kept := update / OLD / name).is_file():  # else it is back already
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_file() and os.path.samefile(kept, target):
                _delete(kept)  # this file was not changed yet
            else:
                _replace(kept, target)

    # The deleted ones first and the new ones last, because the program needs a complete set to start.
    left = list(dict.fromkeys([*job["removed"], *reversed(_order(job))]))
    left = [name for name in left if name in job["changed"]] + [name for name in left if name not in job["changed"]]
    end = time.monotonic() + (WAIT_FOR_LOCKS if wait is None else wait)
    while True:
        failed = []
        for name in left:
            try:
                back(name)
            except OSError:
                failed.append(name)
        left = failed
        if not left or time.monotonic() >= end:
            break
        time.sleep(0.2)
    for number, name in enumerate(left):
        if name in job["changed"] and not (update / OLD / name).is_file():
            continue  # there is nothing to put in its place
        # Windows lets a program in use move to another name, but not disappear.
        try:
            (update / ASIDE).mkdir(exist_ok=True)
            os.replace(root / name, update / ASIDE / f"{time.time_ns()}-{number}")
            back(name)
        except OSError:
            pass
    _delete_empty(root, job["folders"])
    try:
        return (all((root / name).is_file() and right in ("", digest(root / name))
                    for name, right in job["changed"].items())
                and not any((root / name).exists() for name in job["added"]))
    except OSError:
        return False


# Programs

def quiet() -> None:
    """No error boxes of Windows itself, also not from programs that start here."""
    try:
        import ctypes
    except ImportError:  # see the top of this file. "Voice Captions.exe" did this already
        return
    ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002)


def _start(command: list[str], root: Path, **more) -> subprocess.Popen:
    """Free from this process: without a window for text, and outside of its job, which could end it too."""
    for flags in (subprocess.CREATE_BREAKAWAY_FROM_JOB, 0):
        try:
            return subprocess.Popen(command, cwd=root, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    creationflags=subprocess.CREATE_NO_WINDOW | flags,
                                    **({"stdout": subprocess.DEVNULL} | more))
        except PermissionError:  # some jobs do not let a program out
            if not flags:
                raise


def make_helper(root: Path, *, fresh: bool = False) -> None:
    """A copy of Python and of this file, outside of everything that changes."""
    update = folder(root)
    helper, listing = update / HELPER, update / HELPER / FILES
    if not fresh:
        try:
            if all((helper / name).stat().st_size == size for name, size in json.loads(listing.read_text()).items()):
                return
        except (OSError, ValueError, AttributeError):
            pass
    delete_tree(helper)
    source = next((place for place in (long(root) / "python", update / NEW / "python")
                   if (place / "python.exe").is_file()), None)
    if source is None:
        raise FileNotFoundError("python.exe")
    shutil.copytree(source, helper, copy_function=shutil.copyfile, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copyfile(Path(__file__), helper / "update_helper.py")
    save(listing, json.dumps({file.relative_to(helper).as_posix(): file.stat().st_size
                              for file in helper.rglob("*") if file.is_file()}))


def start_helper(root: Path, version: str) -> bool:
    """True: the helper is ready and waits for this program to end."""
    try:
        make_helper(root)
        quiet()
        place = Path(os.path.abspath(root), "update", HELPER)
        process = _start([str(place / "python.exe"), "-I", "-B", str(place / "update_helper.py"),
                          os.path.abspath(root), str(os.getpid()), version], root, stdout=subprocess.PIPE)
    except OSError:
        return False
    answer: list[bytes] = []
    reader = threading.Thread(target=lambda: answer.append(process.stdout.readline()), daemon=True)
    reader.start()
    reader.join(WAIT_FOR_HELPER)
    if answer and answer[0].strip() == b"ready":
        return True
    process.kill()
    try:
        process.wait(10)  # until then it can hold the lock
    except subprocess.TimeoutExpired:
        pass
    return False


class _Program:
    """The program that must end first."""

    def __init__(self, number: int) -> None:
        import ctypes
        self._api = ctypes.WinDLL("kernel32", use_last_error=True)
        self._api.OpenProcess.restype = ctypes.c_void_p
        self._api.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        self._handle = self._api.OpenProcess(0x00100000, False, number)  # SYNCHRONIZE

    def ended(self, seconds: float) -> bool:
        return not self._handle or self._api.WaitForSingleObject(self._handle, int(seconds * 1000)) == 0


def _other_copy(root: Path) -> bool:
    """Whether Voice Captions is open from this folder. The name is the one of is_only_copy in app.py."""
    import ctypes
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.OpenMutexW.restype = ctypes.c_void_p
    api.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = api.OpenMutexW(0x00100000, False,
                            "VoiceCaptions-" + hashlib.sha256(str(root).lower().encode()).hexdigest())
    if handle:
        api.CloseHandle(handle)
    return bool(handle)


def _works(root: Path, update: Path, process: subprocess.Popen) -> bool:
    """Wait until the new program says that its window is open."""
    end = time.monotonic() + WAIT_FOR_MARK
    while True:
        ended = process.poll() is not None  # before the mark, because the mark can come just before the end
        word = _marked(update)
        if word == "started":
            return True
        if ended and not _other_copy(root):
            return False
        if word == "asking":  # it needs a download, and only the person knows how long that takes
            end = time.monotonic() + WAIT_FOR_MARK
        if time.monotonic() >= end:
            return False
        time.sleep(0.2)


def _try_new(root: Path, update: Path, job: dict) -> str:
    """"" when the new version works, else the kind of problem."""
    if job["tries"] >= 2:  # the PC went off twice while it started. That can be its fault
        return "the new version never finished its start"
    job["tries"] += 1
    set_state(update, job, "trying")
    patient(_delete, update / MARK)
    process = patient(_start, job["new"] or [str(root / PROGRAM)], root)
    works = False
    try:
        works = _works(root, update, process)
        ended = process.poll()
    finally:
        if not works and process.poll() is None:
            process.kill()
            process.wait(10)
    if works:
        return ""
    return "the new version did not open a window in time" if ended is None else f"the new version ended early ({ended})"


def work(root: Path, ended: bool = True) -> list[str]:
    """Do what the job needs next. The answer is the program that must be opened then, if any."""
    update, files = folder(root), long(root)
    job = read_job(update)
    old = job["old"] or [str(root / PROGRAM)]
    hint, reason = "", "the change did not finish"
    if job["state"] in ("", "done"):
        tidy(update, keep_helper=True)
        return old
    if job["state"] == "ready":
        try:
            if not ended:
                raise Problem("Voice Captions did not close. Restart your PC, then try the update again.")
            plan(files, update, job)
            set_state(update, job, "mixed")
        except Exception as error:
            _settle_old(update, job, *_explain(error))
            return old
        try:
            change(files, update, job)
            set_state(update, job, "trying")
        except Exception as error:
            job["state"] = "mixed"
            hint, reason = _explain(error)
    if job["state"] == "trying":
        try:
            reason = _try_new(root, update, job)
        except Exception as error:
            hint, reason = _explain(error)
        if not reason:
            _keep_strangers(files, update, job)
            try:
                _settle(update, job, keep_zip=False)
            except OSError:
                pass  # the next start sees the mark and tidies up
            return []
    try:
        set_state(update, job, "mixed")
    except OSError:
        pass  # a full disk must not stop the way back
    if undo(files, update, job):
        _settle_old(update, job, hint, reason)
    else:
        set_state(update, job, "stuck")
    return old


def _explain(error: Exception) -> tuple[str, str]:
    """For the person, and for the log. Texts of Windows can contain the name of the person's folder."""
    if isinstance(error, Problem):
        return str(error), str(error)
    if isinstance(error, PermissionError):
        return IN_USE, "a file is in use"
    if isinstance(error, OSError) and (error.errno == 28 or getattr(error, "winerror", None) == 112):
        return "The disk is full. Make some space, then try again.", "the disk is full"
    return "", type(error).__name__


def _keep_strangers(root: Path, update: Path, job: dict) -> None:
    """A new part of the program had the name of a file that was there already, perhaps one of the person."""
    for name in job["changed"]:
        if name.split("/")[0] not in KNOWN and name not in job["removed"]:
            try:
                os.replace(update / OLD / name, root / (name + ".old"))
            except OSError:
                pass


def main(arguments: list[str]) -> int:
    quiet()
    root, number, version = Path(arguments[0]), int(arguments[1]), arguments[2]
    update = folder(root)
    lock = take_lock(update)
    if lock is None:
        return 2  # another helper is at work, and it opens the program
    program = _Program(number)
    job = read_job(update)
    if job["version"] not in ("", version):
        return 3
    print("ready", flush=True)
    command = job["old"] or [str(root / PROGRAM)]
    try:
        command = work(root, program.ended(WAIT_FOR_END))
    except Exception:
        pass  # update.json still knows how far it is, and the program that opens now goes on from there
    os.close(lock)  # first, because the program looks at it
    if command:
        patient(_start, command, root)
    return 0


# In the program

def version_in(root: Path) -> str:
    try:
        found = re.search(r'^__version__ = "(.+?)"', (root / "voicecaptions" / "__init__.py").read_text("utf-8"), re.M)
    except (OSError, ValueError):
        return ""
    return found[1] if found else ""


def _only_new(root: Path, update: Path, job: dict) -> bool:
    """The person did what UNZIP says: the new version is complete, and an old file is gone for good.

    While all old files are there, a complete new version is not enough: it must still show that it works.
    """
    def right(path: Path, hashed: str) -> bool:
        try:
            return path.is_file() and hashed in ("", digest(path))
        except OSError:  # in use
            return False

    try:
        files = json.loads((update / FILES).read_text("utf-8"))
    except (OSError, ValueError):
        return False
    # Some programs unzip into the present file, and that also changes its second name in OLD.
    return bool(files) and all(right(root / name, new) for name, new in files.items()) and not all(
        right(update / OLD / name, old) or right(root / name, old) for name, old in job["changed"].items())


def repair(root: Path, show: Callable[[str], object] = lambda text: None) -> bool:
    """Finish an update that was stopped, for example by a power cut, and tidy up after a good one.

    True: this program must end now, because the helper works in its folder and opens it again.
    """
    update = folder(root)
    if not update.is_dir():
        return False
    lock = None
    try:
        lock = take_lock(update)
        job = read_job(update)
        state = job["state"]
        if lock is None:
            # The person opened the program while the helper works. A message would keep files in use.
            return state in ("ready", "mixed", "stuck")
        by_hand = job["version"] and version_in(long(root)) not in ("", job["version"], job["old_version"])
        works = state == "trying" and _marked(update) == "started"
        if state in ("mixed", "stuck") and not by_hand:
            by_hand = _only_new(long(root), update, job)
        if works or by_hand:  # good, or the person unzipped a version over it
            _keep_strangers(long(root), update, job)
            _settle(update, job, keep_zip=False)
            state = "done"
        if state in ("", "ready") and _other_copy(root):
            return False  # it may have a new version ready, and needs these files
        if state in ("", "ready", "done"):
            os.close(lock)
            lock = None
            tidy(update)
            _delete_empty(update.parent, ["update"])
            return False
        if state == "stuck":
            show(STUCK)
        job["repairs"] += 1
        try:
            set_state(update, job, state)
        except OSError:
            pass  # a full disk must not stop the way back
        os.close(lock)
        lock = None
        if job["repairs"] <= TRIES and start_helper(root, job["version"]):
            return True
        if state == "trying":
            return False  # complete, and it runs
        lock = take_lock(update)
        if lock is None or read_job(update)["state"] not in ("mixed", "stuck"):
            return True  # another copy was faster: its helper works here, and it opens the program
        # The helper cannot work, so this program does it. Files that it uses itself only change their names.
        if undo(long(root), update, job, wait=0):
            _settle_old(update, job, "", "stopped, and repaired without the helper")
            _start(job["old"] or [str(root / PROGRAM)], root)
        else:
            show(UNZIP)
        return True
    except Exception:
        return False  # a problem here must never keep the program from starting
    finally:
        if lock is not None:
            os.close(lock)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
