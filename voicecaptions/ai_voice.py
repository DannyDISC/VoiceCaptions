"""Natural AI voices for the typed words. Optional: nothing is downloaded before the person presses the button.

Each voice AI runs in llama-server, the same program as the translator, on this PC. It copies the sound of a short
sample. Our samples were made by a voice AI from a description in words, so they are not the voice of a real person.
"""

from __future__ import annotations

import base64
import difflib
import http.client
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import threading
import time
import unicodedata
import urllib.error
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import engines, pc
from . import translation_files as files
from .events import Voice
from .languages import AI_VOICES
from .speech import _TiedProcesses
from .translation import Translator

log = logging.getLogger("voicecaptions.ai_voice")

Check = Callable[[np.ndarray, int, str], "str | None"]   # hears a sound in a language and writes the words down

SAMPLES = Path(__file__).with_name("voices")
PEOPLE = (("man", "Milo"), ("woman", "Mia"))    # the first one is used until the person chooses
GOOD, POOR = 0.8, 0.5       # how alike the typed and the heard words must be
_TAG = {"zh": "zh-CN"}      # one voice for both ways to write Chinese, see languages.voices_for
_HEARD_AS = {"nb": "no", "kk-Cyrl": "kk", "mn-Cyrl": "mn"}     # the code of the speech AI
_ROOM = 1.5 * pc.GB         # graphics memory that must stay free for the game
_FULL = 0.5 * pc.GB         # with less than this, the voice moves to the processor
_LONGEST = 25.0             # seconds of speech
_MEMORY = {("rocm", "zonos"): 4.0 * pc.GB, ("rocm", "vox"): 7.0 * pc.GB}    # measured. Else a little more than with Vulkan
_SLOWER = 0.8


@dataclass(frozen=True)
class _Model:
    model: str
    decoder: str
    folder: str             # on Hugging Face
    parts: tuple[files._File, ...]
    memory: float           # bytes on the graphics card
    rate: int
    steps: float            # for one second of speech
    processor: bool         # fast enough without a graphics card
    own_samples: bool       # needs a sample in the language of the words, or it speaks with nonsense


def _file(folder: str, name: str, size: int, digest: str) -> files._File:
    return files._File(f"https://huggingface.co/ggml-org/{folder}/{name}", size, digest, "Hugging Face · Apache 2.0")


_Z = "ZONOS3-Mini-GGUF/resolve/932e429e3c75b5eda8325bf9c21f6c3d2b3059e2"
_V = "VoxCPM2-GGUF/resolve/7ea3060b0878d56dc14325b24daadd18de7a943c"
MODELS = {
    "zonos": _Model("ZONOS3-Mini-Q8_0.gguf", "mmproj-ZONOS3-Mini-F32.gguf", _Z, (
        _file(_Z, "ZONOS3-Mini-Q8_0.gguf", 854726208, "60568efc88e2f9231f4f5c061e246421f575986642d72ab9ae68f77d6cf76be4"),
        _file(_Z, "mmproj-ZONOS3-Mini-F32.gguf", 1142502880, "aeeb92325b4b6927bef656390b78e1246148065f947d8b59c2663557a809414d")), 3.6 * pc.GB, 44100, 15, True, True),
    "vox": _Model("VoxCPM2-Q8_0.gguf", "mmproj-VoxCPM2-BF16.gguf", _V, (
        _file(_V, "VoxCPM2-Q8_0.gguf", 1565764064, "b09cd3afab454f23922632fd474aa0d5d667e128e8bf36e81e77ec7e71fac64b"),
        _file(_V, "mmproj-VoxCPM2-BF16.gguf", 2007741504, "2d0be367461d11e12a8544487491936a8f1d61d70d5313bb25dd50a4693be2ee")),
        7.8 * pc.GB, 48000, 6.25, False, False),
}


# ---- Files ---------------------------------------------------------------------------------------

def _paths(root: Path, key: str) -> dict[Path, files._File]:
    model = MODELS[key]
    return dict(zip((root / "models" / model.model, root / "models" / model.decoder), model.parts))


def installed(root: Path, key: str) -> bool:
    """Only the sizes: the content was checked after the download."""
    try:
        return ((files.runtime_dir(root) / "llama-server.exe").is_file()
                and all(path.stat().st_size == part.size for path, part in _paths(root, key).items()))
    except OSError:
        return False


def voices(root: Path) -> list[Voice]:
    """The voices of every AI that is on this PC, the fast ones first."""
    return [Voice(f"{key}:{who}:{code}", name, _TAG.get(code, code), who == "woman", AI_VOICES[key].name)
            for key in MODELS if installed(root, key) for who, name in PEOPLE for code in AI_VOICES[key].languages]


_downloads = threading.Lock()


def download(root: Path, key: str, status: Callable[[str, str], None], stop: threading.Event) -> bool:
    """Get the files of one voice AI. The window named them, their size and their source before the click."""
    def work() -> None:
        status("downloading", "Checking the files.")
        files.get_runtime(root, status, stop)
        for path, item in _paths(root, key).items():
            if not files._available(path, item, stop):
                files._download(path, item, status, stop)
    return guarded(work, status, stop)


def guarded(work: Callable[[], None], status: Callable[[str, str], None], stop: threading.Event) -> bool:
    """One download after the other. Its problems become words for the person, without private paths."""
    try:
        while not _downloads.acquire(timeout=0.3):
            files._check(stop)
        try:
            files._check(stop)
            work()
        finally:
            _downloads.release()
        status("ready", "")
        return True
    except files._Cancelled:
        status("missing", "Stopped. You can go on later: the finished part stays.")
        return False
    except files._Problem as error:
        message = str(error)
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, ConnectionError):
        message = "Download interrupted. Check your internet connection."
    except (OSError, KeyError, zipfile.BadZipFile):
        message = "Cannot save the files. Check free space, and close other copies of Voice Captions."
    except Exception as error:      # files of strangers can be broken in any way, and the button must not stay at "Stop"
        log.warning("a download ended with %s", type(error).__name__)
        message = "The download did not work."
    log.warning("the download of a voice did not work: %s", message)
    status("error", f"{message} Try again.")
    return False


def remove(root: Path, key: str) -> None:
    for path in _paths(root, key):
        for file in (path, files._part(path)):
            file.unlink(missing_ok=True)


# ---- Words ---------------------------------------------------------------------------------------

def _plain(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold()
                   if c.isalnum() or unicodedata.category(c).startswith("M"))


def alike(typed: str, heard: str) -> float:
    return difflib.SequenceMatcher(None, _plain(typed), _plain(heard), autojunk=False).ratio()


def judge(text: str, sound: np.ndarray, rate: int, code: str, check: Check) -> float:
    """How right the words are, 0 to 1. Also 1 when nobody can tell: "3 €" can be heard as "three euros"."""
    if re.search(r"\d", text) or not len(sound):
        return float(len(sound) > 0)
    heard = check(sound, rate, _HEARD_AS.get(code, code))
    return 1.0 if heard is None else alike(text, heard)


def resample(sound: np.ndarray, rate: int, new: int = 16000) -> np.ndarray:
    size = int(len(sound) * new / rate)
    spectrum = np.fft.rfft(sound)[:size // 2 + 1]
    return (np.fft.irfft(spectrum, size) * size / len(sound)).astype(np.float32)


def first_part(sound: np.ndarray, rate: int) -> np.ndarray | None:
    """Until the first pause. None when there is no clear one."""
    step = rate // 100
    loud = np.sqrt(np.mean(sound[:len(sound) // step * step].reshape(-1, step) ** 2, axis=1))
    if not len(loud) or loud.max() < 0.01:
        return None
    talks = loud > max(0.012, 0.06 * loud.max())
    start = int(np.argmax(talks))
    quiet = 0
    for i in range(start, len(talks)):
        quiet = 0 if talks[i] else quiet + 1
        if quiet >= 13 and i - start > 14 + quiet:
            if not talks[i:].any():     # this is the end of everything, so the words were not said apart
                return None
            return sound[max(start - 5, 0) * step:(i - quiet + 8) * step]
    return None


# ---- Speaking ------------------------------------------------------------------------------------

class Unusable(Exception):
    """This voice AI cannot speak now. Another voice can."""


class AiVoice:
    """One voice AI. Only one thread may use it; `close` is for the end."""

    _LOAD_SECONDS = 90.0

    def __init__(self, root: Path, key: str, safe: bool = False, engine: str = engines.VULKAN) -> None:
        self.root, self.key, self._model = root, key, MODELS[key]
        self._chosen = self._engine = engines.usable(root, engine)
        self._why = ""                  # why Vulkan does the work of the chosen engine
        self._bad = 0                   # how often in a row the chosen engine gave no answer
        self._safe = safe
        self._card = True               # False after a problem with the graphics card
        self.on_card = False
        self._process: subprocess.Popen | None = None
        self._job: _TiedProcesses | None = None
        self._port, self._secret = 0, ""
        self._samples: dict[str, str] = {}
        self._fill = json.loads((SAMPLES / "sentences.json").read_text(encoding="utf-8"))
        self._closed = False

    # -- the program

    @property
    def ready(self) -> str:
        if not self.on_card:
            return "The AI voice is ready. It uses the processor, so each sentence takes some seconds."
        return "The AI voice is ready. It uses the graphics card" + (
            f" with {engines.name(self._engine)}." if self._engine != engines.VULKAN else
            f" with Vulkan, because {self._why}." if self._why else ".")

    @property
    def runs(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def _free(self) -> float | None:
        """Free memory of the biggest graphics card that the engine can use, None when Windows does not say."""
        cards = engines.cards(self._chosen)
        used = pc.memory_in_use()
        return cards[0].memory - used if cards and cards[0].memory and used else None

    def start(self) -> None:
        """Start the program if it does not run. On the graphics card when there is enough room, else on the processor."""
        if self._closed:
            raise Unusable("closed")
        if self.runs:
            free = self._free()
            if not self.on_card or free is None or free >= _FULL or not self._model.processor:
                return
            log.info("graphics memory is full: the AI voice moves to the processor")
            self._card = False
        self.stop()
        self._engine = self._chosen
        card = self._card and self._room()
        if self._card and not card and self._chosen != engines.VULKAN:
            self._engine = engines.VULKAN       # only this time
            if card := self._room():
                self._why = f"{engines.name(self._chosen)} needs more free graphics memory"
        if not card and not self._model.processor:
            raise Unusable("not enough free graphics memory")
        begin = time.monotonic()
        try:
            self._start(card)
        except (OSError, ValueError, http.client.HTTPException) as error:
            self.stop()
            if card and self._engine != engines.VULKAN and not self._closed:
                self._back_to_vulkan()
                return self.start()
            if not card or not self._model.processor or self._closed:
                raise Unusable("it did not start") from error
            log.warning("the AI voice did not start on the graphics card, so it uses the processor")
            self._card = False
            self._start(False)
        log.info("the AI voice %s is ready after %.1f s, on the %s", self.key, time.monotonic() - begin,
                 f"graphics card with {engines.name(self._engine)}" if self.on_card else "processor")

    def _room(self) -> bool:
        """Whether the graphics card has enough free memory for this engine."""
        free, memory = self._free(), self._model.memory
        if self._engine != engines.VULKAN:
            memory = _MEMORY.get((self._engine, self.key), memory + 0.5 * pc.GB)
        elif not pc.has_vulkan():
            return False
        return free is not None and free >= memory + _ROOM

    def _back_to_vulkan(self) -> None:
        self._why = f"{engines.name(self._chosen)} did not work"
        log.warning("%s for the AI voice, so it uses Vulkan", self._why)
        self._chosen = self._engine = engines.VULKAN

    def _start(self, card: bool) -> None:
        exe = engines.folder(self.root, self._engine if card else engines.VULKAN) / "llama-server.exe"
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self._port = probe.getsockname()[1]
        self._secret = secrets.token_hex(32)
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("LLAMA_", "GGML_", "HF_"))}
        env.update(DISABLE_LAYER_AMD_SWITCHABLE_GRAPHICS_1="1", DISABLE_LAYER_NV_OPTIMUS_1="1")
        if self._safe:
            env.update(GGML_VK_DISABLE_COOPMAT="1", GGML_VK_DISABLE_COOPMAT2="1")
        if card:
            where = ["--device", Translator._device(exe, env), "-ngl", "all", "--split-mode", "none"]
        else:
            env["GGML_VK_VISIBLE_DEVICES"] = ""
            where = ["--device", "none", "-ngl", "0", "--no-mmproj-offload"]
        env["LLAMA_API_KEY"] = self._secret
        # The words must not get into a log, a browser page or a file.
        args = [str(exe), "-m", self._model.model, "-mm", self._model.decoder, "--host", "127.0.0.1",
                "--port", str(self._port), "--offline", "--log-disable", "--no-ui", "--no-agent", "--no-slots",
                "--no-cache-prompt", "--cache-ram", "0", "--parallel", "1", "--ctx-size", "2048",
                "--threads", "1" if card else "4", *where]     # on the card, more threads only keep the processor busy
        self._job = _TiedProcesses()
        self._process = subprocess.Popen(
            args, cwd=self.root / "models", env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
        self._job.add(self._process)
        self.on_card = card
        limit = time.monotonic() + self._LOAD_SECONDS
        while not self._healthy():
            if self._closed or self._process.poll() is not None or time.monotonic() > limit:
                raise OSError("the voice program did not start")
            time.sleep(0.1)
        self._ask("Hello.", "en", "man", 1, 2.0, 1.0, 60)     # the first one makes the graphics programs

    def stop(self) -> None:
        process, self._process = self._process, None
        job, self._job = self._job, None
        if job:
            job.close()
        if process:
            if process.poll() is None:
                process.kill()
            try:
                process.wait(3)
            except subprocess.TimeoutExpired:
                log.error("the voice program did not end")

    def close(self) -> None:
        """From another thread: end now, also in the middle of a sentence."""
        self._closed = True
        if process := self._process:
            process.kill()

    def _healthy(self) -> bool:
        connection = http.client.HTTPConnection("127.0.0.1", self._port, timeout=1)
        try:
            connection.request("GET", "/health")
            return connection.getresponse().status == 200
        except (OSError, http.client.HTTPException):
            return False
        finally:
            connection.close()

    # -- the words

    def _sample(self, code: str, who: str) -> str:
        name = f"{who}_{code if self._model.own_samples else 'en'}.mp3"
        if name not in self._samples:
            self._samples[name] = base64.b64encode((SAMPLES / name).read_bytes()).decode()
        return self._samples[name]

    def _ask(self, text: str, code: str, who: str, seed: int, limit: float, speed: float, timeout: float) -> np.ndarray:
        body = {"input": text, "lang": code, "speaker_ref_b64": self._sample(code, who), "seed": seed,
                "n_predict": int(limit * self._model.steps), "response_format": "pcm16"}
        if speed != 1.0:
            body["speed"] = speed
        connection = http.client.HTTPConnection("127.0.0.1", self._port, timeout=timeout)
        try:
            connection.request("POST", "/tts", json.dumps(body).encode(),
                               {"Content-Type": "application/json", "Authorization": "Bearer " + self._secret})
            reply = connection.getresponse()
            data = reply.read()
            if reply.status != 200:
                raise ValueError("the voice program refused the words")
        finally:
            connection.close()
        return np.frombuffer(data[:len(data) // 2 * 2], np.int16).astype(np.float32) / 32768

    def speak(self, text: str, voice_id: str, check: Check, slow: bool = False) -> tuple[np.ndarray, int]:
        """The sound of these words. `check` hears it and writes the words down, None when it cannot.

        The AI sometimes adds or changes words, mostly in very short texts. So the best of a few tries counts.
        """
        _, who, code = voice_id.split(":")
        self.start()
        words = _plain(text)
        limit = min(4.0 + len(words) * 0.16, _LONGEST)
        speed = _SLOWER if slow and self.key == "zonos" else 1.0
        # Alone, a short word gets nonsense behind it. So the AI says a sentence after it, which is cut off.
        short = self._model.own_samples and len(words) <= 12 and code in self._fill
        whole = text if text[-1:] in ".!?。！？।؟…" else text + ("。" if code in ("ja", "zh") else ".")
        best: tuple[float, np.ndarray] | None = None
        for seed in range(1, (4 if self.on_card else 3)):
            filled = short and seed < 3
            try:
                sound = self._ask(f"{whole} {self._fill[code]}" if filled else whole, code, who, seed,
                                  limit + 5 if filled else limit, speed, 60)
            except (OSError, ValueError, http.client.HTTPException) as error:
                if self._closed:
                    raise Unusable("closed") from error
                other = self._engine != engines.VULKAN
                self._bad += other
                ended = not self.runs or other and self._bad >= 2       # one odd sentence says nothing about the engine
                if self.on_card and ended and (other or self._model.processor):
                    if other:
                        self._back_to_vulkan()
                    else:
                        log.warning("the AI voice ended on the graphics card, so it uses the processor")
                        self._card = False
                    self.stop()     # it can still run without an answer
                    self.start()
                    continue
                self.stop()
                raise Unusable("it did not answer") from error
            self._bad = 0
            if filled:
                sound = first_part(sound, self._model.rate)
                if sound is None:
                    continue
            score = judge(text, sound, self._model.rate, code, check)
            if best is None or score > best[0]:
                best = score, sound
            if score >= GOOD:
                break
        if best is None or best[0] < POOR:
            raise Unusable("the words were not clear")
        return best[1], self._model.rate
