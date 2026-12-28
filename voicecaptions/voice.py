"""A computer voice says the typed words, so that people who do not read the chatbox can hear them.

The voices are those of Windows itself, and optional AI voices (ai_voice.py). All of them work on this PC.
VRChat hears them through a virtual microphone: a sound device whose playing side leads to a recording side.
Nothing is ever played on a real speaker.
"""

from __future__ import annotations

import ctypes
import http.client
import json
import logging
import struct
import threading
import time
import unicodedata
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import replace
from ctypes import POINTER, byref, c_void_p, wintypes
from pathlib import Path
from typing import NamedTuple

import numpy as np

from . import ai_voice, found_voice
from .audio import (_CAPTURE, _GUID, _IID_AUDIO_CLIENT, _activate, _check, _Com, _com, _default_output_id, _Device, _device,
                    _microphones, _MicReader, _output_devices, _processes, _WaveFormat)
from .events import Spoken, Voice, VoiceState
from .languages import AI_VOICES, CAPTION_LANGUAGES, choose, voices_for
from .settings import Settings
from .translation import _SCRIPTS

log = logging.getLogger("voicecaptions.voice")

WAITING = 5             # messages
LOUDNESS = 0.1          # of the words, as root mean square (-20 dB)
PEAK = 0.7
SILENT = 0.01
QUIET_BEFORE, QUIET_AFTER = 0.25, 0.2   # seconds. VRChat needs a moment until it lets a voice through
STUCK = 2.0             # seconds in which the device takes no sound
ECHO = 1.0              # seconds after the last word
PATIENCE = 15.0         # seconds for one voice
IDLE = 15 * 60          # seconds without words until an AI voice gives its memory back
TRY_AGAIN = 5 * 60
LATER = 0.7             # seconds until VRChat has shown what it heard


# ---- Voices of Windows (WinRT, Windows.Media.SpeechSynthesis) ------------------------------------

_combase = ctypes.WinDLL("combase")
_combase.WindowsCreateString.argtypes = [wintypes.LPCWSTR, wintypes.UINT, POINTER(c_void_p)]
_combase.WindowsDeleteString.argtypes = [c_void_p]
_combase.WindowsGetStringRawBuffer.argtypes = [c_void_p, POINTER(wintypes.UINT)]
_combase.WindowsGetStringRawBuffer.restype = c_void_p
_combase.RoGetActivationFactory.argtypes = [c_void_p, POINTER(_GUID), POINTER(c_void_p)]
_combase.RoActivateInstance.argtypes = [c_void_p, POINTER(c_void_p)]
_shcore = ctypes.WinDLL("shcore")
_shcore.CreateStreamOverRandomAccessStream.argtypes = [c_void_p, POINTER(_GUID), POINTER(c_void_p)]

_CLASS = "Windows.Media.SpeechSynthesis.SpeechSynthesizer"
_IID_VOICES = _GUID("{7D526ECC-7533-4C3F-85BE-888C2BAEEBDC}")
_IID_SYNTHESIZER = _GUID("{CE9F7C76-97F4-4CED-AD68-D51C458E45C6}")
_IID_ASYNC = _GUID("{00000036-0000-0000-C000-000000000046}")
_IID_RANDOM_STREAM = _GUID("{905A0FE1-BC53-11DF-8C49-001E4FC686DA}")
_IID_STREAM = _GUID("{0000000C-0000-0000-C000-000000000046}")
_IID_RENDER_CLIENT = _GUID("{F294ACFC-3146-4483-A7BF-ADDCA7C260E2}")
_HANDLE = (POINTER(c_void_p),)


class _Text:
    """A text as WinRT wants it."""

    def __init__(self, text: str) -> None:
        self.handle = c_void_p()
        _check("WindowsCreateString", _combase.WindowsCreateString(
            text, len(text.encode("utf-16-le")) // 2, byref(self.handle)))

    def __enter__(self) -> c_void_p:
        return self.handle

    def __exit__(self, *_: object) -> None:
        _combase.WindowsDeleteString(self.handle)


def _read_text(thing: _Com, place: int) -> str:
    handle, length = c_void_p(), wintypes.UINT()
    _check("get text", thing.call(place, _HANDLE, byref(handle)))
    try:
        start = _combase.WindowsGetStringRawBuffer(handle, byref(length))
        return ctypes.wstring_at(start, length.value) if length.value else ""
    finally:
        _combase.WindowsDeleteString(handle)


def _all_voices() -> _Com:
    factory = _Com()
    with _Text(_CLASS) as name:
        _check("RoGetActivationFactory", _combase.RoGetActivationFactory(
            name, byref(_IID_VOICES), byref(factory.pointer)))
    with factory:
        return factory.get("AllVoices", 6)


def _count(voices: _Com) -> int:
    count = wintypes.UINT()
    _check("Size", voices.call(7, (POINTER(wintypes.UINT),), byref(count)))
    return count.value


def list_voices() -> list[Voice]:
    """The voices that are installed. OSError when Windows does not tell. COM must be ready on this thread."""
    found = []
    with _all_voices() as voices:
        for number in range(_count(voices)):
            with voices.get("GetAt", 6, (wintypes.UINT,), number) as voice:
                gender = ctypes.c_int()
                _check("Gender", voice.call(10, (POINTER(ctypes.c_int),), byref(gender)))
                found.append(Voice(_read_text(voice, 7), _read_text(voice, 6).removeprefix("Microsoft "),
                                   _read_text(voice, 8), gender.value == 1))
    return found


def make_speech(text: str, voice_id: str) -> tuple[np.ndarray, int]:
    """The words as sound, and its rate. Nothing is played."""
    engine = _Com()
    with _Text(_CLASS) as name:
        _check("RoActivateInstance", _combase.RoActivateInstance(name, byref(engine.pointer)))
    with engine, engine.query("ISpeechSynthesizer", _IID_SYNTHESIZER) as speaker:
        with _all_voices() as voices:
            for number in range(_count(voices)):
                with voices.get("GetAt", 6, (wintypes.UINT,), number) as voice:
                    if _read_text(voice, 7) == voice_id:
                        _check("put_Voice", speaker.call(8, (c_void_p,), voice.pointer))
                        break
            else:
                raise OSError("this voice is gone")
        with _Text(text) as words, speaker.get("SynthesizeTextToStreamAsync", 6, (c_void_p,), words) as work:
            _wait(work)
            with work.get("GetResults", 8) as result, result.query("IRandomAccessStream", _IID_RANDOM_STREAM) as random:
                stream = _Com()
                _check("CreateStream", _shcore.CreateStreamOverRandomAccessStream(
                    random.pointer, byref(_IID_STREAM), byref(stream.pointer)))
                with stream:
                    return read_wave(_drain(stream))


def _wait(work: _Com) -> None:
    end, state = time.monotonic() + PATIENCE, ctypes.c_int()
    with work.query("IAsyncInfo", _IID_ASYNC) as info:
        while True:
            _check("Status", info.call(7, (POINTER(ctypes.c_int),), byref(state)))
            if state.value == 1:
                return
            if state.value or time.monotonic() > end:
                info.call(9)    # cancel
                raise OSError(f"the voice did not finish, state {state.value}")
            time.sleep(0.003)


def _drain(stream: _Com) -> bytes:
    _check("Seek", stream.call(5, (ctypes.c_longlong, wintypes.DWORD, c_void_p), 0, 0, None))
    parts, buffer, count = [], ctypes.create_string_buffer(65536), wintypes.ULONG()
    while True:
        _check("Read", stream.call(3, (c_void_p, wintypes.ULONG, POINTER(wintypes.ULONG)),
                                   buffer, len(buffer), byref(count)))
        if not count.value:
            return b"".join(parts)
        parts.append(buffer.raw[:count.value])


def read_wave(data: bytes) -> tuple[np.ndarray, int]:
    """A WAV file in memory as float sound, mono."""
    if data[:4] != b"RIFF":
        raise OSError("the voice gave no sound file")
    place, kind = 12, None
    while place + 8 <= len(data):
        name, size = data[place:place + 4], struct.unpack_from("<I", data, place + 4)[0]
        if name == b"fmt ":
            kind = struct.unpack_from("<HHIIHH", data, place + 8)
        elif name == b"data" and kind:
            _, channels, rate, _, _, bits = kind
            if bits != 16:
                raise OSError(f"the voice gave sound with {bits} bits")
            samples = np.frombuffer(data[place + 8:place + 8 + size][:size // (2 * channels) * 2 * channels], np.int16)
            return samples.reshape(-1, channels).mean(axis=1, dtype=np.float32) / 32768, rate
        place += 8 + size + size % 2
    raise OSError("the voice gave no sound")


# ---- Which voice, which words --------------------------------------------------------------------

_ANYWHERE = {"LATIN", "FULLWIDTH", "MICRO", "MODIFIER", "FEMININE", "MASCULINE", "IDEOGRAPHIC"}   # letters of every language


def strange_words(text: str, code: str) -> list[str]:
    """Parts in letters that a voice of this language leaves out without a word."""
    own = {*_ANYWHERE, *_SCRIPTS.get(code, ())}
    parts, part = [], ""
    for letter in text + " ":
        script = unicodedata.name(letter, "?").replace("-", " ").split()[0] if letter.isalpha() else ""
        if script and script not in own:
            part += letter
        elif part:
            parts.append(part)
            part = ""
    return parts


def fit(sound: np.ndarray, rate: int) -> np.ndarray | None:
    """Without the long silence at the ends, and always equally loud. None when there is nothing to hear."""
    loud = np.flatnonzero(np.abs(sound) > SILENT)
    if len(loud) < rate // 50:
        return None
    sound = sound[max(loud[0] - rate // 20, 0):loud[-1] + rate // 10]
    strength = np.sqrt(np.mean(sound[np.abs(sound) > SILENT] ** 2))
    sound = sound * min(LOUDNESS / strength, PEAK / np.abs(sound).max())
    return np.concatenate([np.zeros(int(QUIET_BEFORE * rate), np.float32), sound.astype(np.float32),
                           np.zeros(int(QUIET_AFTER * rate), np.float32)])


# ---- The virtual microphone ----------------------------------------------------------------------

class Cable(NamedTuple):
    play: _Device
    record: _Device     # what the person chooses in VRChat
    ways_in: tuple[str, ...] = ()   # the ids of all devices that lead to it. VB-CABLE has two


_CABLES = ("VB-Audio Virtual Cable", "Steam Streaming Microphone")   # the best one first


def find_cable() -> Cable | None:
    outputs, inputs = _output_devices(), _microphones()
    for name in _CABLES:
        play = next((device for device in outputs if name in device.name and "16ch" not in device.name), None)
        record = next((device for device in inputs if name in device.name and "16ch" not in device.name), None)
        if play and record:
            return Cable(play, record, tuple(device.id for device in outputs if name in device.name))
    return None


class _Output:
    """The playing side of the virtual microphone, straight from Windows."""

    def __init__(self, device: _Device, rate: int) -> None:
        self._render: _Com | None = None
        with _device(device.id) as endpoint:
            self._client = _activate(endpoint, _IID_AUDIO_CLIENT)
        try:
            wave = _WaveFormat(3, 1, rate, rate * 4, 4, 32, 0)      # 3: float, one channel
            convert_well = 0x80000000 | 0x08000000                  # Windows changes the rate and the channels
            _check("Initialize", self._client.call(
                3, (ctypes.c_int, wintypes.DWORD, ctypes.c_longlong, ctypes.c_longlong, POINTER(_WaveFormat), c_void_p),
                0, convert_well, 2_000_000, 0, byref(wave), None))  # room for 0.2 seconds
            size = wintypes.UINT()
            _check("GetBufferSize", self._client.call(4, (POINTER(wintypes.UINT),), byref(size)))
            self._size = size.value
            self._render = self._client.get("GetService", 14, (POINTER(_GUID),), byref(_IID_RENDER_CLIENT))
        except BaseException:
            self.close()
            raise

    def waiting(self) -> int:
        """Samples that are not played yet."""
        count = wintypes.UINT()
        _check("GetCurrentPadding", self._client.call(6, (POINTER(wintypes.UINT),), byref(count)))
        return count.value

    def write(self, sound: np.ndarray) -> int:
        """Take as much as there is room for."""
        count, data = min(self._size - self.waiting(), len(sound)), c_void_p()
        if count > 0:
            _check("GetBuffer", self._render.call(3, (wintypes.UINT, _HANDLE[0]), count, byref(data)))
            part = np.ascontiguousarray(sound[:count], np.float32)
            ctypes.memmove(data, part.ctypes.data, part.nbytes)
            _check("ReleaseBuffer", self._render.call(4, (wintypes.UINT, wintypes.DWORD), count, 0))
        return max(count, 0)

    def start(self) -> None:
        _check("Start", self._client.call(10))

    def close(self) -> None:
        if self._render:
            self._client.call(11)
            self._render.release()
            self._render = None
        self._client.release()


# ---- What VRChat hears ---------------------------------------------------------------------------

_iphlpapi = ctypes.WinDLL("iphlpapi")
_iphlpapi.GetExtendedTcpTable.argtypes = [c_void_p, POINTER(wintypes.DWORD), wintypes.BOOL, wintypes.ULONG, ctypes.c_int,
                                          wintypes.ULONG]


def _vrchat_ports() -> list[int]:
    """Where VRChat on this PC answers questions (OSCQuery). It does so only while OSC is on."""
    games = {id for id, process in _processes().items() if process.exe.lower() == "vrchat.exe"}
    size = wintypes.DWORD(0)
    for _ in range(3 if games else 0):      # the table can grow between two calls
        table = ctypes.create_string_buffer(max(size.value, 4))
        code = _iphlpapi.GetExtendedTcpTable(table, byref(size), False, 2, 3, 0)    # IPv4, listening, with process ids
        if code == 0:
            rows = struct.unpack_from("<I", table.raw)[0]
            found = [struct.unpack_from("<6I", table.raw, 4 + 24 * row) for row in range(rows)]
            return [((port & 0xFF) << 8) | ((port >> 8) & 0xFF) for _, _, port, _, _, id in found if id in games]
        if code != 122:                     # ERROR_INSUFFICIENT_BUFFER
            break
    return []


class _Game(threading.Thread):
    """Asks VRChat again and again, while the voice speaks, how loud it hears the person and whether they are muted."""

    def __init__(self) -> None:
        super().__init__(name="voice in VRChat", daemon=True)
        self.muted: bool | None = None      # None: VRChat does not say it
        self.level: float | None = None     # the loudest moment
        self._over = threading.Event()
        self.start()

    def finish(self) -> None:
        self._over.set()
        self.join(1.5)

    def run(self) -> None:
        try:
            for port in _vrchat_ports():
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
                try:
                    while True:
                        last = self._over.is_set()
                        level, muted = self._ask(connection, "Voice"), self._ask(connection, "MuteSelf")
                        if level is None and muted is None:
                            break
                        if level is not None:
                            self.level = max(self.level or 0.0, float(level))
                        if muted is not None:
                            self.muted = bool(muted)
                        if last:
                            return
                        self._over.wait(0.05)
                finally:
                    connection.close()
        except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError) as error:
            log.info("VRChat did not say what it hears: %s", type(error).__name__)
            self.level = self.level or None     # it did not listen until the end, so silence means nothing

    @staticmethod
    def _ask(connection: http.client.HTTPConnection, name: str) -> float | None:
        connection.request("GET", f"/avatar/parameters/{name}")
        answer = connection.getresponse()
        data = answer.read(4096)
        value = json.loads(data).get("VALUE") if answer.status == 200 else None
        return value[0] if value else None


# ---- Speaking ------------------------------------------------------------------------------------

class _Job(NamedTuple):
    id: int
    text: str
    code: str

    def __repr__(self) -> str:      # the words must never reach the log
        return f"_Job({self.id})"


class TypedVoice:
    """Its own thread makes and plays the words, one message after the other. All methods return at once."""

    def __init__(self, settings: Settings, on_state: Callable[[VoiceState], None],
                 on_news: Callable[[Spoken], None], root: Path | None = None,
                 check: ai_voice.Check = lambda sound, rate, code: None, safe: bool = False) -> None:
        self._engine = settings.graphics
        self._on_state, self._on_news = on_state, on_news
        self._root, self._check, self._safe = root, check, safe     # for the AI voices; no root: only those of Windows
        self._ai: ai_voice.AiVoice | found_voice.Speaker | None = None
        self._state = VoiceState()
        self._wake = False
        self._later: dict[str, float] = {}      # when an AI voice that had not enough memory may try again
        self._chosen, self._code, self._slow = list(settings.voices), settings.spoken_language(), settings.voice_slow
        self._voices: list[Voice] = []
        self._changed = threading.Condition()
        self._jobs: deque[_Job] = deque()
        self._look = True
        self._quiet_at = 0.0            # when the last words are over
        self._echo: tuple[str, ...] = ()    # Settings.mic, when that is the virtual microphone
        self._why = ""                  # the virtual microphone cannot be used
        self._running = True
        self._thread = threading.Thread(target=self._run, name="voice", daemon=True)
        self._thread.start()

    def echoes(self, mic: str) -> bool:
        """Whether this Settings.mic hears the computer voice now. These words are not those of the person."""
        return mic in self._echo and time.monotonic() < self._quiet_at

    def set(self, settings: Settings) -> None:
        now = list(settings.voices), settings.spoken_language()
        changed = now != (self._chosen, self._code)
        (self._chosen, self._code), self._slow = now, settings.voice_slow
        if changed:
            self.wake()

    def uses(self, key: str) -> bool:
        """Whether this AI or found voice is loaded, so that its files are in use."""
        return (ai := self._ai) is not None and ai.key == key

    def typing(self) -> None:
        """Words will come soon, and an AI voice that rests needs some seconds to start."""
        if (ai := self._ai) and not ai.runs:
            self.wake()

    def wake(self) -> None:
        with self._changed:
            self._wake = True
            self._changed.notify()

    def look(self) -> None:
        """Voices or devices can be new."""
        with self._changed:
            self._look = True
            self._changed.notify()

    def say(self, id: int, text: str, code: str) -> None:
        with self._changed:
            full = len(self._jobs) >= WAITING
            if not full:
                self._jobs.append(_Job(id, text, code))
                self._changed.notify()
        if full:
            self._on_news(Spoken(id, "problem", "Not spoken: too many messages wait."))

    def stop(self) -> None:
        with self._changed:
            self._running = False
            jobs = list(self._jobs)
            self._jobs.clear()
            self._changed.notify()
        if ai := self._ai:
            ai.close()
        self._thread.join(2.0)
        for job in jobs:
            self._on_news(Spoken(job.id, "problem", "Not spoken: the voice was turned off."))

    def _run(self) -> None:
        try:
            self._work()
        finally:
            if self._ai:
                self._ai.stop()

    def _work(self) -> None:
        with _com():
            while True:
                with self._changed:
                    awake = self._changed.wait_for(
                        lambda: bool(self._look or self._wake or self._jobs or not self._running),
                        IDLE if self._ai and self._ai.runs else None)
                    if not self._running:
                        return
                    look, self._look = self._look, False
                    wake, self._wake = self._wake or look, False
                    job = self._jobs.popleft() if self._jobs and not look else None
                if not awake:
                    log.info("the AI voice rests")
                    self._ai.stop()
                    self._tell_ai("The AI voice rests and uses no graphics memory. It starts again when you type.")
                    continue
                if look:
                    self._find()
                if job is None:
                    if wake:
                        try:
                            self._start_ai()
                        except Exception as error:      # the thread must live on, for the voices of Windows
                            log.warning("the AI voice did not start: %s", type(error).__name__)
                    continue
                try:
                    news = self._speak(job)
                except Exception as error:      # also from numpy: one bad message must not end the voice
                    log.warning("the voice did not work: %s", error if isinstance(error, OSError) else type(error).__name__)
                    news = Spoken(job.id, "problem", "Not spoken: the voice or the virtual microphone had a problem.")
                    if self._running:
                        self._find()
                self._on_news(news)

    def _find(self) -> Cable | None:
        problem, cable, self._echo, self._why = "", None, (), "the virtual microphone had a problem. See Settings."
        self._voices = ai_voice.voices(self._root) if self._root else []
        found = found_voice.voices(self._root) if self._root else []
        try:
            self._voices += list_voices()
        except OSError as error:
            log.warning("could not list the voices: %s", error)
            if not self._voices and not found:
                problem = "Windows does not give its voices to this program."
        self._voices += found           # the last ones, so that they speak only when they are chosen or alone
        try:
            cable = find_cable()
            if not cable:
                self._why = "there is no virtual microphone. See Settings."
            if cable:
                default = _default_output_id(_CAPTURE) == cable.record.id
                self._echo = (f"mic:{cable.record.label}", *(["default"] if default else []))
            if cable and _default_output_id() in cable.ways_in:
                # Everything that the PC plays would go to the other players, also their own voices.
                problem = ("Windows plays all sound into the virtual microphone, so other players could hear all of it. "
                           "Open the Windows sound settings and choose your headset or speaker as the output. Then press "
                           "Look again.")
                self._why = ("Windows plays all sound into the virtual microphone. In the Windows sound settings, choose "
                             "your headset as the output.")
        except OSError as error:
            log.warning("could not look for the virtual microphone: %s", error)
        self._show(VoiceState("error" if problem else "ok", tuple(self._voices), cable.record.label if cable else "",
                              problem, self._state.ai))
        return None if problem else cable

    def _show(self, state: VoiceState) -> None:
        self._state = state
        if self._running:
            self._on_state(state)

    def _tell_ai(self, text: str) -> None:
        if text != self._state.ai:
            self._show(replace(self._state, ai=text))

    def _ai_for(self, voice: Voice) -> ai_voice.AiVoice | found_voice.Speaker:
        found = voice.ai == found_voice.KIND
        key = voice.id if found else voice.id.split(":")[0]
        if self._ai is None or self._ai.key != key:
            if self._ai:
                self._ai.stop()
            self._ai = (found_voice.Speaker(self._root, key, self._safe) if found
                        else ai_voice.AiVoice(self._root, key, self._safe, self._engine))
        if not self._running:       # `stop` can have come before this one existed
            self._ai.close()
        if not self._ai.runs:
            self._tell_ai("The AI voice starts. This takes a few seconds.")
        return self._ai

    def _start_ai(self) -> None:
        """Before the first words, because this takes some seconds."""
        voice = choose(self._code, self._voices, self._chosen)
        if voice is None or not voice.ai:
            if self._ai:
                self._ai.stop()
            self._tell_ai("")
            return
        for one in self._candidates(voice, self._code):
            if not one.ai:
                return
            try:
                self._ai_for(one).start()
                self._ai_ready()
                return
            except ai_voice.Unusable as error:
                self._ai_failed(one, error)

    def _candidates(self, voice: Voice, code: str) -> list[Voice]:
        """This voice first. When it is an AI and cannot speak, one of the fast AI and then one of Windows can."""
        found = [voice] if time.monotonic() >= self._later.get(voice.ai, 0) else []
        big = AI_VOICES["vox"].name
        for other in voices_for(code, self._voices) if voice.ai else ():
            if other.ai not in (voice.ai, big) and other.ai not in (one.ai for one in found):
                found.append(other)
        return found or [voice]

    def _ai_ready(self) -> None:
        self._tell_ai(self._ai.ready)

    def _ai_failed(self, voice: Voice, error: Exception) -> None:
        log.info("no %s: %s", voice.ai, error)
        if "memory" in str(error):
            self._later[voice.ai] = time.monotonic() + TRY_AGAIN
        self._tell_ai("The big AI voice needs more free graphics memory. Another voice speaks, when there is one."
                      if "memory" in str(error) else "The AI voice could not say it. Another voice speaks, when there is one.")

    def _make(self, voice: Voice, code: str, text: str) -> tuple[Voice, np.ndarray, int]:
        """The sound, and the voice that said it: when an AI cannot, another voice of this language does."""
        problem = ai_voice.Unusable("no voice could say it")
        for one in self._candidates(voice, code):
            if not one.ai:
                return one, *make_speech(text, one.id)
            try:
                sound, rate = self._ai_for(one).speak(text, one.id, self._check, self._slow)
                self._ai_ready()
                return one, sound, rate
            except ai_voice.Unusable as error:
                self._ai_failed(one, error)
                problem = error
        raise problem

    def _speak(self, job: _Job) -> Spoken:
        cable = self._find()            # now: devices come and go, and the person can add a voice at any moment
        if not job.code:
            return Spoken(job.id, "problem", "Not spoken: the language of your words is not clear. In Settings, choose "
                                             "The language that I speak.")
        language = CAPTION_LANGUAGES.get(job.code, job.code)
        voice = choose(job.code, self._voices, self._chosen)
        if voice is None:
            return Spoken(job.id, "problem", f"Not spoken: no voice for {language}.")
        if cable is None:
            return Spoken(job.id, "problem", f"Not spoken: {self._why}")
        text = " ".join(job.text.split())
        strange = strange_words(text, job.code)
        if strange:     # decorated letters, as many names in VRChat have, can become normal ones
            text = unicodedata.normalize("NFKC", text)
            strange = strange_words(text, job.code)
        if voice.ai:
            self._on_news(Spoken(job.id, "speaking", f"{voice.name} gets ready"))
        if voice.ai == found_voice.KIND and not job.id:     # the test has numbers, and these voices cannot read them
            text = found_voice.sentence(job.code)
            if not text:
                return Spoken(0, "problem", f"Write a {language} sentence in the reply box to hear this voice.")
        try:
            voice, sound, rate = self._make(voice, job.code, text)
        except ai_voice.Unusable as error:
            if str(error) in ("numbers", "letters"):
                return Spoken(job.id, "problem", f"Not spoken: this voice cannot read these {error}. " + (
                    "Write them as words, or choose another voice." if str(error) == "numbers" else "Choose another voice."))
            return Spoken(job.id, "problem", "Not spoken: the AI voice could not say this clearly. Try other words.")
        if voice.ai == found_voice.KIND:    # it knows its own letters best
            strange = list(self._ai.left_out)
        sound = fit(sound, rate)
        if sound is None:
            return Spoken(job.id, "problem", f"Not spoken: the {language} voice cannot read these letters."
                          if strange else "Not spoken: the voice made no sound.")
        if self._running:
            self._on_news(Spoken(job.id, "speaking", f"{voice.name} speaks now"))
        game = _Game()
        try:
            end = self._play(cable, sound, rate)
            if end == "arrived" and game.is_alive():
                time.sleep(LATER)
        finally:
            game.finish()
        if end == "stopped":
            return Spoken(job.id, "problem", "The voice was turned off before the end.")
        if end == "unknown":
            return Spoken(job.id, "problem", "The voice played, but perhaps VRChat cannot hear it. Look in Windows under "
                                             "Settings > Privacy & security > Microphone. Apps must be allowed to use it.")
        if end == "lost":
            return Spoken(job.id, "problem", "The voice did not arrive at the virtual microphone. "
                                             "Is it muted in the Windows sound settings?")
        done = f"Spoken by {voice.name}, {max(round(len(sound) / rate), 1)} s"
        log.info("a message was spoken; VRChat: level %s, muted %s", game.level, game.muted)
        if game.muted:
            return Spoken(job.id, "problem", f"{done}, but you are muted in VRChat. Unmute, then send it again.")
        if game.level == 0:
            return Spoken(job.id, "problem", f"{done}, but VRChat shows no sound from it. In VRChat, open Settings > "
                                             f"Audio & Voice and choose {cable.record.label}.")
        if strange:
            return Spoken(job.id, "problem", f"{done}, but not these letters: {', '.join(strange)}")
        return Spoken(job.id, "done", f"{done}. VRChat heard it." if game.level else done)

    def _play(self, cable: Cable, sound: np.ndarray, rate: int) -> str:
        """"arrived" on the side that VRChat hears, "lost", "unknown" when this program may not listen there, "stopped"."""
        try:
            ear = _MicReader(cable.record)
        except OSError as error:        # Windows can forbid microphones. Then nobody can tell
            log.info("could not listen to the virtual microphone: %s", error)
            ear = None
        output, place, peak = None, 0, 0.0
        try:
            output = _Output(cable.play, rate)
            place = output.write(sound)
            output.start()
            before, moved = -1, time.monotonic()
            while self._running:
                self._quiet_at = time.monotonic() + ECHO
                place += output.write(sound[place:])
                waiting = output.waiting()
                if ear:
                    peak = max(peak, float(np.abs(ear.read()).max(initial=0)))
                if place >= len(sound) and not waiting:
                    return "unknown" if ear is None else "arrived" if peak > SILENT else "lost"
                now = time.monotonic()
                if (place, waiting) != before:
                    before, moved = (place, waiting), now
                elif now - moved > STUCK:
                    raise OSError("the virtual microphone takes no sound")
                time.sleep(0.02)
            return "stopped"
        finally:
            if output:
                output.close()
            if ear:
                ear.close()
