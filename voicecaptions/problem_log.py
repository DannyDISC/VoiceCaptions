"""Sends problems to the developer, when the person turned that on in Settings. It is off at first.

log.txt stays normal text on this PC and is never sent. This is a second text with stricter rules: warnings, errors and
the few messages of NEWS. Only the words that are written in this program go into it, and numbers. Other words, such as
the name of a headset, are left out, except in the messages of KNOWN: there they come from this program, from Windows, or
from the speech server and the graphics driver, and folders are taken out. So a new log message can never send something
private by mistake. The person can read the same text in Settings.

Each start of the program has its own random number and no name. But two logs with the same processor, graphics card and
driver are probably from the same PC. The text is locked on this PC (see locked.py). The server (see log-server) cannot
read it, and deletes it after 30 days.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from . import __version__
from .events import LogNews
from .locked import LIMIT, lock

log = logging.getLogger("voicecaptions.problem_log")

ADDRESS = "https://app.dannydeaf.com/voicecaption/v1/logs"
# Base64. It can only lock. The key that opens the logs is only with the developer. Without a key, nothing is shown in
# Settings and nothing can be sent
PUBLIC_KEY = (
    "UlNBMQAMAAADAAAAgAEAAAAAAAAAAAAAAQABtdwXzuG18tPqcZ5OTZGd3EqDkH1fkKMV9x0pJ3xBQOgapIXeSJVDz4Si2QHgMGsfrj10uw+Z"
    "olnE/cinXqQnIX3gFZvN3eIYUFmjLVYgS+I6sCtVk7gBav3WJFWjMG4VcmyM2U0LPnZUJ7bzMW3mVme/lz+KR7BZWKYvG9+FPIz4KMcL+gGF"
    "oSuzn1YCv+YB+6QZFupnNK/CcQrn5199g29pbMFXXsEd49y+rUBA1gynfmAqtBc7eOGy/l81iV9E3ZbASx9jeCJpgQIyObqwuMeeeDNszk0j"
    "5sOwuFI2rrdFmGDFRYavRqIcv8Uw5ynilE1ADZLUZZcd2RpJueoP9mQ6U28vodSazb40374JYpCnxrxtgOYXxqfuzuX3kNpfrrTpZlZDPJCl"
    "QWAhcEVpfgqwQZZ5mDXwrC0wgOwb5tLMTP6c893UJsKPE5FCo2BRiYNdbBO8kgYww8mjJ77DXFtpIwEONAKFDqQYaSsN9ygAphEx0V/dlUln"
    "6yakdF7R")
FOLDER = "problem-logs"
KEEP = 31 * 24 * 3600        # seconds. The server deletes a log 30 days after its first package
FIRST, AGAIN = 15.0, 300.0   # seconds: the first look after the start, and the time between two looks
PACKAGE = LIMIT              # bytes of text in one package
LINES = 3000                 # of one start
SAME = 30                    # times that one message is written
WAITING = 10                 # logs that wait for the internet
NEVER = (400, 410, 413)      # answers of the server for a package that it can never take
GONE = 1 << 40               # more than a file can have
CRASHED = "the program did not end normally"
CLOSED = "closed"

# Messages whose words come from this program, from Windows or from the maker of a graphics card.
KNOWN = {
    "app": ("started: %s", "choices: %s", "the window had a problem: %s", "%s failed", "stopping %s failed", "the search for voices did not work: %s",
            "could not delete the files of %s: %s", "could not delete the files of an AI voice: %s"),
    "ai_voice": ("the AI voice %s is ready after %.1f s, on the %s", "%s for the AI voice, so it uses Vulkan",
                 "a download ended with %s", "the download of a voice did not work: %s"),
    "found_voice": ("a voice was left out: %s",),
    "speech": ("graphics cards: %s; used: %s", "the speech AI cannot run on this PC: %s", "%s", "missing files: %s",
               "the speech server did not answer (%s)",
               "the speech server %s (exit code %s, graphics memory in use: %.1f GB): %s"),
    "translation": ("the translator is ready with %s", "the translator stopped (%s)", "a translation failed (%s)",
                    "%s did not work for the translator, so it uses Vulkan"),
    "updater": ("update: %s",),
    "voice": ("VRChat did not say what it hears: %s", "the AI voice did not start: %s", "the voice did not work: %s"),
}
# Messages about the PC. They stay when the person turns the sending off and on again.
ABOUT = ("started: %s", "choices: %s", "graphics cards: %s; used: %s")
# All other messages that are not a problem are not sent, for example that a message was spoken.
NEWS = (*ABOUT, "the AI voice %s is ready after %.1f s, on the %s", "the translator is ready with %s",
        "graphics memory is full: the AI voice moves to the processor", "made the smaller speech AI in %.0f s")
_OWN_ERRORS = ("_Problem", "_CannotRun")   # their words are written in this program
_ENGINE = re.compile(r"(ggml|whisper|llama|vk|error|terminate|\s*what\(\))", re.I)   # lines of the speech server
_PLACE = re.compile(r"(?:[A-Za-z]:|%\w+%|~)?[\\/].*")   # to the end: the name of a folder can have every letter
_ADDRESS = re.compile(r"\S+@\S+|\b\d{1,3}(?:\.\d{1,3}){3}\b(?!\.)")
LEFT_OUT = "(left out)"


def _number(error: BaseException) -> str:
    for name in ("winerror", "errno", "hresult"):
        if type(number := getattr(error, name, None)) is int:
            return f" {number}"
    return ""


def _tidy(text: str) -> str:
    """Known words can still have a folder in them, and its name is often the name of a person."""
    text = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    text = " | ".join(_ADDRESS.sub("(address)", _PLACE.sub("(folder)", part)) for part in text.split(" | "))
    if len(name := Path.home().name) > 2:
        text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", "(name)", text, flags=re.I)
    return text[:400]


def _value(value: object, known: bool) -> object:
    if value is None or type(value) in (bool, int, float):
        return value
    if isinstance(value, BaseException) and not (known and type(value).__name__ in _OWN_ERRORS):
        return type(value).__name__ + _number(value)
    return _tidy(str(value)) if known else LEFT_OUT


def trace(error: BaseException | None) -> str:
    """Where it happened, without the words of the error: they can have a private name in them."""
    parts = []
    while error is not None and len(parts) < 4:
        places, step = [], error.__traceback__
        while step:
            code = step.tb_frame.f_code
            places.append(f"{Path(code.co_filename).name}:{step.tb_lineno} {code.co_name}")
            step = step.tb_next
        parts.append(f"{type(error).__name__}{_number(error)} at {' > '.join(places[-8:])}")
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return " | after ".join(parts)


def clean(record: logging.LogRecord) -> str:
    """A log message in the words that may be sent."""
    module = record.name.rpartition(".")[2]
    words = record.msg if isinstance(record.msg, str) else LEFT_OUT
    if record.args:
        given = record.args if isinstance(record.args, tuple) else ()
        known = words in KNOWN.get(module, ())
        values = [_value(value, known) for value in given]
        if known and words.startswith("the speech server %s ("):
            lines = str(given[-1]).split(" | ")
            values[-1] = " | ".join(_tidy(line) for line in lines if _ENGINE.match(line))[-600:] or LEFT_OUT
        try:
            words = words % tuple(values)
        except (TypeError, ValueError):
            words = LEFT_OUT
    if record.exc_info and record.exc_info[1]:
        words += f" [{trace(record.exc_info[1])}]"
    return f"{record.levelname} {module}: {words}".replace("\n", " ")


@dataclass
class _Start:
    """One start of the program, and how much of its text is on the server."""

    id: str
    code: str        # with it, this PC can delete the log. The server knows only its SHA-256
    begun: float
    sent: int = 0    # bytes
    parts: int = 0
    tried: float = 0      # time of the last try. The server perhaps has something, also when no answer came
    delete: bool = False  # the person wants it deleted, and the server did not say yet that it is gone


class ProblemLog(logging.Handler):
    """Collects the text from the first moment. It is written to a file and sent only while it is on."""

    def __init__(self, root: Path, tell: Callable[[LogNews], None], address: str = "", key: str = "") -> None:
        super().__init__(logging.INFO)
        self._folder, self._tell = root / FOLDER, tell
        self._address, self._key = address or ADDRESS, base64.b64decode(key or PUBLIC_KEY)
        self._began, self._begun = time.monotonic(), time.time()
        self._lines: deque[str] = deque(maxlen=LINES)
        self._count = Counter()
        self._all = 0
        self._starts: list[_Start] = []
        self._now: _Start | None = None
        self._files = threading.RLock()
        self._wake = threading.Event()
        self._closing = self._on = self._deleting = False
        self._collect = True     # also before the person says yes, to show what would be sent
        self._about: deque[str] = deque(maxlen=20)
        self._state = "Off. Nothing is sent."
        self._thread: threading.Thread | None = None

    # ---- the text

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if record.name == log.name or record.levelno < logging.WARNING and record.msg not in NEWS:
                return
            with self._files:
                if record.msg in ABOUT:
                    self._about.append(self._line(clean(record)))
                if not self._collect:
                    return
                self._count[record.msg] += 1
                if (count := self._count[record.msg]) <= SAME:
                    self._add(clean(record) + (" (it is not written again)" if count == SAME else ""))
        except Exception:   # a log must never stop the program
            pass

    def _line(self, words: str) -> str:
        return f"+{time.monotonic() - self._began:.1f} {words}"

    def _add(self, words: str, last: bool = False) -> None:
        self._all += 1
        if self._all > LINES and not last:
            return
        line = self._line(words)
        self._lines.append(line)
        if self._now:
            self._write(self._now, line + "\n")

    def text(self) -> str:
        with self._files:
            day = time.strftime("%Y-%m-%d", time.gmtime(self._begun))
            return "\n".join([f"Voice Captions {__version__}, {day}", *self._lines])

    # ---- files

    def _path(self, start: _Start) -> Path:
        return self._folder / f"{start.id}.txt"

    def _remove(self, start: _Start) -> None:
        """Another program can have the file open. Then the next start deletes it, see _tidy_up."""
        try:
            self._path(start).unlink(missing_ok=True)
        except OSError:
            pass

    def _write(self, start: _Start, text: str) -> None:
        try:
            with self._path(start).open("ab") as file:
                file.write(text.encode("utf-8", "replace"))
        except OSError:
            pass

    def _load(self) -> None:
        try:
            for item in json.loads((self._folder / "sent.json").read_text(encoding="utf-8")):
                start = _Start(**item)
                if (re.fullmatch(r"[0-9a-f]{32}", start.id) and re.fullmatch(r"[0-9a-f]{64}", start.code)
                        and type(start.sent) is type(start.parts) is int
                        and type(start.delete) is bool):
                    now = time.time()   # a clock that was wrong must not make it older or younger
                    start.begun, start.tried = min(float(start.begun), now), min(float(start.tried), now)
                    self._starts.append(start)
        except (OSError, ValueError, TypeError):
            pass

    def _save(self) -> None:
        with self._files:
            try:
                self._folder.mkdir(exist_ok=True)
                new = self._folder / "sent.json.part"
                with new.open("w", encoding="utf-8") as file:
                    file.write(json.dumps([asdict(start) for start in self._starts]))
                    file.flush()
                    os.fsync(file.fileno())   # a PC that stops suddenly is when it is needed
                os.replace(new, self._folder / "sent.json")
            except OSError:
                pass

    def _tidy_up(self) -> None:
        """Forget what the server has deleted, and delete texts that nothing knows any more."""
        with self._files:
            old = [start for start in self._starts
                   if start is not self._now and time.time() - (start.tried or start.begun) >= KEEP]
            waiting = [start for start in self._starts if start is not self._now and self._path(start).exists()]
            for start in old + waiting[:-WAITING]:
                self._remove(start)
            self._starts = [start for start in self._starts if start not in old]
            known = {start.id for start in self._starts}
            for path in self._folder.glob("*.txt"):
                if re.fullmatch(r"[0-9a-f]{32}", path.stem) and path.stem not in known:
                    self._remove(_Start(path.stem, "", 0))

    # ---- from the window

    def start(self, on: bool) -> None:
        if not self._key:
            return
        self._load()
        with self._files:
            for start in self._starts:   # what the last start could not send any more
                try:
                    last = self._path(start).read_bytes().rstrip().rpartition(b"\n")[2].decode("utf-8", "replace")
                except OSError:
                    continue
                if last != CLOSED and not last.endswith(f"INFO app: {CLOSED}"):
                    self._write(start, f"\nERROR app: {CRASHED}\n{CLOSED}\n")
            if not on:
                self._drop()
        self._tidy_up()
        if any(start.delete for start in self._starts):   # the program was closed before it was done
            self._deleting, self._state = True, "Deleting your logs."
        self.set_on(on)
        self.look()
        self._wake.clear()   # the start of the program is more important
        self._thread = threading.Thread(target=self._run, name="problem-log", daemon=True)
        self._thread.start()

    def set_on(self, on: bool) -> None:
        if not self._key or on == self._on:
            return
        with self._files:
            self._on = self._collect = on
            if on and self._now is None:
                self._now = _Start(secrets.token_hex(16), secrets.token_hex(32), self._begun)
                self._starts.append(self._now)
                self._save()
                self._write(self._now, self.text() + "\n")
            elif not on:
                self._drop()
            self._state = "On. The first part is sent in a moment." if on else "Off. Nothing is sent."
        self.look()
        self._wake.set()

    def _drop(self) -> None:
        """What was not sent yet is not sent any more. The numbers stay, so that the person can delete the logs."""
        some, was_on, self._now = bool(self._starts), self._now, None
        for start in self._starts:
            self._remove(start)
            start.sent = GONE   # also when another program holds the file open: a later yes does not send it
        if was_on:   # a later yes is only for what comes after it
            self._lines.clear()
            self._lines.extend(self._about)
            self._count.clear()
            self._all = len(self._lines)
        self._starts = [start for start in self._starts if start.tried]
        if some:
            self._save()

    def look(self) -> None:
        """Tell the window how it is."""
        with self._files:
            state = self._state
            if self._on and not self._deleting and any(start.delete for start in self._starts):
                state += " Your old logs are not deleted yet. The program tries again later."
            news = LogNews(bool(self._key), state, sum(start.tried > 0 for start in self._starts),
                           self.text(), self._deleting)
        if not self._closing:
            self._tell(news)

    def delete(self) -> None:
        """Delete everything that this PC sent. It also turns the sending off, the window does that in the settings."""
        self.set_on(False)
        with self._files:
            for start in self._starts:
                start.delete = True   # saved, so the next start goes on when the program is closed now
            self._save()
            self._deleting, self._state = True, "Deleting your logs."
        self.look()
        self._wake.set()

    def stop(self) -> None:
        """Never wait for the internet here. The next start sends the rest."""
        with self._files:
            if self._now:
                self._add("INFO app: " + CLOSED, last=True)
            self._closing, self._now = True, None
        self._wake.set()

    # ---- its own thread

    def _run(self) -> None:
        self._wake.wait(FIRST)
        while not self._closing:
            self._wake.clear()
            try:
                if any(start.delete for start in self._starts):
                    self._delete_all()
                if self._on:
                    self._send_all()
            except Exception as error:
                log.warning("the problem log had a problem: %s", type(error).__name__)
            self._wake.wait(AGAIN)

    def _ask(self, method: str, path: str, headers: dict[str, str], data: bytes | None = None) -> int:
        """The answer of the server, or 0 when it cannot be reached."""
        import http.client
        import urllib.error
        import urllib.request

        class Straight(urllib.request.HTTPRedirectHandler):   # only to our own address
            def redirect_request(self, *_):
                return None

        request = urllib.request.Request(self._address + path, data, {
            "User-Agent": "VoiceCaptions", "Content-Type": "application/octet-stream"} | headers, method=method)
        try:
            with urllib.request.build_opener(Straight).open(request, timeout=20) as answer:
                return answer.status
        except urllib.error.HTTPError as error:
            error.close()
            return error.code
        except (OSError, http.client.HTTPException):
            return 0

    def _send_all(self) -> None:
        self._tidy_up()
        good, new, answer = True, False, 0
        for start in [start for start in self._starts if not start.delete]:
            while good and self._on and not self._closing:
                try:
                    with self._files, self._path(start).open("rb") as file:
                        file.seek(start.sent)
                        text = file.read(PACKAGE)
                except OSError:
                    break
                text = text[:text.rfind(b"\n") + 1]
                if not text:
                    if start is not self._now:
                        self._remove(start)
                    break
                box = lock(self._key, text, f"{start.id}/{start.parts}")
                with self._files:
                    if not self._on:
                        return
                    start.tried = time.time()   # each time: the 30 days of the server begin when it takes the first one
                    self._save()
                check = hashlib.sha256(start.code.encode()).hexdigest()
                answer = self._ask("PUT", f"/{start.id}/{start.parts}", {"X-Log-Check": check}, box)
                with self._files:
                    if answer in (200, 201):
                        start.sent, start.parts, new = start.sent + len(text), start.parts + 1, True
                    elif answer in NEVER:
                        start.sent = self._path(start).stat().st_size if self._path(start).exists() else start.sent
                    else:
                        good = False
                        break
                    self._save()
        with self._files:
            if not self._on:
                return
            if new:
                self._state = f"On. Last part sent at {time.strftime('%H:%M')}."
            elif not good:
                self._state = ("On. The server did not take it now." if answer else
                               "On. The server cannot be reached now.") + " The program tries again later."
        self.look()

    def _delete_all(self) -> None:
        for start in [start for start in self._starts if start.delete]:
            if self._closing:
                return
            answer = self._ask("DELETE", f"/{start.id}", {"X-Log-Code": start.code})
            if answer in (200, 404, 410):   # it is gone
                with self._files:
                    self._starts = [one for one in self._starts if one is not start]
                    self._save()
            elif not answer:
                break   # no internet: do not wait for each one
        with self._files:
            self._deleting = False
            if not self._on:
                left = any(start.delete for start in self._starts)
                self._state = ("Your logs are not deleted yet, because the server cannot do it now. The program tries "
                               "again later." if left else "Your logs are deleted. Nothing is sent.")
        self.look()
