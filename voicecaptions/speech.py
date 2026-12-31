"""Speech to English text: finds the sentences in the sound and has Whisper translate them.

SpeechPipeline.feed() gets the sound. A small voice detector (Silero) marks where people speak, the
Segmenter cuts that into sentences, and one worker thread sends them to SpeechEngine, which runs
whisper-server.exe on the graphics card (AMD, NVIDIA or Intel, through Vulkan). Nothing leaves this PC, and no text is written to the log.
"""

from __future__ import annotations

import ctypes
import http.client
import io
import itertools
import json
import logging
import os
import re
import socket
import subprocess
import threading
import time
import uuid
import wave
import zlib
from collections import deque
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np
import onnxruntime

from . import pc
from .events import BLOCK, MISSED, SAMPLE_RATE, UNCLEAR, UNSURE, Caption

log = logging.getLogger("voicecaptions.speech")

BLOCK_SECONDS = BLOCK / SAMPLE_RATE

LANGUAGES: dict[str, str] = {
    "af": "Afrikaans", "sq": "Albanian", "am": "Amharic", "ar": "Arabic", "hy": "Armenian",
    "as": "Assamese", "az": "Azerbaijani", "ba": "Bashkir", "eu": "Basque", "be": "Belarusian",
    "bn": "Bengali", "bs": "Bosnian", "br": "Breton", "bg": "Bulgarian", "my": "Burmese",
    "yue": "Cantonese", "ca": "Catalan", "zh": "Chinese", "hr": "Croatian", "cs": "Czech",
    "da": "Danish", "nl": "Dutch", "en": "English", "et": "Estonian", "fo": "Faroese",
    "fi": "Finnish", "fr": "French", "gl": "Galician", "ka": "Georgian", "de": "German",
    "el": "Greek", "gu": "Gujarati", "ht": "Haitian Creole", "ha": "Hausa", "haw": "Hawaiian",
    "he": "Hebrew", "hi": "Hindi", "hu": "Hungarian", "is": "Icelandic", "id": "Indonesian",
    "it": "Italian", "ja": "Japanese", "jw": "Javanese", "kn": "Kannada", "kk": "Kazakh",
    "km": "Khmer", "ko": "Korean", "lo": "Lao", "la": "Latin", "lv": "Latvian",
    "ln": "Lingala", "lt": "Lithuanian", "lb": "Luxembourgish", "mk": "Macedonian", "mg": "Malagasy",
    "ms": "Malay", "ml": "Malayalam", "mt": "Maltese", "mi": "Maori", "mr": "Marathi",
    "mn": "Mongolian", "ne": "Nepali", "no": "Norwegian", "nn": "Nynorsk", "oc": "Occitan",
    "ps": "Pashto", "fa": "Persian", "pl": "Polish", "pt": "Portuguese", "pa": "Punjabi",
    "ro": "Romanian", "ru": "Russian", "sa": "Sanskrit", "sr": "Serbian", "sn": "Shona",
    "sd": "Sindhi", "si": "Sinhala", "sk": "Slovak", "sl": "Slovenian", "so": "Somali",
    "es": "Spanish", "su": "Sundanese", "sw": "Swahili", "sv": "Swedish", "tl": "Tagalog",
    "tg": "Tajik", "ta": "Tamil", "tt": "Tatar", "te": "Telugu", "th": "Thai",
    "bo": "Tibetan", "tr": "Turkish", "tk": "Turkmen", "uk": "Ukrainian", "ur": "Urdu",
    "uz": "Uzbek", "vi": "Vietnamese", "cy": "Welsh", "yi": "Yiddish", "yo": "Yoruba",
}


# ---------------------------------------------------------------- results

@dataclass(frozen=True)
class Piece:
    """One part of Whisper's answer, with how sure Whisper was about it."""

    text: str              # with a space in front if it starts a new word
    avg_logprob: float     # 0 is certain, below about -1 is a guess
    no_speech_prob: float  # 0..1


@dataclass(frozen=True)
class Result:
    text: str
    language: str                # English name, "" if unknown
    language_code: str           # the language Whisper was told, or heard
    language_probability: float  # how sure Whisper is about that language, 0 if not measured
    no_speech_prob: float
    avg_logprob: float
    pieces: tuple[Piece, ...] = ()
    probabilities: dict[str, float] = field(default_factory=dict)  # language code -> 0..1


def _read_answer(answer: dict, asked: str) -> Result:
    """Turn the server's JSON into a Result."""
    pieces = []
    for segment in answer.get("segments") or []:
        text = str(segment.get("text", ""))
        if text.strip():
            pieces.append(Piece(text, float(segment.get("avg_logprob", 0.0)),
                                float(segment.get("no_speech_prob", 0.0))))
    probabilities = {code: float(p) for code, p in (answer.get("language_probabilities") or {}).items()
                     if code in LANGUAGES}
    code = asked
    if code == "auto":
        code = max(probabilities, key=probabilities.__getitem__) if probabilities else ""
    weights = [max(len(p.text), 1) for p in pieces]
    return Result(
        # A piece can end in the middle of a word, so only Whisper's own spaces count.
        text=" ".join("".join(p.text for p in pieces).split()),
        language=LANGUAGES.get(code, ""),
        language_code=code,
        language_probability=probabilities.get(code, 0.0),
        no_speech_prob=max((p.no_speech_prob for p in pieces), default=1.0),
        avg_logprob=float(np.average([p.avg_logprob for p in pieces], weights=weights)) if pieces else 0.0,
        pieces=tuple(pieces),
        probabilities=probabilities,
    )


# ---------------------------------------------------------------- Windows job object

class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD),
    ]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimits), ("IoInfo", ctypes.c_uint64 * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _TiedProcesses:
    """Windows ends every process in the job as soon as our program is gone, even after a crash."""

    _KILL_ON_JOB_CLOSE = 0x2000
    _PROCESS_MEMORY = 0x100
    _EXTENDED_LIMITS = 9

    def __init__(self, memory: int = 0) -> None:
        """`memory`: the most bytes that one process may use, 0 for no limit."""
        self._api = ctypes.WinDLL("kernel32", use_last_error=True)
        self._api.CreateJobObjectW.restype = wintypes.HANDLE
        self._api.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        self._api.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        self._api.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self._api.CloseHandle.argtypes = [wintypes.HANDLE]
        self._handle = self._api.CreateJobObjectW(None, None)
        if not self._handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = _ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = self._KILL_ON_JOB_CLOSE | (self._PROCESS_MEMORY if memory else 0)
        limits.ProcessMemoryLimit = memory
        if not self._api.SetInformationJobObject(self._handle, self._EXTENDED_LIMITS,
                                                 ctypes.byref(limits), ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())

    def add(self, process: subprocess.Popen) -> None:
        if not self._api.AssignProcessToJobObject(self._handle, int(process._handle)):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self) -> None:
        if self._handle:
            self._api.CloseHandle(self._handle)
            self._handle = None


# ---------------------------------------------------------------- the engine

class _CannotRun(Exception):
    """A reason that does not go away by trying again. Its text is for the person."""


class SpeechEngine:
    """Owns whisper-server.exe: starts it, restarts it when it dies, and sends it sound.

    It also helps itself on PCs that nobody has tested: it picks the fastest graphics card, takes the
    smaller AI when the memory is too small, and after crashes leaves out what drivers have trouble with.
    """

    MODELS = {"best": "ggml-large-v3-q5_0.bin", "fast": "ggml-medium-q5_0.bin"}

    _FULL = "ggml-large-v3.bin"   # the Best AI of versions before 1.8.0, which needs twice the graphics memory

    _LOAD_SECONDS = 180.0     # a slow disk needs long for the big model
    _REQUEST_SECONDS = 12.0   # normal is under 1 s, the slowest known one 3.5 s; longer means the server hangs
    _MAX_REFUSED = 5          # in a row; each sentence is tried three times
    _STABLE_SECONDS = 60.0
    _MAX_WAIT = 30.0
    _MAX_CRASHES = 2          # then the safe graphics mode is used
    _FIRST_SECONDS = 60       # the first request makes the graphics programs, which some drivers do slowly
    _GOOD_RUN = 6 * 3600      # after this many seconds without trouble, crashes before it are forgotten.
    #                           On a tester's PC the driver failed every one to three hours, always during a game
    _SLOW_SECONDS = 5         # a card that needs this long for one request is too slow for the Best AI

    _CARD = re.compile(rb"ggml_vulkan: (\d+) = (.+) \(.*\) \| uma: (\d)")
    _NEW_DRIVER = "Install the newest driver for your graphics card, then restart the PC."
    EXPERIMENTAL = "Experimental mode for older processors. Captions may be slow."
    _TOO_OLD = "The speech AI cannot run on this processor. You can still type replies."
    _COMPAT_MISSING = ("Experimental mode could not start. Extract VoiceCaptions.zip again in a folder "
                       "where you can save files.")
    _DAMAGED = ('Speech AI files are missing or damaged. Open "Download Files.bat" to get them again. '
                "Then close Voice Captions and open it again.")
    _NO_CARD = "No graphics card for the speech AI was found. " + _NEW_DRIVER
    _NO_ANSWER = "The graphics card is too slow for the speech AI, or its driver hangs. " + _NEW_DRIVER
    _NO_MEMORY = "There is not enough graphics memory for the speech AI. Close other programs or games."
    _OLD_PROCESSOR, _NO_FILE, _BAD_FILE = 0xC000001D, 0xC0000135, 0xC000007B   # exit codes of Windows
    _CARD_RESET = 0xC0000374  # how the server ends when Windows restarts the graphics card under it

    def __init__(self, root: Path, model: str, on_status: Callable[[str, str], None], safe: bool = False,
                 on_note: Callable[[str], None] = lambda _message: None) -> None:
        self._engine_dir = Path(root) / "engine"
        self._exe = self._engine_dir / "bin" / "Release" / "whisper-server.exe"
        self.experimental = not pc.has_avx2()
        self._model = Path(root) / "models" / self.MODELS.get(model, self.MODELS["best"])
        self._safe = safe
        self._card: tuple[int, str] | None = None   # number and name of the graphics card
        self._hidden_card = ""      # a faster one that the engine cannot see
        self._trouble = ""          # of the last start: "no card", "memory", "slow" or "hangs"
        self._crashes = 0
        self._failed = False        # the last request got no answer, so this program ended the server
        self._worked = False        # it was ready at least once, so this PC can do it
        self._on_status = on_status
        self._on_note = on_note
        self.took: Callable[[float], None] = lambda seconds: None  # hears how long each request took
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._request = threading.Lock()
        self._state = threading.Lock()   # guards _process and _thread
        self._process: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._port = 0
        # The server answers every program and web page on this PC. A secret address keeps them out.
        self._secret = "/" + uuid.uuid4().hex
        self._refused = 0

    @property
    def ready(self) -> bool:
        return self._ready.is_set()

    @property
    def safe(self) -> bool:
        """Whether it leaves out what some drivers have trouble with. It can turn this on itself."""
        return self._safe

    @property
    def fast(self) -> bool:
        """Whether the Fast AI runs. It can change to it itself."""
        return self._model.name == self.MODELS["fast"]

    @property
    def summary(self) -> str:
        """What runs where, for the settings page and for a problem report."""
        name = "Fast" if self.fast else "Best (big file)" if self._model.name == self._FULL else "Best"
        card = self._card[1] if self._card else "unknown graphics card"
        text = f"Speech AI in use: {name}, on {card}, safe graphics mode {'on' if self._safe else 'off'}"
        if self.experimental:
            text += "\n" + self.EXPERIMENTAL
        return f"{text}\nNot used: {self._hidden_card} (see README.md, Problems)" if self._hidden_card else text

    def start(self) -> None:
        # Without this, Windows itself shows error boxes, again and again, when a file of the engine is missing
        # or damaged, or when it crashes. The engine gets this setting from this program.
        ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002)   # SEM_FAILCRITICALERRORS, SEM_NOGPFAULTERRORBOX
        with self._state:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="speech-engine", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._ready.clear()
        self._kill()
        with self._state:
            thread, self._thread = self._thread, None
        if thread and thread is not threading.current_thread():
            thread.join(5)

    def translate(self, audio: np.ndarray, language: str = "auto", detect: bool = True,
                  timestamps: bool = True, english: bool = True) -> Result | None:
        """Translate up to 30 s of sound to English. Blocks. None if the engine cannot answer now.

        english=False writes the words down in the language in which they are spoken.

        detect=False skips measuring the language, which saves about a quarter of the graphics card's work
        when the language is already known. timestamps=False helps when an answer stopped too early, and for
        sound that ends in the middle of a sentence: otherwise Whisper likes to invent the end of it.
        """
        if not self.ready:
            return None
        if language not in LANGUAGES:
            language = "auto"   # the server crashes on a code that it does not know
        if language == "yue" and self.fast:
            language = "zh"
        with self._request:
            if not self.ready:
                return None
            begin = time.perf_counter()
            try:
                answer = self._post(audio, language, detect or language == "auto", timestamps, english=english)
            except (OSError, http.client.HTTPException, ValueError) as error:
                if self._stop.is_set():
                    return None
                log.warning("the speech server did not answer (%s)", type(error).__name__)
                self._failed = isinstance(error, (TimeoutError, ValueError))   # else it ended by itself
                # It is dead or it hangs. Ending it makes the supervisor start a new one.
                self._ready.clear()
                self._kill()
                return None
            if "error" in answer:
                log.warning("the speech server refused the sound: %s", answer["error"])
                self._refused += 1
                if self._refused >= self._MAX_REFUSED:
                    # It still runs but has stopped working, so only a new one can help.
                    self._refused = 0
                    self._ready.clear()
                    self._kill()
                return None
            self._refused = 0
            seconds = time.perf_counter() - begin
        self.took(seconds)
        return _read_answer(answer, language)

    # ---- requests

    def _post(self, audio: np.ndarray, language: str, detect: bool = True, timestamps: bool = True,
              seconds: float | None = None, english: bool = True) -> dict:
        fields = {
            "response_format": "verbose_json",
            "language": language,
            "translate": "true" if english else "false",
            "temperature": "0.0",
            # No second try at a higher temperature: on noise that only makes invented text look trustworthy.
            "temperature_inc": "0.0",
            "no_language_probabilities": "false" if detect else "true",
            "no_timestamps": "false" if timestamps else "true",
        }
        edge = uuid.uuid4().hex
        body = bytearray()
        for name, value in fields.items():
            body += f'--{edge}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        body += (f'--{edge}\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\n'
                 "Content-Type: audio/wav\r\n\r\n").encode()
        body += _wav(audio)
        body += f"\r\n--{edge}--\r\n".encode()
        connection = http.client.HTTPConnection("127.0.0.1", self._port, timeout=seconds or self._REQUEST_SECONDS)
        try:
            connection.request("POST", self._secret + "/inference", bytes(body),
                               {"Content-Type": f"multipart/form-data; boundary={edge}"})
            answer = json.loads(connection.getresponse().read().decode("utf-8", "replace"))
        finally:
            connection.close()
        if not isinstance(answer, dict) or not ("segments" in answer or "error" in answer):
            raise ValueError("unexpected answer")
        return answer

    # ---- the supervisor thread

    def _run(self) -> None:
        if self.experimental:
            import setup
            try:
                self._exe = setup.compatible_engine(self._engine_dir) / "whisper-server.exe"
            except (OSError, ValueError) as error:
                log.error("experimental speech files unavailable (%s)", type(error).__name__)
                self._tell("error", self._COMPAT_MISSING)
                return
        failures = 0
        while not self._stop.is_set():
            ran = 0.0
            try:
                ran = self._serve(failures)
            except _CannotRun as reason:
                log.error("the speech AI cannot run on this PC: %s", reason)
                self._ready.clear()
                self._kill()
                self._tell("error", str(reason))
                return
            except Exception:
                log.exception("the speech server could not run")
            self._ready.clear()
            self._kill()
            if self._stop.is_set():
                break
            if self._help_itself():
                failures = 0
                continue
            failures = 1 if ran >= self._STABLE_SECONDS else failures + 1
            if self._trouble == "memory":
                self._tell("error", self._NO_MEMORY)
            elif self._trouble == "no card":
                self._tell("error", self._NO_CARD)
            elif self._trouble == "hangs":
                self._tell("error", self._NO_ANSWER)
            elif failures >= 3:
                self._tell("error", "The speech AI cannot start. Trying again soon.")
            else:
                self._tell("waiting", "The speech AI stopped. Starting it again.")
            self._stop.wait(min(2.0 ** (failures - 1), self._MAX_WAIT))

    def _help_itself(self) -> bool:
        """After a bad end: change what probably caused it. False if there is nothing to change."""
        if self._trouble in ("memory", "slow", "hangs") and not self.fast:
            self._model = self._model.with_name(self.MODELS["fast"])
            reason = ("There is not enough graphics memory" if self._trouble == "memory"
                      else "The graphics card is too slow")
            self._note(f"{reason} for the Best AI. The Fast AI is used until you open the program again.")
        elif self._crashes >= self._MAX_CRASHES and not self._safe:
            self._safe, self._crashes = True, 0
            self._note("The graphics card had a problem. The speech AI uses the safe graphics mode until you close the "
                       "program. To keep this mode, turn it on in Settings.")
        elif self._crashes >= self._MAX_CRASHES and not self.fast:
            self._model, self._crashes = self._model.with_name(self.MODELS["fast"]), 0
            self._note("The graphics card had a problem again. The Fast AI is used until you open the program again.")
        else:
            return False
        return True

    def _note(self, message: str) -> None:
        log.warning("%s", message)
        if not self._stop.is_set():
            self._on_note(message)

    def _command(self, *options: str) -> list[str]:
        # Flash attention gave some NVIDIA cards repeated text.
        return [str(self._exe), *options, *(["-nfa"] if self._safe else [])]

    def _environment(self) -> dict[str, str]:
        # In laptops with two graphics chips, these parts of the drivers can hide the fast one.
        change = {"DISABLE_LAYER_AMD_SWITCHABLE_GRAPHICS_1": "1", "DISABLE_LAYER_NV_OPTIMUS_1": "1"}
        if self._safe:   # without the matrix units of the card: some drivers, mostly for RTX 50, crash there
            change |= {"GGML_VK_DISABLE_COOPMAT": "1", "GGML_VK_DISABLE_COOPMAT2": "1"}
        return {**os.environ, **change}

    def _find_card(self) -> int:
        """The number of the fastest graphics card.

        The engine itself takes the first one, and in a laptop that is often the slow one inside the
        processor. Asked for a model that does not exist, it lists the cards and ends at once.
        """
        if self._card is None:
            try:
                listing = subprocess.run(self._command("-m", "none"), cwd=self._model.parent, timeout=30,
                                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         creationflags=subprocess.CREATE_NO_WINDOW, env=self._environment())
            except (OSError, subprocess.TimeoutExpired):
                return 0
            self._check_exit_code(listing.returncode)
            memory = {card.name: card.memory for card in pc.cards()}
            found = [(shared == b"0", memory.get(name.decode("utf-8", "replace"), 0), -int(number),
                      name.decode("utf-8", "replace")) for number, name, shared in self._CARD.findall(listing.stdout)]
            if not found:
                return 0   # the real start tells more
            own_memory, _, number, name = max(found)
            self._card = (-number, name)
            log.info("graphics cards: %s; used: %s", ", ".join(card[3] for card in found), name)
            hidden = [card for card, size in memory.items() if size >= 2 * pc.GB and card != name]
            if hidden and not own_memory:
                self._hidden_card = hidden[0]
                self._note(f"The speech AI uses the slow graphics chip, not the {hidden[0]}. "
                           'To change this, look for "laptop" in README.md.')
        return self._card[0]

    def _check_exit_code(self, code: int | None) -> None:
        if code == self._OLD_PROCESSOR:
            raise _CannotRun(self._TOO_OLD)
        if code in (self._NO_FILE, self._BAD_FILE):
            if pc.has_vulkan():
                raise _CannotRun(self._DAMAGED)
            self._trouble = "no card"

    def _look_back(self, process: subprocess.Popen, last_words: deque[bytes], was_ready: bool) -> None:
        """Find out why the server ended or did not start."""
        code, words = process.poll(), b" | ".join(last_words).decode("utf-8", "replace")
        log.error("the speech server %s (exit code %s, graphics memory in use: %.1f GB): %s",
                  "ended" if was_ready else "did not start", code, pc.memory_in_use() / pc.GB, words)
        self._check_exit_code(code)
        if self._trouble == "no card":
            self._card = None
            if not self._worked:
                raise _CannotRun(self._NO_CARD)
            return   # the driver is updated now, or a laptop turned the card off: look again soon
        if "OutOfDeviceMemory" in words or "failed to allocate" in words:
            self._trouble = "memory"
        elif code == self._CARD_RESET or self._failed:
            # Windows restarted the graphics card, or it hangs. That can take the game or SteamVR down too, so there
            # is no second try with the same settings.
            self._crashes += self._MAX_CRASHES
        elif self._trouble == "hangs" or code not in (None, 1):   # 1: it was ended by this program
            self._crashes += 1

    def _serve(self, failures: int) -> float:
        """Run the server once, until it ends. Returns how many seconds it was ready."""
        if self._model.name == self.MODELS["best"] and not self._model.is_file():
            self._make_best()
            if self._stop.is_set():
                return 0.0
        missing = [p.name for p in (self._exe, self._model) if not p.is_file()]
        if missing:
            log.error("missing files: %s", ", ".join(missing))
            self._tell("error", 'Speech AI files are missing. Open "Download Files.bat" to get them again.')
            while not self._stop.wait(2):
                if self._exe.is_file() and self._model.is_file():
                    break
            else:
                return 0.0
        if failures < 3:
            self._tell("waiting", "Loading the speech AI")

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self._port = probe.getsockname()[1]
        card = self._find_card()
        self._trouble, self._loaded, self._failed = "", False, False
        job = _TiedProcesses()
        try:
            # The model is given by name from its own folder, because the server cannot open a path
            # with letters outside the Windows code page (for example Japanese on a German PC).
            process = subprocess.Popen(
                self._command("-m", self._model.name, "--host", "127.0.0.1", "--port", str(self._port),
                              "-l", "auto", "-tr", "-t", "4", "-mc", "0", "--request-path", self._secret,
                              "--device", str(card)),
                cwd=self._model.parent, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW, env=self._environment())
            with self._state:
                self._process = process
            job.add(process)
            if self._stop.is_set():
                return 0.0
            last_words: deque[bytes] = deque(maxlen=15)
            reader = threading.Thread(target=self._drain, args=(process, last_words),
                                      name="speech-engine-output", daemon=True)
            reader.start()
            if not self._wait_until_loaded(process):
                if not self._stop.is_set():
                    reader.join(1)
                    self._look_back(process, last_words, was_ready=False)
                return 0.0
            since = time.monotonic()
            self._worked = True
            self._ready.set()
            self._tell("ok", "Ready")
            process.wait()
            if time.monotonic() - since >= self._GOOD_RUN:
                self._crashes = 0
            if not self._stop.is_set():
                reader.join(1)
                self._look_back(process, last_words, was_ready=True)
            return time.monotonic() - since
        finally:
            self._ready.clear()
            job.close()   # this ends the server too, if it still runs

    def _make_best(self) -> None:
        """After an update from a version before 1.8.0: make the small file of the Best AI from the big one."""
        import setup  # beside this program's folder, and not needed on any other day
        if not setup.full_model_here(self._model.parent):
            return
        self._tell("waiting", "Making the speech AI smaller. This happens only once.")

        def started(process: subprocess.Popen) -> None:
            with self._state:
                self._process = process   # so that closing the program ends it
            if self._stop.is_set():
                process.kill()
        begin = time.monotonic()
        made = setup.make_small_model(self._model.parent, self._engine_dir, started)
        with self._state:
            self._process = None
        if made:
            log.info("made the smaller speech AI in %.0f s", time.monotonic() - begin)
        elif not self._stop.is_set():
            log.warning("could not make the smaller speech AI, so the big one is used")
            self._model = self._model.with_name(self._FULL)

    def _drain(self, process: subprocess.Popen, last_words: deque[bytes]) -> None:
        """Read the output, or the server would block when the pipe is full. It has no spoken text in it."""
        with process.stdout:
            for line in process.stdout:
                if b"no GPU found" in line:
                    self._trouble = "no card"   # it would go on with the processor, which is far too slow
                if line.strip() and not line.startswith((b"system_info", b"operator ()", b"whisper_full")):
                    last_words.append(line.strip())

    def _wait_until_loaded(self, process: subprocess.Popen) -> bool:
        limit = time.monotonic() + self._LOAD_SECONDS
        while time.monotonic() < limit and process.poll() is None and not self._stop.is_set() and not self._trouble:
            connection = http.client.HTTPConnection("127.0.0.1", self._port, timeout=1)
            try:
                connection.request("GET", self._secret + "/health")
                if connection.getresponse().status == 200:
                    return not self._trouble and self._warm_up()
            except TimeoutError:
                if self._loaded:
                    self._trouble = "hangs"
            except ValueError:
                return False   # another program answers on this port: start again with a new one
            except (OSError, http.client.HTTPException):
                pass
            finally:
                connection.close()
            self._stop.wait(0.1)
        return False

    def _warm_up(self) -> bool:
        """The first request makes the graphics programs. The second one shows how fast this card is."""
        self._loaded = True
        noise = np.random.default_rng(0).normal(0, 0.01, 2 * SAMPLE_RATE).astype(np.float32)
        self._post(noise, "auto", seconds=self._FIRST_SECONDS)
        needed = float("inf")
        for _ in range(3):   # a game that loads can make one request slow
            begin = time.monotonic()
            self._post(noise, "auto")
            needed = min(needed, time.monotonic() - begin)
            if needed <= self._SLOW_SECONDS:
                break
        else:
            log.warning("one request takes %.1f s", needed)
            if not self.fast:
                self._trouble = "slow"
                return False
            self._note("This graphics card is slow, so captions come late.")
        return True

    def _kill(self) -> None:
        with self._state:
            process, self._process = self._process, None
        if process and process.poll() is None:
            process.kill()
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                log.error("the speech server did not end")

    def _tell(self, state: str, message: str) -> None:
        if self._stop.is_set():
            return
        try:
            self._on_status(state, message)
        except Exception:
            log.exception("on_status failed")


def _wav(audio: np.ndarray) -> bytes:
    """16-bit WAV. Quiet speech is made louder first, so that 16 bits are enough for it."""
    audio = np.nan_to_num(np.asarray(audio, dtype=np.float32))
    peak = float(np.abs(audio).max(initial=0.0))
    if peak > 0:
        audio = audio * min(0.7 / peak, 100.0)
    file = io.BytesIO()
    with wave.open(file, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes((audio * 32767).astype("<i2").tobytes())
    return file.getvalue()


# ---------------------------------------------------------------- finding speech

class VoiceDetector:
    """Silero VAD: how likely is it that someone speaks in this block of 512 samples?"""

    _CONTEXT = 64  # the model wants the end of the previous block in front of each block
    # The model misses short words when the sound is very quiet (a program turned down to 1%), and the
    # person cannot hear that it is. So quiet sound is made louder, by its loudest place in the last seconds.
    _LOUD_ENOUGH, _MOST_GAIN, _FADE = 0.1, 100.0, 0.997

    def __init__(self, path: Path) -> None:
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        # The bytes are given, not the path, so that any letters in the path are fine.
        self._session = onnxruntime.InferenceSession(Path(path).read_bytes(), options,
                                                     providers=["CPUExecutionProvider"])
        self._rate = np.array(SAMPLE_RATE, dtype=np.int64)
        self.reset()

    def reset(self) -> None:
        self._memory = np.zeros((2, 1, 128), dtype=np.float32)
        self._input = np.zeros((1, self._CONTEXT + BLOCK), dtype=np.float32)
        self._silent = 0
        self._peak = 0.0

    def __call__(self, block: np.ndarray) -> float:
        if block.any():
            self._silent = 0
        else:
            self._silent += 1
            if self._silent > 30:   # nothing plays: save the work, and forget what was before
                if self._silent == 31:
                    self._memory[:] = 0
                    self._input[:] = 0
                    self._peak = 0.0
                return 0.0
        self._peak = max(float(np.abs(block).max()), self._peak * self._FADE)
        gain = min(max(self._LOUD_ENOUGH / self._peak, 1.0), self._MOST_GAIN) if self._peak > 0 else 1.0
        self._input[0, :self._CONTEXT] = self._input[0, -self._CONTEXT:]
        self._input[0, self._CONTEXT:] = block * gain
        probability, self._memory = self._session.run(
            None, {"input": self._input, "state": self._memory, "sr": self._rate})
        return float(probability[0, 0])


class Speech:
    """One sentence, while it is spoken and after it. Positions count blocks from its first block."""

    _ids = itertools.count(1)   # never the same id twice, also not after the pipeline was replaced

    def __init__(self, blocks: list[np.ndarray], probabilities: list[float], now: float) -> None:
        self.id = next(self._ids)
        self.blocks = blocks
        self.probabilities = probabilities
        self.first = 0            # where the voice starts; before that is a bit of quiet sound
        self.last = 0             # the last block with a voice
        self.voiced = 0           # number of blocks with a voice
        self.voice_sum = 0.0
        self.started = 0.0        # time.time() of the first voice block
        self.last_time = now      # time.monotonic() of the last voice block
        self.cut = False          # ended in the middle of the words, because it was too long
        # Used by the worker:
        self.shown = ""           # the live text that is on the screen now ...
        self.shown_language = ""  # ... and the English name of its language
        self.answer: Result | None = None   # an answer for the whole sentence ...
        self.answer_covers = -1             # ... if this is still the last voice block
        self.asked_at = 0         # number of blocks at the newest live request
        self.language = ""        # the language that was clearly heard in this sentence
        self.tries = 0
        self.recovered = False    # only a second reading made the words usable

    @property
    def length(self) -> int:
        """Blocks from the first to the last voice."""
        return self.last - self.first + 1

    @property
    def seconds(self) -> float:
        return self.length * BLOCK_SECONDS

    @property
    def quiet(self) -> int:
        """Blocks since the last voice."""
        return len(self.blocks) - 1 - self.last

    @property
    def confirmed(self) -> bool:
        return self.voiced >= Segmenter.MIN_VOICED

    @property
    def certainty(self) -> float:
        """How sure the voice detector was, 0..1. Real speech is above 0.8, a cough about 0.5."""
        return self.voice_sum / self.voiced if self.voiced else 0.0

    def audio(self) -> np.ndarray:
        end = min(len(self.blocks), self.last + 1 + Segmenter.TAIL)
        return np.concatenate(self.blocks[:end])


class Segmenter:
    """Cuts the stream of blocks into sentences. No threads and no clock in here."""

    START, STAY = 0.5, 0.35   # voice begins above START and goes on while above STAY
    LEAD = 10                 # blocks kept from before the voice: 320 ms
    TAIL = 8                  # blocks kept after the voice: 256 ms
    MIN_VOICED = 6            # 192 ms: "No" has 10 blocks, a click or a burp has 1 to 4
    PAUSE = 17                # 544 ms of silence end a sentence ...
    LONG, LONG_PAUSE = int(6 / BLOCK_SECONDS), 11            # ... 352 ms after 6 s of speech ...
    VERY_LONG, VERY_LONG_PAUSE = int(9.5 / BLOCK_SECONDS), 3  # ... and any small gap after 9.5 s
    LIMIT = int(12 / BLOCK_SECONDS)       # never longer than this
    CUT_RANGE = int(3 / BLOCK_SECONDS)  # look this far back for the quietest place

    def __init__(self) -> None:
        self.speech: Speech | None = None
        self._before: deque[np.ndarray] = deque(maxlen=self.LEAD)

    def push(self, block: np.ndarray, probability: float, wall: float, now: float) -> Speech | None:
        """Add one block. Returns a sentence when it has just ended."""
        speech = self.speech
        if speech is None:
            if probability < self.START:
                self._before.append(block)
                return None
            self.speech = speech = Speech(list(self._before), [0.0] * len(self._before), now)
            self._before.clear()
        speech.blocks.append(block)
        speech.probabilities.append(probability)
        if probability >= self.STAY:
            self._voice(speech, len(speech.blocks) - 1, probability, wall, now)
            return self._split(speech, wall, now) if speech.length >= self.LIMIT else None

        pause = (self.VERY_LONG_PAUSE if speech.length >= self.VERY_LONG else
                 self.LONG_PAUSE if speech.length >= self.LONG else self.PAUSE)
        if speech.quiet < pause:
            return None
        self.speech = None
        speech.cut = pause == self.VERY_LONG_PAUSE
        # What comes after the kept tail belongs to the next sentence, so no sound is sent twice.
        self._before.extend(speech.blocks[speech.last + 1 + self.TAIL:])
        return speech if speech.confirmed else None

    @staticmethod
    def _voice(speech: Speech, position: int, probability: float, wall: float, now: float) -> None:
        if not speech.voiced:
            speech.first = position
            speech.started = wall - BLOCK_SECONDS
        speech.last = position
        speech.last_time = now
        speech.voiced += 1
        speech.voice_sum += probability

    def _split(self, speech: Speech, wall: float, now: float) -> Speech:
        """Cut a speech without pauses at the quietest place near its end."""
        blocks, probabilities = speech.blocks, speech.probabilities
        total = len(blocks)
        low = max(speech.first + self.LONG, total - self.CUT_RANGE)
        high = total - 16   # leave at least half a second, so that the rest is not a scrap of a word
        loudness = np.array([10 * np.log10(float(np.mean(b * b)) + 1e-9) for b in blocks[low - 1:high + 2]])
        smooth = np.convolve(loudness, np.ones(3) / 3, mode="valid")
        # A block that does not sound like a voice is worth as much as 15 dB less sound.
        cost = smooth + 15 * np.array(probabilities[low:high + 1])
        cut = low + int(np.argmin(cost))

        rest = Speech(blocks[cut:], probabilities[cut:], now)
        self._count(rest, wall, now)
        # The worker may be busy with this sentence, so it stays the same object.
        speech.blocks, speech.probabilities = blocks[:cut], probabilities[:cut]
        started, behind = speech.started, (total - cut) * BLOCK_SECONDS
        self._count(speech, wall - behind, now - behind)
        speech.started = started
        speech.cut = True
        self.speech = rest
        return speech

    def _count(self, speech: Speech, wall: float, now: float) -> None:
        """Work out the numbers of a sentence again from its blocks. The last block came at wall and now."""
        speech.first = speech.last = speech.voiced = 0
        speech.voice_sum = 0.0
        for i, probability in enumerate(speech.probabilities):
            if probability >= self.STAY:
                ago = (len(speech.probabilities) - 1 - i) * BLOCK_SECONDS
                self._voice(speech, i, probability, wall - ago, now - ago)

    def flush(self) -> Speech | None:
        """End the open sentence now, because no more sound comes."""
        speech, self.speech = self.speech, None
        self._before.clear()
        return speech if speech and speech.confirmed else None


# ---------------------------------------------------------------- is it real text?

# Whisper was trained on video subtitles. On noise it likes to "hear" lines from there. Somebody may really
# say these words, so they are only removed when there are signs that nothing clear was said.
_NAME = (r"(?!(?:is|are|was|were|am|be|can|could|will|would|do|does|did|has|have|had|isn'?t|aren'?t|wasn'?t|can'?t|won'?t|don'?t|"
         r"he|she|it|they|you|we|i|me|him|her|them|my|your|his|our|their|an?|this|that|so|not|but|because|for|with|in|on|at|from|to)\b)[\w'.-]+")
_CREDITS = re.compile(
    r"(sub-?titles?|subtitled|captions?|captioned|transcri(pts?|ption|bed)|translat(ed|ion))"
    rf"( (provided|created|made|edited|done))? by( {_NAME}){{1,5}}", re.IGNORECASE)
_WEB = re.compile(r".*\bamara\s?\.\s?org|(https?:|www\.)\S+$", re.IGNORECASE)
_OUTRO = re.compile(
    r"(and |so )?(thanks?( you)?( all| guys| everyone)?( so much| very much| a lot)? for (your )?"
    r"(watching|viewing)( (this|the|my|our|today'?s) (video|episode|channel|stream|show))?"
    r"( (everyone|everybody|guys|all|until the end|till the end|(and |please |i'?ll |we'?ll )*(see you|subscribe|like|bye|always be happy|don'?t forget)\b.{0,40}))?"
    r"|(please |and |don'?t forget to |make sure to )*"
    r"(like (this|the|my|our) (video|channel)|(like|share|comment)( and| or)? (share|comment|subscribe|hit the)\b.{0,60}"
    r"|(hit|click|press) the (like|subscribe|bell|notification)s? (button|icon|bell)( .{0,40})?"
    r"|subscribe( (to (my|our|the|this) .{0,30}|now|today|for more( .{0,20})?|and .{0,30}))?)"
    r"|(and |so )*that'?s (it|all) for (this|today'?s) (video|episode)( .{0,30})?"
    r"|always be happy)", re.IGNORECASE)
_GOODBYE = re.compile(
    r"(and |so )?(thanks?( you)?( all| guys| everyone)?( so much| very much| a lot)? for (your )?"
    r"(listening|attention|support|joining)( .{0,30})?"
    r"|(and |so )*that'?s (it|all) for today"
    r"|(i'?ll |i will |we'?ll )?see you (again )?(in the |in my |in our )?next (time|video|one|episode)( .{0,20})?)",
    re.IGNORECASE)
_FILLER = re.compile(
    r"(thank you|thank you (so|very) much|thanks|thanks a lot|you|okay|ok|oh|so|the|and|uh|um|hmm+|mm+|"
    r"bye|bye bye|goodbye|good night|the end|amen|((ha|hah|he|heh|hee|ho) ?)+|(i'?m sorry ?)+)", re.IGNORECASE)

_TAG = re.compile(r"\[[^\]]*(\]|$)|(?<![\w*])\*[^*]+\*(?![\w*])|<\|[^|]*\|>|[♪♫♬]+")
_ASIDE = re.compile(r"\(\s*[^\s()]+(\s+[^\s()]+){0,2}\s*\)")   # "(high pitched tone)", but no longer remark
_SPEECH_TAG = re.compile(r"inaudible|indistinct|unintelligible|unclear|speak|foreign|language|"
                         r"convers|voices|talking|chatter|cross-?talk|overlapping|mumbl|murmur|mimic", re.IGNORECASE)

# Measured with 15 clips in 12 kinds of noise: from this much doubt on, hardly any translation was right.
_MARK = 1.0


def _doubt(answer: Result, certainty: float, seconds: float) -> float:
    """Signs that the text is invented: 0 is none, 1.5 is unclear speech, 3 is almost surely invented."""
    def points(value: float, worst: float) -> float:
        return min(max(value, 0.0), worst)
    doubt = points((-0.35 - answer.avg_logprob) / 0.35, 2.0)
    # The small model often calls real speech "no speech". A certain voice detector knows better.
    doubt += points((answer.no_speech_prob - 0.3) / 0.3, 1.5) * (0.5 if certainty >= 0.9 else 1.0)
    doubt += points((0.8 - certainty) / 0.15, 2.0)
    if answer.probabilities and seconds >= 1:   # the language of one short word is never sure
        doubt += points((0.6 - max(answer.probabilities.values())) / 0.3, 1.0)
    return doubt


def _shorten_repeats(text: str) -> tuple[str, bool]:
    """Keep only four of a word or phrase that is repeated over and over. True if something was cut."""
    text, cut = re.subn(r"(\S{1,4}?)\1{8,}", lambda m: m.group(1) * 4 + "…", text)
    words = text.split()
    plain = [w.strip(".,!?…-\"'").lower() for w in words]
    kept: list[str] = []
    i = 0
    while i < len(words):
        for size in range(1, 13):
            phrase, end = plain[i:i + size], i + size
            while len(phrase) == size and plain[end:end + size] == phrase:
                end += size
            if end - i > 4 * size:
                kept += words[i:i + 4 * size]
                kept[-1] = kept[-1].rstrip(".,!?…") + "…"
                i, cut = end, cut + 1
                break
        else:
            kept.append(words[i])
            i += 1
    return " ".join(kept), bool(cut)


def _repeats_itself(text: str) -> bool:
    """Whisper's own test for an endless loop: such text can be packed very small."""
    data, enough = text.encode("utf-8"), 80
    if len(data) > 1.5 * len(text) and len(letters := sorted(set(text))) <= 256:
        # In Hindi, Thai or Russian each letter has two or three bytes that look alike, so normal text packs small too.
        data, enough = bytes(map(letters.index, text)), 40
    return len(data) > enough and len(data) / len(zlib.compress(data)) > 2.4


def readable(answer: Result, seconds: float, certainty: float) -> tuple[str, float]:
    """The text that is worth showing, "" if there is none, and how much doubt there is about it.

    The person cannot hear what was really said, so invented text has to go. But real words
    must stay, so when it is not clear the text stays, with a question mark behind it.
    """
    raw = answer.text
    text = _TAG.sub(" ", raw)
    if re.fullmatch(r"\s*\([^()]*\)?[\s.]*", text):
        text = ""
    text = _ASIDE.sub(" ", text)
    text = re.sub(r"\s+([.,!?;:…])", r"\1", " ".join(text.split()))
    text = re.sub(r"^(>>|[-–—.,;:]+)\s*", "", text)
    spoken = seconds >= 1.5 and certainty >= 0.85
    if not re.search(r"\w", text):
        # "[inaudible]" or nothing at all: someone spoke. "[Music]" or "*laughs*": nobody did.
        unclear = spoken and (not re.search(r"\w", raw) or bool(_SPEECH_TAG.search(raw)))
        return (UNCLEAR if unclear else ""), 3.0

    doubt = _doubt(answer, certainty, seconds)
    looped = _repeats_itself(text)
    text, cut = _shorten_repeats(text)
    if looped or (cut and len(raw.split()) > 4 + 7 * seconds):
        doubt += 1.5
    elif len(text.split()) > 4 + 7 * seconds:   # nobody speaks that fast
        doubt += 1.5

    sentences = re.split(r"(?<=[.!?…])\s+", text)
    kept = []
    for sentence in sentences:
        line = " ".join(re.sub(r"[^\w\s'.-]", "", sentence).split()).strip(" .-")
        if _WEB.match(line) and (doubt > 0 or answer.avg_logprob < -0.15):
            continue
        if ((_OUTRO.fullmatch(line) or _CREDITS.fullmatch(line)) and doubt >= 0.2) or (_GOODBYE.fullmatch(line) and doubt >= 0.8):
            continue
        kept.append(sentence)
    fillers = [_FILLER.fullmatch(" ".join(re.sub(r"[^\w\s']", " ", s).split())) for s in kept]
    if doubt >= 1.2 and all(fillers):
        kept = []
    if doubt >= 3.0 or not kept:
        return (UNCLEAR if spoken else ""), max(doubt, 1.5)
    return " ".join(kept) + (UNSURE if doubt >= _MARK else ""), doubt


# ---------------------------------------------------------------- the pipeline

@dataclass(frozen=True)
class _Job:
    """One request for the worker, with the state of the sentence at that moment."""

    speech: Speech
    kind: str          # "live": words so far; "whole": the sentence up to a pause; "final": the ended sentence
    audio: np.ndarray
    last: int          # the last voice block in the audio
    seconds: float
    certainty: float
    heard: float       # time.monotonic() of the last voice block
    gap: int = 0       # samples before the middle of the longest pause inside, 0 if there is none


def _background(job: _Job) -> np.ndarray | None:
    """Only estimate steady noise when there is a similar sound on BOTH sides of a voice."""
    first, end = job.speech.first * BLOCK, (job.last + 1) * BLOCK
    before = job.audio[:max(0, first - 3 * BLOCK)]
    after = job.audio[end + 2 * BLOCK:]
    if min(len(before), len(after)) < 3 * BLOCK:
        return None
    low, high = sorted(float(np.mean(x * x)) for x in (before, after))
    if low < 1e-10 or high > 4 * low:
        return None
    voice = job.audio[first:end]
    if low < 0.30 * float(np.mean(voice * voice)):
        return None
    return np.concatenate((before, after))


def _reduce_noise(audio: np.ndarray, background: np.ndarray) -> np.ndarray:
    """Attenuate frequencies that are strong even between words. Only for a second reading.

    32 ms windows, 75% overlap. Keep a little of every frequency so soft consonants can survive.
    """
    window = np.hanning(BLOCK).astype(np.float32)
    hop = BLOCK // 4

    def spectrum(sound: np.ndarray) -> np.ndarray:
        frames = np.lib.stride_tricks.sliding_window_view(sound, BLOCK)[::hop]
        return np.fft.rfft(frames * window)

    # A median resists a click in one of the quiet parts. For stationary Gaussian noise the
    # median power in a frequency bin is about log(2) times its mean power.
    noise = np.median(np.abs(spectrum(background)) ** 2, axis=0) / np.log(2.0)
    frames = spectrum(np.pad(audio, BLOCK))
    power = np.abs(frames) ** 2
    smooth = (power + np.roll(power, 1, axis=0) + np.roll(power, -1, axis=0)) / 3
    gain = np.clip(1 - 1.5 * noise / (smooth + 1e-10), 0.1, 1)
    result = np.zeros(len(audio) + 2 * BLOCK, dtype=np.float32)
    for i, frame in enumerate(np.fft.irfft(frames * gain)):
        result[i * hop:i * hop + BLOCK] += frame * window
    return result[BLOCK:-BLOCK] / 1.5  # sum of the four overlapping squared windows


def count_words(text: str) -> int:
    """Also for languages that are written without spaces, where about two letters are a word."""
    return max(len(text.split()), len(re.findall(r"[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff]", text)) // 2)


def _longest_gap(speech: Speech) -> int:
    """Where one person may have stopped and another one answered: at least 96 ms, with 0.4 s of sound on each side."""
    begin, longest, middle = None, 2, 0
    for i in range(speech.first, speech.last + 1):
        if speech.probabilities[i] < Segmenter.STAY:
            begin = i if begin is None else begin
        elif begin is not None:
            if i - begin > longest and begin - speech.first >= 12 and speech.last - i >= 12:
                longest, middle = i - begin, (begin + i) // 2
            begin = None
    return middle * BLOCK


class SpeechPipeline:
    """Sound in, English captions out.

    feed() runs the voice detector and never waits. One worker thread asks the engine, one request at a time.
    Each time it is free it takes the most useful work that exists at that moment, so nothing old piles up:
    ended sentences first, in order, and otherwise the sentence that is spoken right now.
    """

    _EARLY = 6                                 # after 192 ms of silence, already translate the whole sentence
    _FIRST_LIVE = int(0.9 / BLOCK_SECONDS)     # less speech than this gives only guesses
    _LIVE_EVERY = 0.9                          # seconds between live texts
    _LIVE_LOAD = 3.0                           # and at least this many times the length of one request
    _BACKLOG = int(300 / BLOCK_SECONDS)        # keep up to 5 minutes of speech while the engine is away
    _NO_SOUND = 1.5                            # seconds without feed() that end the open sentence
    _REMEMBER = 120.0                          # seconds that a language counts as spoken recently
    _TRIES = 3

    def __init__(self, engine: SpeechEngine, vad_path: Path, on_caption: Callable[[Caption], None],
                 on_talking: Callable[[bool], None], language: str = "auto", live: bool = True,
                 count_words: Callable[[str], int] = lambda text: len(text.split())) -> None:
        self._count_words = count_words   # of an answer. English ones have spaces, and Japanese left over is no answer
        self.language = language
        self.live = live
        self.retry_unclear = False  # enabled by the controller only for captions, never for the microphone
        self._engine = engine
        self._on_caption = on_caption
        self._on_talking = on_talking
        self._detector = VoiceDetector(vad_path)
        self._segmenter = Segmenter()
        self._changed = threading.Condition()   # guards everything below, and the Segmenter
        self._stopped = False
        self._finished: deque[Speech] = deque()
        self._lost: list[Speech] = []
        self._working: Speech | None = None
        self._last_feed = time.monotonic()
        self._hold = 0                          # blocks that "someone is talking" stays on
        self._talking = False
        self._detector_failed = False
        # Only used by the worker:
        self._recent: deque[tuple[float, str]] = deque(maxlen=6)
        self._cost = 0.3                        # seconds that one request takes
        self._told_missed = False               # "words were missed" is the newest line
        self._worker = threading.Thread(target=self._run, name="speech-pipeline", daemon=True)
        self._worker.start()

    # ---- the audio thread

    def feed(self, block: np.ndarray) -> None:
        if self._stopped:
            return
        try:
            probability = self._detector(block)
            self._detector_failed = False
        except Exception:
            if not self._detector_failed:   # once, not 31 times per second
                log.exception("the voice detector failed")
            self._detector_failed = True
            self._detector.reset()
            return
        with self._changed:
            now = self._last_feed = time.monotonic()
            ended = self._segmenter.push(np.array(block, dtype=np.float32), probability, time.time(), now)
            if ended:
                self._add_finished(ended)
            speech = self._segmenter.speech
            if speech and speech.confirmed and speech.quiet == 0:
                self._hold = Segmenter.PAUSE
            elif self._hold:
                self._hold -= 1
            self._changed.notify_all()
        self._tell_talking()

    def finish(self) -> bool:
        """No more sound comes: end the open sentence. True while there is still something to do."""
        with self._changed:
            ended = self._segmenter.flush()
            if ended:
                ended.cut = ended.quiet < Segmenter.PAUSE   # perhaps in the middle of the words
                self._add_finished(ended)
            self._hold = 0
            self._changed.notify_all()
            return not self._stopped and bool(self._finished or self._working)

    def drop(self) -> None:
        """The sound broke off: throw the open sentence away. The finished ones stay."""
        with self._changed:
            self._segmenter.flush()
            self._hold = 0
            self._changed.notify_all()

    def stop(self) -> None:
        with self._changed:
            if self._stopped:
                return
            self._stopped = True
            self._changed.notify_all()
        if self._worker is not threading.current_thread():
            self._worker.join(2)
        with self._changed:
            unfinished = [s for s in (*self._lost, *self._finished, self._segmenter.speech) if s and s.shown]
        # Live text that is still on the screen would look unfinished for ever.
        for speech in unfinished:
            self._call(self._on_caption, self._caption(speech, speech.shown, speech.shown_language, True,
                                                       speech.seconds, speech.last_time))
        if self._talking:
            self._talking = False
            self._call(self._on_talking, False)

    def _add_finished(self, speech: Speech) -> None:
        self._finished.append(speech)
        while len(self._finished) > 1 and sum(len(s.blocks) for s in self._finished) > self._BACKLOG:
            index = 1 if self._finished[0] is self._working else 0
            self._lost.append(self._finished[index])
            del self._finished[index]

    def _tell_talking(self) -> None:
        with self._changed:
            talking = self._hold > 0
            if talking == self._talking or self._stopped:
                return
            self._talking = talking
        self._call(self._on_talking, talking)

    @staticmethod
    def _call(callback: Callable, value: object) -> None:
        try:
            callback(value)
        except Exception:
            log.exception("a callback failed")

    # ---- the worker thread

    def _run(self) -> None:
        while True:
            with self._changed:
                job = self._next_job()
                if job is None and not self._lost and not self._stopped:
                    self._changed.wait(0.25)
                    job = self._next_job()
                if self._stopped:
                    return
                lost, self._lost = self._lost, []
                self._working = job.speech if job else None
            self._tell_talking()
            try:
                self._report_lost(lost)
                if job:
                    self._work(job)
            except Exception:
                log.exception("a sentence could not be translated")
                if job and job.kind == "final":
                    self._finish(job, MISSED, "")
            with self._changed:
                self._working = None

    def _next_job(self) -> _Job | None:
        """The most useful thing to do now. The lock is held."""
        speech = self._segmenter.speech
        if speech and time.monotonic() - self._last_feed > self._NO_SOUND:
            ended = self._segmenter.flush()
            if ended:
                self._add_finished(ended)
            speech = None
        if self._segmenter.speech is None and time.monotonic() - self._last_feed > self._NO_SOUND:
            self._hold = 0

        ready = self._engine.ready
        if self._finished:
            first = self._finished[0]
            return self._job(first, "final") if ready or first.answer_covers == first.last else None
        if not speech or not speech.confirmed or not ready:
            return None
        if speech.quiet >= self._EARLY:
            return self._job(speech, "whole") if speech.answer_covers != speech.last else None
        wait = max(self._LIVE_EVERY, self._LIVE_LOAD * self._cost) / BLOCK_SECONDS
        if (self.live and speech.quiet < 2 and speech.length >= self._FIRST_LIVE
                and len(speech.blocks) - speech.asked_at >= wait):
            return self._job(speech, "live")
        return None

    @staticmethod
    def _job(speech: Speech, kind: str) -> _Job:
        speech.asked_at = len(speech.blocks)
        return _Job(speech, kind, speech.audio(), speech.last, speech.seconds, speech.certainty, speech.last_time,
                    _longest_gap(speech) if kind != "live" else 0)

    def _work(self, job: _Job) -> None:
        speech = job.speech
        if job.kind == "final" and speech.answer_covers == job.last:
            answer = speech.answer
        else:
            answer = self._ask(job)
        if self._stopped:
            return
        if job.kind != "final":
            if job.kind == "whole":
                # Also when there is no answer: then the final request tries again.
                speech.answer, speech.answer_covers = answer, job.last if answer else speech.answer_covers
                if not answer:
                    time.sleep(0.05)
            if answer and self.live:
                text, doubt = readable(answer, job.seconds, job.certainty)
                if text and text != speech.shown and doubt < 1.5:
                    speech.shown, speech.shown_language = text, self._language_name(answer)
                    self._call(self._on_caption, self._caption(speech, text, speech.shown_language, False,
                                                               job.seconds, job.heard))
            return

        if answer is None:
            speech.tries += 1
            if speech.tries >= self._TRIES:
                log.warning("gave up on a sentence of %.1f s", job.seconds)
                self._finish(job, MISSED, "")
            return   # it stays the first one, and is tried again when the engine is ready
        text, doubt = readable(answer, job.seconds, job.certainty)
        if self.retry_unclear and text and job.seconds >= 1.5 and job.certainty >= 0.85:
            background = _background(job)
            if text == UNCLEAR or background is not None and (doubt > 0 or answer.avg_logprob < -0.1):
                if better := self._retry_unclear(job, answer, background):
                    if better[0].removesuffix(UNSURE) != text.removesuffix(UNSURE):
                        text, answer = better
                        speech.recovered = True
                elif text != UNCLEAR and doubt >= 0.5 and not text.endswith(UNSURE):
                    # An ordinary-looking answer can be badly wrong when noise nearly covers the voice.
                    text += UNSURE
        self._finish(job, text, self._language_name(answer) if text not in ("", UNCLEAR) else "")
        if text and not text.endswith(UNSURE) and doubt < 1.0 and job.seconds >= 1 and answer.language_probability >= 0.8:
            self._recent.append((time.monotonic(), answer.language_code))

    def _finish(self, job: _Job, text: str, language: str) -> None:
        speech = job.speech
        with self._changed:
            if self._stopped:
                return
            if self._finished and self._finished[0] is speech:
                self._finished.popleft()
        self._end_line(speech, text, language, job.seconds, job.heard)

    def _report_lost(self, lost: list[Speech]) -> None:
        for speech in lost:
            self._end_line(speech, MISSED, "", speech.seconds, speech.last_time)

    def _end_line(self, speech: Speech, text: str, language: str, seconds: float, heard: float) -> None:
        """Send the last text of a sentence. An empty text removes a live line; without one nothing is sent."""
        if text == MISSED:
            if speech.shown:        # the words that are already on the screen are better than none
                text, language = f"{speech.shown} {MISSED}", speech.shown_language
            elif self._told_missed:   # once is enough when many sentences in a row are missed
                text = ""
            self._told_missed = True
        elif text:
            self._told_missed = False
        if text or speech.shown:
            self._call(self._on_caption, self._caption(speech, text, language, True, seconds, heard))
        speech.shown = ""

    @staticmethod
    def _caption(speech: Speech, text: str, language: str, final: bool, seconds: float, heard: float) -> Caption:
        return Caption(id=speech.id, text=text, language=language, final=final, started=speech.started,
                       seconds=seconds, delay=max(time.monotonic() - heard, 0.0), recovered=speech.recovered)

    # ---- asking the engine, and the language

    def _retry_unclear(self, job: _Job, first: Result, background: np.ndarray | None) -> tuple[str, Result] | None:
        """One private second reading of confirmed speech. Never hold up a queue to rescue an old line."""
        with self._changed:
            if (self._stopped or not self._engine.ready or len(self._finished) > 1 or self._cost > 1.0
                    or time.monotonic() - job.heard > 2.0):
                return None
        # Reduce steady noise if we can measure it, otherwise give the voice quiet edges.
        # Read straight through without timestamps. No invented context, no list of likely names.
        if background is not None:
            audio = _reduce_noise(job.audio, background)
        else:
            start = max(0, job.speech.first - 3) * BLOCK
            audio = np.pad(job.audio[start:(job.last + 4) * BLOCK], SAMPLE_RATE // 4)
        language = self.language
        if language not in LANGUAGES:
            language = first.language_code if background is None and first.language_probability >= 0.8 else "auto"
        again = self._engine.translate(audio, language, detect=language == "auto", timestamps=False)
        if (not again or not self.retry_unclear or again.no_speech_prob > 0.35 or again.avg_logprob < -0.55
                or language == "auto" and again.language_probability < 0.6):
            return None
        text, doubt = readable(again, job.seconds, job.certainty)
        if readable(first, job.seconds, job.certainty)[0] != UNCLEAR:
            # Never replace readable words with a weaker answer or an unrelated guess in another language.
            if again.avg_logprob < first.avg_logprob + 0.04 or again.language_code != first.language_code:
                return None
        # Even a confident answer can be a common subtitle from training or a repeated filler.
        if not text or doubt >= _MARK or len(text.split()) < 2 or _repeats_itself(text):
            return None
        lines = [line.strip(" .?!…-") for line in re.split(r"(?<=[.!?…])\s+", text)]
        if (all(_FILLER.fullmatch(line) for line in lines)
                or any(pattern.fullmatch(line) for line in lines for pattern in (_CREDITS, _OUTRO, _GOODBYE, _WEB))):
            return None
        return text + UNSURE, again

    def _ask(self, job: _Job) -> Result | None:
        begin = time.monotonic()
        thorough = job.kind != "live"
        answer = self._ask_language(job, thorough)
        if (answer and thorough and job.seconds >= 3.5 and self._count_words(answer.text) < job.seconds
                and not (self.retry_unclear and readable(answer, job.seconds, job.certainty)[0] == UNCLEAR)):
            # Under one word per second: Whisper sometimes stops after the first words of a noisy sentence.
            more = self._engine.translate(job.audio, answer.language_code or "auto", detect=False, timestamps=False)
            if more and self._count_words(more.text) > self._count_words(answer.text) and not _repeats_itself(more.text):
                more = replace(more, language_probability=answer.language_probability, probabilities=answer.probabilities)
                if readable(more, job.seconds, job.certainty)[0] not in ("", UNCLEAR):
                    answer = more
        if answer and job.gap and self.language not in LANGUAGES and self._count_words(answer.text) < 2.5 * job.seconds:
            answer = self._two_people(job) or answer
        if answer:
            self._cost += 0.3 * (min(time.monotonic() - begin, 3.0) - self._cost)
        return answer

    def _two_people(self, job: _Job) -> Result | None:
        """Whisper gives the whole sound one language, so it leaves out a second person who answers in another."""
        with self._changed:
            if len(self._finished) > 1:   # already behind: more requests would make it worse
                return None
        parts = []
        for audio in (job.audio[:job.gap], job.audio[job.gap:]):
            part = self._engine.translate(audio)
            if not part or not part.text or part.language_probability < 0.8:
                return None
            parts.append(part)
        first, second = parts
        if first.language_code == second.language_code:
            return None
        return replace(second, text=f"{first.text} {second.text}", language="", pieces=first.pieces + second.pieces,
                       avg_logprob=min(first.avg_logprob, second.avg_logprob),
                       no_speech_prob=max(first.no_speech_prob, second.no_speech_prob))

    def _ask_language(self, job: _Job, thorough: bool) -> Result | None:
        speech, chosen = job.speech, self.language
        timestamps = not (job.kind == "final" and speech.cut)
        if chosen in LANGUAGES:
            return self._engine.translate(job.audio, chosen, detect=False, timestamps=timestamps)
        if speech.language and not thorough:
            return self._engine.translate(job.audio, speech.language, detect=False)
        # Asking with a likely language and measuring it at the same time is quicker than "auto".
        recent = self._recent_languages(speech)
        guess = max(recent, key=recent.__getitem__) if recent else "auto"
        answer = self._engine.translate(job.audio, guess, timestamps=timestamps)
        if answer is None:
            return None
        best = self._likely_language(answer, job.seconds, recent)
        probability = answer.probabilities.get(best, 0.0)
        if probability >= 0.9 and job.seconds >= 1.5:
            speech.language = best
        if best and best != answer.language_code:
            again = self._engine.translate(job.audio, best, detect=False, timestamps=timestamps)
            if again:
                answer = replace(again, language_probability=probability, probabilities=answer.probabilities)
        return answer

    def _recent_languages(self, speech: Speech) -> dict[str, float]:
        """Languages of the last sentences, the newest counts most. This sentence itself counts more."""
        now = time.monotonic()
        weights: dict[str, float] = {}
        for age, (when, code) in enumerate(reversed(self._recent)):
            if now - when < self._REMEMBER:
                weights[code] = weights.get(code, 0.0) + 0.8 ** age
        if speech.language:
            weights[speech.language] = weights.get(speech.language, 0.0) + 5.0
        return weights

    @staticmethod
    def _likely_language(answer: Result, seconds: float, recent: dict[str, float]) -> str:
        """The language that was heard, or a recent one when that is not clear."""
        heard = answer.probabilities
        if not heard:
            return answer.language_code
        top = max(heard, key=heard.__getitem__)
        if heard[top] >= (0.75 if seconds >= 1 else 0.85) or not recent:
            return top
        likely = {code: heard[code] * weight for code, weight in recent.items() if heard.get(code, 0.0) >= 0.03}
        if likely:
            return max(likely, key=likely.__getitem__)
        if heard[top] < 0.5 and seconds < 3:
            return max(recent, key=recent.__getitem__)
        return top

    def _language_name(self, answer: Result) -> str:
        """No name is better than a wrong one."""
        measured = answer.probabilities
        if measured and answer.language_probability < 0.4 and \
                answer.language_code not in (code for _, code in self._recent):
            return ""
        return answer.language
