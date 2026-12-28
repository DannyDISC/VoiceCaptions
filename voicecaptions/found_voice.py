"""More voices, made by other people, from Hugging Face. Nothing is asked or downloaded before the person presses a button.

Only voices of one kind work here (VITS, as ONNX files, that read letters and not sounds). They are small and fast and
need no graphics card. The list shows only these, and only with a licence, which the person sees before the download.
"""

from __future__ import annotations

import http.client
import json
import logging
import re
import shutil
import struct
import subprocess
import sys
import threading
import unicodedata
import urllib.error
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

import numpy as np

from . import translation_files as files
from .ai_voice import _TAG, GOOD, POOR, SAMPLES, Check, Unusable, guarded, judge
from .events import FoundVoice, Voice
from .languages import CAPTION_LANGUAGES
from .speech import _TiedProcesses

log = logging.getLogger("voicecaptions.found_voice")

KIND = "found voice"        # Voice.ai
_SITE = "https://huggingface.co"
_LIST = f"{_SITE}/api/models?filter=vits&filter=onnx&limit=1000&full=true&sort=downloads&direction=-1"
_MODEL = "onnx/model.onnx"
_NEEDED = {_MODEL, "config.json", "tokenizer_config.json", "vocab.json"}
_ID = re.compile(r"[A-Za-z0-9][\w.-]{0,95}/[A-Za-z0-9][\w.-]{0,95}(?<!\.)", re.ASCII)
_SIZES = range(5_000_000, 400_000_000)      # smaller ones are only for tests of other programs
_LICENCES = {"mit": "MIT", "apache-2.0": "Apache 2.0", "cc0-1.0": "CC0 1.0", "cc-by-4.0": "CC BY 4.0",
             "cc-by-sa-4.0": "CC BY-SA 4.0", "cc-by-nc-4.0": "CC BY-NC 4.0", "cc-by-nc-sa-4.0": "CC BY-NC-SA 4.0",
             "cc-by-nc-nd-4.0": "CC BY-NC-ND 4.0"}
# These voices name their language with three letters.
_CODES = dict(pair.split(":") for pair in """afr:af amh:am ara:ar arb:ar asm:as aze:az azj:az bak:ba bel:be ben:bn bul:bg
    cat:ca ceb:ceb ces:cs ckb:ckb cym:cy dan:da deu:de ell:el eng:en epo:eo est:et eus:eu fas:fa fin:fi fra:fr gla:gd
    gle:ga glg:gl guj:gu hat:ht heb:he hin:hi hrv:hr hun:hu hye:hy ind:id isl:is ita:it jav:jv jpn:ja kan:kn kat:ka
    kaz:kk-Cyrl khm:km kir:ky kmr:ku kor:ko lao:lo lav:lv lit:lt ltz:lb mal:ml mar:mr mkd:mk mlg:mg mlt:mt mya:my nld:nl
    nob:nb npi:ne nno:nn ory:or pan:pa pol:pl por:pt pus:ps ron:ro rus:ru san:sa sin:si slk:sk slv:sl som:so spa:es
    sqi:sq srp:sr sun:su swe:sv swh:sw swa:sw tam:ta tat:tt tel:te tgk:tg tgl:tl tha:th tuk:tk tur:tr uig:ug ukr:uk
    urd:ur uzb:uz vie:vi war:war yid:yi zlm:ms msa:ms""".split())
_FILLING = {"mms", "tts", "vits", "onnx", "finetuned", "monospeaker", "model", "voice", "webgpu", "traxlate", "cyrl"}
_MEMORY = 3 * 1024 ** 3     # bytes for the process of a voice. A good one needs 0.2 GB
_APOSTROPHES = dict.fromkeys(map(ord, "’‘ʼ`´"), "'")
_DASHES = dict.fromkeys(map(ord, "-‐‑–—_/"), " ")
_END = re.compile(r"(?<=[.!?…。！？؟।])\s*")

_offered: dict[str, FoundVoice] = {}        # only these can be downloaded: the person saw their size and licence


# ---- The list ------------------------------------------------------------------------------------

def _json(address: str, most: int = 3_000_000) -> dict | list:
    request = urllib.request.Request(address, headers={"User-Agent": "VoiceCaptions-setup/1.0"})
    try:
        with urllib.request.build_opener(files._HTTPS()).open(request, timeout=8) as reply:
            data = reply.read(most + 1)
    except urllib.error.HTTPError as error:
        raise files._Problem("Hugging Face is busy. Wait 5 minutes." if error.code == 429 else
                             "Hugging Face did not answer.") from None
    if len(data) > most:
        raise files._Problem("Hugging Face sent too much.")
    return json.loads(data)


def _licence(entry: dict) -> str:
    tags = [str(tag).lower() for tag in entry.get("tags") or ()]
    name = next((tag.removeprefix("license:") for tag in tags if tag.startswith("license:")), "")
    # Meta allows its MMS voices only without earning money. A copy cannot allow more, whatever its page says.
    if "nc" not in name.split("-") and any("mms" in re.split(r"[^a-z]", text) for text in (
            entry["id"].lower(), *(tag for tag in tags if tag.startswith("base_model:")))):
        return _LICENCES["cc-by-nc-4.0"]
    return _LICENCES.get(name, "")


def _language(entry: dict, said: str) -> str:
    """The code in CAPTION_LANGUAGES, "" for a language that this program does not know."""
    if found := re.search(r"mms(?:-tts)?-(?!tts)([a-z]{3})(?![a-z])", entry["id"].lower()):
        return _CODES.get(found[1], "")     # the name is more often right than the settings that were copied
    tags = [str(tag) for tag in entry.get("tags") or ()]
    return next((code for tag in (*tags, said) for code in (_CODES.get(tag, tag),)
                 if code in CAPTION_LANGUAGES and code != "kk"), "")


def _title(name: str, code: str) -> str:
    """What is special about this voice: "Male podcast". The others are copies of the same MMS voice."""
    own = {*_FILLING, CAPTION_LANGUAGES[code].lower(), *(long for long, short in _CODES.items() if short == code)}
    words = [word for word in re.split(r"[-_ ]+", name) if word.lower() not in own]
    text = " ".join(words)
    return text[:1].upper() + text[1:40] if text else "MMS"


def _candidate(entry: object) -> bool:
    try:
        there = {file["rfilename"] for file in entry["siblings"]}
        return bool(_ID.fullmatch(entry["id"]) and re.fullmatch("[0-9a-f]{40}", entry["sha"]) and not entry.get("gated")
                    and not entry.get("private") and there >= _NEEDED and _MODEL + "_data" not in there and _licence(entry))
    except (KeyError, TypeError, AttributeError):
        return False


def _settings(id: str, revision: str) -> tuple[dict, dict]:
    config, letters = (_json(f"{_SITE}/{id}/resolve/{revision}/{name}", 200_000)
                       for name in ("config.json", "tokenizer_config.json"))
    if (config.get("model_type") != "vits" or (config.get("num_speakers") or 1) != 1 or letters.get("phonemize")
            or letters.get("is_uroman") or not 8000 <= int(config["sampling_rate"]) <= 48000):
        raise ValueError("this voice needs another program")
    return config, letters


def _look(entry: dict, stop: threading.Event) -> FoundVoice | None:
    """What the person must know about this voice. None when it cannot work here."""
    if stop.is_set():
        return None
    id, revision = entry["id"], entry["sha"]
    try:
        said = str(_settings(id, revision)[1].get("language") or "")
        said, _, script = said.partition("-script_")
        script = script or ("cyrillic" if "cyrl" in id.lower() else "")
        code = _language(entry, said)
        if not code or stop.is_set():
            return None
        parts = _json(f"{_SITE}/api/models/{id}/revision/{revision}?blobs=true")["siblings"]
        part = next(part for part in parts if part["rfilename"] == _MODEL)
        size, digest = int(part["size"]), str(part["lfs"]["sha256"])
        if size not in _SIZES or not re.fullmatch("[0-9a-f]{64}", digest):
            return None
        return FoundVoice("hf:" + id, revision, _title(id.split("/")[1], code), code, script[:20], _licence(entry), size,
                          digest, int(entry.get("downloads") or 0))
    except (ValueError, KeyError, TypeError, AttributeError, StopIteration):
        return None


def search(stop: threading.Event) -> list[FoundVoice]:
    """All voices on Hugging Face that work here, sorted by language. _Problem has a text for the person."""
    try:
        entries = [entry for entry in _json(_LIST, 20_000_000) if _candidate(entry)]
        problems: list[Exception] = []

        def look(entry: dict) -> FoundVoice | None:
            try:
                return _look(entry, stop)
            except (files._Problem, OSError, http.client.HTTPException) as error:
                problems.append(error)
            except Exception as error:      # one strange repository must not hide all the others
                log.info("a voice was left out: %s", type(error).__name__)
            return None
        with ThreadPoolExecutor(8, "voice-search") as pool:
            found = [voice for voice in pool.map(look, entries) if voice]
    except (OSError, http.client.HTTPException) as error:       # URLError is an OSError
        raise files._Problem("Check your internet connection.") from error
    except (ValueError, TypeError, AttributeError) as error:
        raise files._Problem("Hugging Face sent something strange.") from error
    files._check(stop)
    if problems and not found:
        raise problems[0] if isinstance(problems[0], files._Problem) else files._Problem("Check your internet connection.")
    best: dict[tuple, FoundVoice] = {}      # many people uploaded the same voice
    for voice in sorted(found, key=lambda voice: -voice.downloads):
        best.setdefault((voice.code, voice.script, voice.title), voice)
    log.info("%d voices, %d of the right kind, %d of them work here, %d not reached", len(best), len(entries), len(found),
             len(problems))
    result = sorted(best.values(), key=lambda voice: (CAPTION_LANGUAGES[voice.code], -voice.downloads))
    _offered.update((voice.id, voice) for voice in result)
    return result


# ---- Files ---------------------------------------------------------------------------------------

def _folder(root: Path, key: str) -> Path:
    id = key.removeprefix("hf:")
    if not _ID.fullmatch(id):
        raise ValueError("no voice has this name")
    return root / "models" / "voices" / id.replace("/", "--")


def _about(folder: Path, name: str = "about.json") -> tuple[FoundVoice, dict]:
    about = json.loads((folder / name).read_text(encoding="utf-8"))
    voice = FoundVoice(**about.pop("voice"))
    if _folder(folder.parents[2], voice.id) != folder or voice.code not in CAPTION_LANGUAGES:
        raise ValueError("this file belongs to another voice")
    return voice, about


def here(root: Path) -> list[FoundVoice]:
    """The voices on this PC. Only the sizes: the content was checked after the download."""
    found = []
    for path in sorted((root / "models" / "voices").glob("*/about.json")):
        try:
            voice = _about(path.parent)[0]
            if (path.parent / "model.onnx").stat().st_size == voice.size:
                found.append(voice)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            log.warning("a voice on this PC is damaged")
    return found


def installed(root: Path, key: str) -> bool:
    return any(voice.id == key for voice in here(root))


def voices(root: Path) -> list[Voice]:
    return [Voice(voice.id, voice.title, _TAG.get(voice.code, voice.code), False, KIND) for voice in here(root)]


def remove(root: Path, key: str) -> None:
    folder = _folder(root, key)
    if folder.is_dir():
        shutil.rmtree(folder)


def download(root: Path, key: str, status: Callable[[str, str], None], stop: threading.Event) -> bool:
    """Get one voice of the list, and try it once without playing it."""
    def work() -> None:
        voice, folder = _offered[key], _folder(root, key)
        address = f"{_SITE}/{key.removeprefix('hf:')}/resolve/{voice.revision}/"
        status("downloading", "Checking the files.")
        try:
            config, letters = _settings(key.removeprefix("hf:"), voice.revision)
            table = {letter: number for letter, number in _json(address + "vocab.json", 200_000).items()
                     if len(letter) == 1 and type(number) is int and 0 <= number < 100_000}
            if len(table) < 10:
                raise ValueError("too few letters")
        except (ValueError, KeyError, TypeError, AttributeError):
            raise files._Problem("This voice does not work in this program.") from None
        model = folder / "model.onnx"
        item = files._File(address + _MODEL, voice.size, voice.sha256, voice.licence)
        if not files._available(model, item, stop):
            files._download(model, item, status, stop)
        status("checking", "Trying the voice, without sound.")
        about = {"voice": asdict(voice), "letters": table, "rate": int(config["sampling_rate"]),
                 "blank": letters.get("add_blank") is not False}
        untried = files._part(folder / "about.json")
        untried.write_text(json.dumps(about), encoding="utf-8")
        files._check(stop)
        speaker = Speaker(root, key, about=untried.name)
        try:
            speaker.try_out()
        except _Bad:
            speaker.stop()
            remove(root, key)
            raise files._Problem("This voice does not work in this program, so it was deleted.") from None
        except Unusable:        # perhaps a busy PC. The model stays, so the next try needs no download
            raise files._Problem("The voice could not be tried now.") from None
        finally:
            speaker.stop()
        files._check(stop)
        untried.replace(folder / "about.json")
    return guarded(work, status, stop)


# ---- Speaking ------------------------------------------------------------------------------------

class _Bad(Unusable):
    """It is the voice itself, so another try does not help."""


class Speaker:
    """One found voice, in its own process. The same methods as AiVoice."""

    on_card = False
    ready = "The voice is ready. It does not need the graphics card."
    _LOAD_SECONDS, _SPEAK_SECONDS = 30.0, 20.0
    _CODE = ("import sys; sys.path[:0] = sys.argv[1:3]; from voicecaptions import voice_process; "
             "voice_process.main(sys.argv[3])")

    def __init__(self, root: Path, key: str, safe: bool = False, *, about: str = "about.json") -> None:
        self.key = key
        self.left_out: list[str] = []       # signs of the last words that the voice does not know
        folder = _folder(root, key)
        self._command = [sys.executable, "-I", "-c", self._CODE, str(root / "libs"), str(root), str(folder / "model.onnx")]
        try:
            self._voice, more = _about(folder, about)
            self._letters: dict[str, int] = more["letters"]
            self._rate, self._blank = int(more["rate"]), bool(more["blank"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self._letters = {}
        self._process: subprocess.Popen | None = None
        self._job: _TiedProcesses | None = None
        self._closed = False

    @property
    def runs(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def start(self) -> None:
        if self._closed or not self._letters:
            raise Unusable("closed" if self._closed else "its files are damaged")
        if self.runs:
            return
        self.stop()
        try:
            self._job = _TiedProcesses(_MEMORY)
            self._process = subprocess.Popen(
                self._command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
            self._job.add(self._process)
            self._answer(self._LOAD_SECONDS)
        except OSError as error:
            self.stop()
            raise Unusable("it did not start") from error

    def stop(self) -> None:
        process, self._process = self._process, None
        job, self._job = self._job, None
        if job:
            job.close()
        if process:
            process.kill()
            try:
                process.wait(3)
            except subprocess.TimeoutExpired:
                log.error("the voice process did not end")
            for pipe in (process.stdin, process.stdout):
                try:
                    pipe.close()
                except OSError:     # words that it did not read any more
                    pass

    def close(self) -> None:
        """From another thread: end now, also in the middle of a sentence."""
        self._closed = True
        if process := self._process:
            process.kill()

    def _answer(self, seconds: float) -> np.ndarray:
        process = self._process
        limit = threading.Timer(seconds, process.kill)
        limit.daemon = True
        limit.start()
        try:
            head = process.stdout.read(4)
            size = struct.unpack("<i", head)[0] if len(head) == 4 else -1
            data = process.stdout.read(size) if size > 0 else b""
        finally:
            limit.cancel()
        if size < 0 or len(data) != size:
            raise OSError("the voice did not work")
        return np.frombuffer(data[:size // 2 * 2], "<i2").astype(np.float32) / 32768

    def _numbers(self, text: str) -> list[int]:
        """The letters as the voice knows them. Unusable when it does not know them."""
        # The same letter can be written in two ways, with one sign or with two. Each voice knows its own way.
        forms = [unicodedata.normalize(form, text.lower()) for form in ("NFC", "NFD")]
        text = min(text.lower(), *forms, key=lambda form: sum(letter not in self._letters for letter in form))
        text = text.translate({sign: plain for signs in (_APOSTROPHES, _DASHES) for sign, plain in signs.items()
                               if chr(sign) not in self._letters})
        numbers, known, unknown = [], 0, 0
        for letter in text:
            plain = letter if letter in self._letters else unicodedata.normalize("NFD", letter)[0]     # "é" as "e"
            word = unicodedata.category(letter)[0] in "LM"
            if plain in self._letters:
                numbers.append(self._letters[plain])
                known += word
            else:
                unknown += word
                if (word or unicodedata.category(letter) in ("Sc", "Sm") or letter in "%&@#") and letter not in self.left_out:
                    self.left_out.append(letter)
        if unknown * 10 > known or not known:
            raise _Bad("letters")
        return [number for pair in ((0, number) for number in numbers) for number in pair] + [0] if self._blank else numbers

    def _say(self, numbers: list[int]) -> np.ndarray:
        self.start()
        try:
            self._process.stdin.write(json.dumps(numbers).encode() + b"\n")
            self._process.stdin.flush()
            return self._answer(self._SPEAK_SECONDS)
        except (OSError, ValueError) as error:
            self.stop()
            raise Unusable("closed" if self._closed else "it did not answer") from error

    def try_out(self) -> None:
        """Whether any sound comes, for example from a sentence of its language."""
        numbers = self._numbers(sentence(self._voice.code) or "".join(self._letters)[:60])
        sound = self._say(numbers)
        if not self._rate // 2 < len(sound) < 40 * self._rate or np.abs(sound).max() < 0.02:
            raise _Bad("no sound came")

    def speak(self, text: str, voice_id: str, check: Check, slow: bool = False) -> tuple[np.ndarray, int]:
        """The sound of these words. A try takes less than half a second, so the best of a few counts."""
        self.left_out.clear()
        if any(unicodedata.category(letter)[0] == "N" for letter in text):
            raise Unusable("numbers")       # they would be left out without a word
        parts = [""]
        for part in _END.split(text):       # the voice does not know a full stop, and very short parts are not clear
            if sum(map(str.isalpha, parts[-1])) >= 8:
                parts.append("")
            parts[-1] += part + " "
        if len(parts) > 1 and sum(map(str.isalpha, parts[-1])) < 8:
            parts[-2:] = [parts[-2] + parts[-1]]
        # Spaces around a short word help. These voices were made from long sentences.
        short = sum(map(str.isalpha, text)) <= 12
        numbers = [self._numbers(f"  {part.strip()}  " if short else part.strip()) for part in parts]
        if not sentence(self._voice.code):      # we did not test whether the speech AI can write this language down
            check = lambda *_: None  # noqa: E731
        pause = np.zeros(self._rate // 4, np.float32)
        best: tuple[float, np.ndarray] | None = None
        for _ in range(6 if short else 3):
            sound = np.concatenate([piece for part in numbers for piece in (self._say(part), pause)])
            score = judge(text, sound, self._rate, self._voice.code, check)
            if best is None or score > best[0]:
                best = score, sound
            if score >= GOOD:
                break
        if best[0] < POOR:
            raise Unusable("the words were not clear")
        return best[1], self._rate


def sentence(code: str) -> str:
    """Something to say for a test, "" when we have nothing in this language."""
    return json.loads((SAMPLES / "sentences.json").read_text(encoding="utf-8")).get(code, "")
