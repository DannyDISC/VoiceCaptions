"""Listens to what the PC plays: all of it, one output device, or one app.

Devices are read with PyAudioWPatch (WASAPI loopback). One app is read with Windows' own
"process loopback", which PyAudio does not have, so that part talks COM through ctypes, in a small
helper process (see _AppReader).

One worker thread looks for new sound about every 10 ms. It never waits for sound to arrive, because
loopback delivers nothing at all while nothing plays.
"""

from __future__ import annotations

import ctypes
import logging
import math
import mmap
import os
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from ctypes import POINTER, byref, wintypes
from functools import lru_cache
from pathlib import Path, PureWindowsPath
from typing import NamedTuple, Protocol

import numpy as np
import pyaudiowpatch

from .events import BLOCK, SAMPLE_RATE, Source

log = logging.getLogger("voicecaptions.audio")

VRCHAT = "VRChat.exe"
ALL_SOUND = Source("default", "All PC sound", "default")
WINDOWS_MIC = Source("default", "Windows microphone", "default")   # the one that Windows uses now

_POLL = 0.01          # seconds between two looks for new sound
_CHECK = 0.5          # seconds between two looks at devices and apps
_RETRY = 1.5          # seconds to wait after a device or app could not be opened
_STALLED_CHECKS = 4   # reopen when sound plays but nothing arrived for this many checks
_STOP_TIMEOUT = 1.8


# ---------------------------------------------------------------------------------------------
# From pieces of sound to an unbroken 16 kHz stream
# ---------------------------------------------------------------------------------------------

class _Resampler:
    """Any sample rate to 16 kHz: a low-pass filter that remembers the end of the last piece."""

    STOPBAND_DB = 70.0
    PASS = 0.85   # of the highest frequency that fits; above it the filter fades out

    def __init__(self, rate: int) -> None:
        common = math.gcd(rate, SAMPLE_RATE)
        self._up, self._down = SAMPLE_RATE // common, rate // common

        fine_rate = rate * self._up
        highest = min(rate, SAMPLE_RATE) / 2
        fade = highest * (1 - self.PASS)
        length = (self.STOPBAND_DB - 7.95) / (2.285 * 2 * math.pi * fade / fine_rate)
        self._taps = max(2, math.ceil(length / self._up))   # filter length in input samples
        size = self._taps * self._up
        t = np.arange(size) - (size - 1) / 2
        cutoff = (highest - fade / 2) / fine_rate
        kernel = np.sinc(2 * cutoff * t) * np.kaiser(size, 0.1102 * (self.STOPBAND_DB - 8.7))
        phases = kernel.reshape(self._taps, self._up).T
        phases = phases / phases.sum(axis=1, keepdims=True)   # the same loudness in every phase
        self._phases = phases[:, ::-1].astype(np.float32)

        self._tail = np.zeros(self._taps - 1, np.float32)
        self._next = 0   # where the next output sample lies, in 1/up input samples

    def process(self, samples: np.ndarray) -> np.ndarray:
        if not len(samples):
            return np.zeros(0, np.float32)
        joined = np.concatenate((self._tail, samples))
        at = np.arange(self._next, len(samples) * self._up, self._down)
        self._next += len(at) * self._down - len(samples) * self._up
        self._tail = joined[len(joined) - (self._taps - 1):]
        if not len(at):
            return np.zeros(0, np.float32)
        windows = np.lib.stride_tricks.sliding_window_view(joined, self._taps)[at // self._up]
        return np.einsum("ij,ij->i", windows, self._phases[at % self._up])


class _Timeline:
    """Joins pieces of real sound, and the silence between them, into blocks in real time.

    Real sound is passed on at once and never held back, so no delay can build up. Silence is added
    only for time in which no real sound came. The PC clock and the sound device's clock never run
    at exactly the same speed; `_done` is therefore pulled gently to the PC clock while sound flows,
    instead of letting the difference grow for hours.
    """

    HOLD = 0.08       # a hole must be this long (seconds) before silence goes in
    MAX_FILL = 1.0    # after the PC slept, or a long stall, do not deliver the whole pause
    PULL = 3.0        # seconds in which a clock difference is evened out

    def __init__(self, emit: Callable[[np.ndarray], None], now: float) -> None:
        self._emit = emit
        self._done = now   # the stream is complete up to this moment
        self._quiet = True   # the stream ends with silence that was put in here
        self._rest = np.zeros(0, np.float32)
        self.set_rate(48000)

    def set_rate(self, rate: int) -> None:
        self._rate = rate
        self._resampler = _Resampler(rate)

    def sound(self, samples: np.ndarray, asked: float, now: float) -> None:
        """Real sound that has just arrived. `asked`: when we began to fetch it.

        It ends somewhere between those two moments. On a busy PC they can be far apart.
        """
        seconds = len(samples) / self._rate
        hole = asked - seconds - self._done
        # In the middle of sound a small hole is only a late delivery, and silence would be a click.
        if hole >= self.HOLD or (self._quiet and hole > 0):
            self._silence(hole)
        self._quiet = False
        self._push(samples)
        self._done = min(self._done + seconds, now)
        behind = asked - self._done
        if behind > 0:
            self._done += behind * min(1.0, seconds / self.PULL)

    def idle(self, now: float) -> None:
        """Call this often. Adds silence when no sound has come for a while."""
        hole = now - self.HOLD - self._done
        if hole > 0:
            self._silence(hole)

    def _silence(self, seconds: float) -> None:
        self._done += seconds
        self._quiet = True
        self._push(np.zeros(round(min(seconds, self.MAX_FILL) * self._rate), np.float32))

    def _push(self, samples: np.ndarray) -> None:
        joined = np.concatenate((self._rest, self._resampler.process(samples)))
        whole = len(joined) - len(joined) % BLOCK
        self._rest = joined[whole:]
        for start in range(0, whole, BLOCK):
            self._emit(np.clip(joined[start:start + BLOCK], -1.0, 1.0))


def _to_mono(frames: np.ndarray) -> np.ndarray:
    """Mix (samples, channels) to one channel. Surround order: FL FR C LFE BL BR SL SR."""
    channels = frames.shape[1]
    if channels == 1:
        weights = [1.0]
    elif channels == 2:
        weights = [0.5, 0.5]
    elif channels < 6:
        weights = [0.5, 0.5] + [0.35] * (channels - 2)
    else:
        weights = [0.5, 0.5, 0.7, 0.0] + [0.35] * (channels - 4)
    mono = frames @ np.array(weights, np.float32)
    # One "not a number" would stay in the speech detector's memory for good.
    return np.nan_to_num(mono, copy=False, nan=0.0, posinf=1.0, neginf=-1.0)


# ---------------------------------------------------------------------------------------------
# COM through ctypes
# ---------------------------------------------------------------------------------------------

# Own library objects: argument types set here must not leak into other modules' ctypes calls.
_ole32 = ctypes.WinDLL("ole32")
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
# For hundreds of tiny calls in a row. This one keeps Python's lock during a call; to give it away each
# time would let other busy threads turn 2 ms into seconds.
_kernel32_quick = ctypes.PyDLL("kernel32")
_mmdevapi = ctypes.WinDLL("mmdevapi")
_version = ctypes.WinDLL("version")


class _GUID(ctypes.Structure):
    _fields_ = [("data", ctypes.c_ubyte * 16)]

    def __init__(self, text: str = "{00000000-0000-0000-0000-000000000000}") -> None:
        super().__init__()
        _ole32.CLSIDFromString(ctypes.c_wchar_p(text), byref(self))


class _PropertyKey(ctypes.Structure):
    _fields_ = [("group", _GUID), ("number", wintypes.DWORD)]


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.ULONG), ("data", ctypes.c_void_p)]


class _VariantValue(ctypes.Union):
    _fields_ = [("text", ctypes.c_wchar_p), ("blob", _Blob)]


class _PropVariant(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ushort), ("reserved", ctypes.c_ushort * 3), ("value", _VariantValue)]


class _WaveFormat(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("tag", wintypes.WORD), ("channels", wintypes.WORD), ("rate", wintypes.DWORD),
                ("bytes_per_second", wintypes.DWORD), ("frame_bytes", wintypes.WORD),
                ("bits", wintypes.WORD), ("extra", wintypes.WORD)]


class _LoopbackParams(ctypes.Structure):
    """AUDIOCLIENT_ACTIVATION_PARAMS"""
    _fields_ = [("activation_type", ctypes.c_int), ("process_id", wintypes.DWORD),
                ("mode", ctypes.c_int)]


_CLSID_DEVICE_ENUMERATOR = _GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
_IID_DEVICE_ENUMERATOR = _GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
_IID_SESSION_MANAGER = _GUID("{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}")
_IID_SESSION_CONTROL = _GUID("{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}")
_IID_METER = _GUID("{C02216F6-8C67-4B5B-9D00-D008E73E0064}")
_IID_AUDIO_CLIENT = _GUID("{1CB9AD4C-DBFA-4C32-B178-C2F568A703B2}")
_IID_CAPTURE_CLIENT = _GUID("{C8ADBD64-E71E-48A0-A4DE-185C395CD317}")
_IID_UNKNOWN = _GUID("{00000000-0000-0000-C000-000000000046}")
_IID_AGILE = _GUID("{94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90}")
_IID_ACTIVATION_HANDLER = _GUID("{41D949AB-9862-444A-80F6-C261334DA5EB}")
_FRIENDLY_NAME = _PropertyKey(_GUID("{A45C254E-DF1C-4EFD-8020-67D146A850E0}"), 14)

_CLSCTX_ALL = 23
_RENDER, _CAPTURE, _CONSOLE, _ACTIVE = 0, 1, 0, 1
_SESSION_ACTIVE, _SESSION_EXPIRED = 1, 2
_NOT_FOUND = 0x80070490

_ole32.CoCreateInstance.argtypes = [POINTER(_GUID), ctypes.c_void_p, wintypes.DWORD, POINTER(_GUID),
                                    POINTER(ctypes.c_void_p)]
_ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
_ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
_ole32.CoTaskMemFree.restype = None
_ole32.PropVariantClear.argtypes = [POINTER(_PropVariant)]
_mmdevapi.ActivateAudioInterfaceAsync.argtypes = [
    wintypes.LPCWSTR, POINTER(_GUID), POINTER(_PropVariant), ctypes.c_void_p, POINTER(ctypes.c_void_p)]


class _ComError(OSError):
    def __init__(self, what: str, code: int) -> None:
        self.code = code & 0xFFFFFFFF
        super().__init__(f"{what} failed: 0x{self.code:08X}")


def _check(what: str, code: int) -> None:
    if code < 0:
        raise _ComError(what, code)


@contextmanager
def _com() -> Iterator[None]:
    """COM on this thread. A thread that already uses it in another mode (Qt's) is fine too."""
    started = _ole32.CoInitializeEx(None, 0) >= 0
    try:
        yield
    finally:
        if started:
            _ole32.CoUninitialize()


class _Com:
    """One COM pointer. Methods are called by their place in the interface's table."""

    def __init__(self) -> None:
        self.pointer = ctypes.c_void_p()

    def __enter__(self) -> "_Com":
        return self

    def __exit__(self, *_: object) -> None:
        self.release()

    def call(self, place: int, types: tuple = (), *args: object) -> int:
        table = ctypes.cast(self.pointer, POINTER(POINTER(ctypes.c_void_p)))[0]
        method = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)(table[place])
        return method(self.pointer, *args)

    def get(self, what: str, place: int, types: tuple = (), *args: object) -> "_Com":
        """Call a method whose last argument receives another COM pointer."""
        result = _Com()
        _check(what, self.call(place, (*types, POINTER(ctypes.c_void_p)), *args, byref(result.pointer)))
        return result

    def query(self, what: str, iid: _GUID) -> "_Com":
        return self.get(what, 0, (POINTER(_GUID),), byref(iid))

    def release(self) -> None:
        if self.pointer:
            self.call(2)
            self.pointer = ctypes.c_void_p()


# ---------------------------------------------------------------------------------------------
# Devices, audio sessions and processes
# ---------------------------------------------------------------------------------------------

class _Device(NamedTuple):
    id: str      # Windows' endpoint id
    name: str    # "Speakers (Realtek Audio)"
    twin: int    # 0, or 1, 2, ... for more devices with the same name
    order: int   # place in Windows' list, which PortAudio keeps too

    @property
    def label(self) -> str:
        return f"{self.name} #{self.twin + 1}" if self.twin else self.name


class _Session(NamedTuple):
    process_id: int
    active: bool
    peak: float


class _Process(NamedTuple):
    parent: int
    exe: str


def _device_enumerator() -> _Com:
    enumerator = _Com()
    _check("CoCreateInstance", _ole32.CoCreateInstance(
        byref(_CLSID_DEVICE_ENUMERATOR), None, _CLSCTX_ALL, byref(_IID_DEVICE_ENUMERATOR),
        byref(enumerator.pointer)))
    return enumerator


def _device_id(device: _Com) -> str:
    text = ctypes.c_void_p()
    _check("GetId", device.call(5, (POINTER(ctypes.c_void_p),), byref(text)))
    try:
        return ctypes.wstring_at(text)
    finally:
        _ole32.CoTaskMemFree(text)


def _device_name(device: _Com) -> str:
    value = _PropVariant()
    with device.get("OpenPropertyStore", 4, (wintypes.DWORD,), 0) as store:
        _check("GetValue", store.call(5, (POINTER(_PropertyKey), POINTER(_PropVariant)),
                                      byref(_FRIENDLY_NAME), byref(value)))
    try:
        return (value.value.text if value.type == 31 else None) or "Sound output"
    finally:
        _ole32.PropVariantClear(byref(value))


def _open_devices(enumerator: _Com, flow: int = _RENDER) -> Iterator[_Com]:
    """Every active output device, or with _CAPTURE every microphone, one after the other."""
    with enumerator.get("EnumAudioEndpoints", 3, (ctypes.c_int, wintypes.DWORD), flow, _ACTIVE) as found:
        count = wintypes.UINT()
        _check("GetCount", found.call(3, (POINTER(wintypes.UINT),), byref(count)))
        for index in range(count.value):
            with found.get("Item", 4, (wintypes.UINT,), index) as device:
                yield device


def _output_devices() -> list[_Device]:
    return _devices(_RENDER)


def _microphones() -> list[_Device]:
    return _devices(_CAPTURE)


def _devices(flow: int) -> list[_Device]:
    devices: list[_Device] = []
    with _device_enumerator() as enumerator:
        for order, device in enumerate(_open_devices(enumerator, flow)):
            try:
                device_id, name = _device_id(device), _device_name(device)
            except OSError as error:   # one broken or disappearing device must not hide the others
                log.debug("device %d: %s", order, error)
                continue
            twin = sum(other.name == name for other in devices)
            devices.append(_Device(device_id, name, twin, order))
    return devices


def _default_output_id(flow: int = _RENDER) -> str | None:
    """The device that Windows plays to now, or with _CAPTURE its microphone, or None if there is none."""
    with _device_enumerator() as enumerator:
        try:
            device = enumerator.get("GetDefaultAudioEndpoint", 4, (ctypes.c_int, ctypes.c_int),
                                    flow, _CONSOLE)
        except _ComError as error:
            if error.code == _NOT_FOUND:
                return None
            raise
        with device:
            return _device_id(device)


@contextmanager
def _device(device_id: str) -> Iterator[_Com]:
    with _device_enumerator() as enumerator, \
            enumerator.get("GetDevice", 5, (wintypes.LPCWSTR,), device_id) as device:
        yield device


def _is_active(device_id: str) -> bool:
    state = wintypes.DWORD()
    with _device(device_id) as device:
        _check("GetState", device.call(6, (POINTER(wintypes.DWORD),), byref(state)))
    return state.value == _ACTIVE


def _device_peak(device_id: str) -> float:
    """How loud the device plays at this moment, 0..1."""
    with _device(device_id) as device, _activate(device, _IID_METER) as meter:
        return _meter_peak(meter)


def _activate(device: _Com, iid: _GUID) -> _Com:
    return device.get("Activate", 3, (POINTER(_GUID), wintypes.DWORD, ctypes.c_void_p),
                      byref(iid), _CLSCTX_ALL, None)


def _meter_peak(meter: _Com) -> float:
    peak = ctypes.c_float()
    _check("GetPeakValue", meter.call(3, (POINTER(ctypes.c_float),), byref(peak)))
    return peak.value


def _audio_sessions() -> list[_Session]:
    """Every program that has a sound channel open now, on any active output device."""
    sessions: list[_Session] = []
    with _device_enumerator() as enumerator:
        for device in _open_devices(enumerator):
            try:
                sessions += _sessions_on(device)
            except OSError as error:   # a device that disappears meanwhile
                log.debug("sessions: %s", error)
    return sessions


def _sessions_on(device: _Com) -> list[_Session]:
    sessions: list[_Session] = []
    with _activate(device, _IID_SESSION_MANAGER) as manager, \
            manager.get("GetSessionEnumerator", 5) as found:
        count = ctypes.c_int()
        _check("GetCount", found.call(3, (POINTER(ctypes.c_int),), byref(count)))
        for index in range(count.value):
            with found.get("GetSession", 4, (ctypes.c_int,), index) as basic, \
                    basic.query("IAudioSessionControl2", _IID_SESSION_CONTROL) as control:
                state, process_id = ctypes.c_int(), wintypes.DWORD()
                _check("GetState", control.call(3, (POINTER(ctypes.c_int),), byref(state)))
                # A failure here is a session shared by several processes: it has no one owner.
                if control.call(14, (POINTER(wintypes.DWORD),), byref(process_id)) < 0:
                    continue
                if state.value == _SESSION_EXPIRED or not process_id.value:   # 0: Windows' own sounds
                    continue
                with control.query("IAudioMeterInformation", _IID_METER) as meter:
                    peak = _meter_peak(meter)
                sessions.append(_Session(process_id.value, state.value == _SESSION_ACTIVE, peak))
    return sessions


class _ProcessEntry(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("process_id", wintypes.DWORD),
                ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
                ("exe", wintypes.WCHAR * 260)]


_kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
_kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_kernel32_quick.Process32FirstW.argtypes = _kernel32_quick.Process32NextW.argtypes = [
    wintypes.HANDLE, POINTER(_ProcessEntry)]
_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateEventW.restype = wintypes.HANDLE
_kernel32.WaitForMultipleObjects.argtypes = [
    wintypes.DWORD, POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD]
_kernel32.WaitForMultipleObjects.restype = wintypes.DWORD
_kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [POINTER(wintypes.FILETIME)] * 4
_kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, POINTER(wintypes.DWORD)]
_version.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p]
_version.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
_version.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, POINTER(ctypes.c_void_p),
                                    POINTER(wintypes.UINT)]


def _processes() -> dict[int, _Process]:
    snapshot = _kernel32.CreateToolhelp32Snapshot(2, 0)
    if snapshot in (None, wintypes.HANDLE(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    found: dict[int, _Process] = {}
    entry = _ProcessEntry(size=ctypes.sizeof(_ProcessEntry))
    try:
        more = _kernel32_quick.Process32FirstW(snapshot, byref(entry))
        while more:
            found[entry.process_id] = _Process(entry.parent, entry.exe)
            more = _kernel32_quick.Process32NextW(snapshot, byref(entry))
    finally:
        _kernel32.CloseHandle(snapshot)
    return found


@contextmanager
def _process_handle(process_id: int) -> Iterator[int | None]:
    handle = _kernel32.OpenProcess(0x1000, False, process_id)   # PROCESS_QUERY_LIMITED_INFORMATION
    try:
        yield handle
    finally:
        if handle:
            _kernel32.CloseHandle(handle)


def _started(process_id: int) -> int:
    """When the process started (Windows time), 0 if it is not known."""
    made, other = wintypes.FILETIME(), wintypes.FILETIME()
    with _process_handle(process_id) as handle:
        if not handle or not _kernel32.GetProcessTimes(handle, byref(made), byref(other), byref(other),
                                                       byref(other)):
            return 0
    return made.dwHighDateTime << 32 | made.dwLowDateTime


def _process_path(process_id: int) -> str:
    path, size = ctypes.create_unicode_buffer(32768), wintypes.DWORD(32768)
    with _process_handle(process_id) as handle:
        if handle and _kernel32.QueryFullProcessImageNameW(handle, 0, path, byref(size)):
            return path.value
    return ""


@lru_cache(maxsize=256)
def _description(path: str) -> str:
    """The name a program gives itself, such as "Google Chrome". Empty if it has none."""
    size = _version.GetFileVersionInfoSizeW(path, None)
    data = ctypes.create_string_buffer(size or 1)
    if not size or not _version.GetFileVersionInfoW(path, 0, size, data):
        return ""
    value, length = ctypes.c_void_p(), wintypes.UINT()
    if not _version.VerQueryValueW(data, "\\VarFileInfo\\Translation", byref(value), byref(length)) \
            or length.value < 4:
        return ""
    language, codepage = (ctypes.c_ushort * 2).from_address(value.value)
    key = f"\\StringFileInfo\\{language:04x}{codepage:04x}\\FileDescription"
    if not _version.VerQueryValueW(data, key, byref(value), byref(length)) or not length.value:
        return ""
    return ctypes.wstring_at(value.value, length.value).split("\0")[0].strip()


def _app_name(exe: str, process_id: int | None = None) -> str:
    if exe.lower() == VRCHAT.lower():
        return "VRChat"
    described = _description(_process_path(process_id)) if process_id else ""
    return described or PureWindowsPath(exe).stem


def _app_process(process_id: int, processes: dict[int, _Process]) -> int:
    """The process that a person would call the app.

    Teams, WhatsApp and others play their sound in a "msedgewebview2.exe" helper.
    """
    for _ in range(8):
        process = processes.get(process_id)
        if process is None or process.exe.lower() != "msedgewebview2.exe" or process.parent not in processes:
            break
        process_id = process.parent
    return process_id


def _root_process(exe: str, current: int | None = None) -> int | None:
    """The process to listen to for this app: the top one, because its children are included.

    A program that was started twice has two tops. Then the one that plays sound is chosen; among
    equals the current one, so that the choice does not jump back and forth.
    """
    processes = _processes()
    own = {os.getpid(), *_AppReader.helpers}   # for a person who listens to another Python program
    same = {pid for pid, process in processes.items() if process.exe.lower() == exe.lower() and pid not in own}
    if not same:
        return None
    started = {pid: _started(pid) for pid in same}
    tops = sorted(
        (pid for pid in same
         # A parent that is younger than its child is another process that got the same number.
         if processes[pid].parent not in same or started[processes[pid].parent] > started[pid]),
        key=started.__getitem__)
    if len(tops) < 2:
        return tops[0] if tops else min(same, key=started.__getitem__)

    def top_of(pid: int) -> int:
        for _ in range(64):
            if pid in tops or pid not in processes:
                break
            pid = processes[pid].parent
        return pid

    rank = {pid: 0 for pid in tops}
    for session in _audio_sessions():
        top = top_of(session.process_id)
        if top in rank:
            rank[top] = max(rank[top], 1 + session.active + (session.peak > 0))
    return max(tops, key=lambda pid: (rank[pid], pid == current))   # else the oldest one


def list_sources() -> list[Source]:
    """Everything the person can choose to listen to. Never raises."""
    devices: list[Source] = []
    apps: dict[str, Source] = {}
    with _com():
        try:
            devices = [Source(f"device:{d.label}", d.label, "device") for d in _output_devices()]
        except OSError:
            log.exception("Could not list the output devices")
        try:
            processes = _processes()
            for session in _audio_sessions():
                process_id = _app_process(session.process_id, processes)
                if process_id in (os.getpid(), *_AppReader.helpers) or process_id not in processes:
                    continue
                exe = processes[process_id].exe
                apps.setdefault(exe.lower(), Source(f"app:{exe}", _app_name(exe, process_id), "app"))
        except OSError:
            log.exception("Could not list the apps")
    apps.pop(VRCHAT.lower(), None)
    others = sorted(apps.values(), key=lambda source: source.name.lower())
    return [ALL_SOUND, *devices, Source(f"app:{VRCHAT}", _app_name(VRCHAT), "app"), *others]


def list_microphones() -> list[Source]:
    """Every microphone the person can choose. Never raises."""
    with _com():
        try:
            return [WINDOWS_MIC, *(Source(f"mic:{d.label}", d.label, "mic") for d in _microphones())]
        except OSError:
            log.exception("Could not list the microphones")
            return [WINDOWS_MIC]


# ---------------------------------------------------------------------------------------------
# Readers: one open connection to a device or an app
# ---------------------------------------------------------------------------------------------

class _Reader(Protocol):
    name: str
    rate: int

    def read(self) -> np.ndarray:
        """All sound that arrived since the last call, mono. Never waits. OSError: open it again."""

    def close(self) -> None: ...


class _DeviceReader:
    """One output device, through PyAudioWPatch.

    PortAudio looks for devices only when it starts, so each reader starts it anew (about 40 ms).
    It starts anew only if nobody else uses it, so nothing else in this module does.
    """

    _lock = threading.Lock()   # PortAudio must not be started or ended by two threads at once

    def __init__(self, device: _Device) -> None:
        self.name = device.label
        if not self._lock.acquire(timeout=1):
            raise OSError("PortAudio is still busy with the last device")
        try:
            self._open(device)
        finally:
            self._lock.release()

    def _open(self, device: _Device) -> None:
        self._audio = pyaudiowpatch.PyAudio()
        try:
            info = self._find(device)
            self.rate = int(info["defaultSampleRate"])
            self._channels = int(info["maxInputChannels"])
            self._stream = self._audio.open(
                format=pyaudiowpatch.paFloat32, channels=self._channels, rate=self.rate, input=True,
                input_device_index=info["index"],
                frames_per_buffer=self.rate)   # room for one second if this thread is held up
        except BaseException:
            self._audio.terminate()
            raise

    def _find(self, device: _Device) -> dict:
        loopbacks = list(self._audio.get_loopback_device_info_generator())
        same = [info for info in loopbacks if info["name"] == f"{device.name} [Loopback]"]
        if device.twin < len(same):
            return same[device.twin]
        # PortAudio may shorten a name or garble its accents. It lists devices in Windows' order.
        odd_name = not device.name.isascii() or len(device.name) > 100
        if odd_name and device.order < len(loopbacks):
            return loopbacks[device.order]
        raise OSError("PortAudio does not know this device")   # no name: testers send the log

    def read(self) -> np.ndarray:
        waiting = self._stream.get_read_available()
        if waiting < 0:
            raise OSError(f"PortAudio error {waiting}")
        if not waiting:
            return np.zeros(0, np.float32)
        data = self._stream.read(waiting, exception_on_overflow=False)
        return _to_mono(np.frombuffer(data, np.float32).reshape(-1, self._channels))

    def close(self) -> None:
        with self._lock:
            try:
                self._stream.close()
            finally:
                self._audio.terminate()


class _MicReader:
    """One microphone, straight from Windows. Not with PortAudio: that knows only the devices of the moment when
    its first user began, and _DeviceReader must be that one."""

    rate = 48000

    def __init__(self, device: _Device) -> None:
        self.name = device.label
        self._capture: _Com | None = None
        with _device(device.id) as endpoint:
            self._client = _activate(endpoint, _IID_AUDIO_CLIENT)
        try:
            wave = _WaveFormat(3, 1, self.rate, self.rate * 4, 4, 32, 0)   # 3: float, one channel
            convert_well = 0x80000000 | 0x08000000   # Windows changes the rate and the channels
            _check("Initialize", self._client.call(
                3, (ctypes.c_int, wintypes.DWORD, ctypes.c_longlong, ctypes.c_longlong,
                    POINTER(_WaveFormat), ctypes.c_void_p),
                0, convert_well, 10_000_000, 0, byref(wave), None))   # room for one second
            self._capture = self._client.get("GetService", 14, (POINTER(_GUID),), byref(_IID_CAPTURE_CLIENT))
            _check("Start", self._client.call(10))
        except BaseException:
            self.close()
            raise

    def read(self) -> np.ndarray:
        return np.concatenate([np.zeros(0, np.float32), *_read_packets(self._capture, 1)])

    def close(self) -> None:
        if self._capture:
            self._client.call(11)
            self._capture.release()
        self._client.release()


class _SharedSound:
    """Memory that the app helper writes and this program reads: a few numbers, then a ring of sound.

    Only one side writes each number, and a number is written in one go, so no locks are needed.
    """

    RATE = 48000
    FRAMES = 5 * RATE
    HEAD = 64   # bytes
    WRITTEN, STATE, STOP = 0, 1, 2   # samples so far; 0, then 1 or a Windows error code; 1 to end

    def __init__(self, name: str) -> None:
        memory = mmap.mmap(-1, self.HEAD + 4 * self.FRAMES, tagname=name)
        self.numbers = np.frombuffer(memory, np.int64, self.HEAD // 8)
        self._ring = np.frombuffer(memory, np.float32, offset=self.HEAD)

    def write(self, sound: np.ndarray) -> None:
        written = int(self.numbers[self.WRITTEN])
        first = written % self.FRAMES
        part = min(len(sound), self.FRAMES - first)
        self._ring[first:first + part] = sound[:part]
        self._ring[:len(sound) - part] = sound[part:]
        self.numbers[self.WRITTEN] = written + len(sound)

    def read(self, start: int, end: int) -> np.ndarray:
        first = start % self.FRAMES
        part = min(end - start, self.FRAMES - first)
        return np.concatenate((self._ring[first:first + part], self._ring[:end - start - part]))


class _AppReader:
    """One app with all its child processes, on whatever device it plays.

    Windows keeps only 30 ms of an app's sound, whatever size one asks for. In a program with a window
    and speech detection, Python cannot promise to look that often, and words would get holes. So a small
    helper process does nothing but copy the sound into shared memory, from where it is read at leisure.
    """

    rate = _SharedSound.RATE
    helpers: set[int] = set()   # process ids

    _CODE = ("import sys; sys.path[:0] = sys.argv[1:3]; from voicecaptions import audio; "
             "audio._run_app_helper(sys.argv[3], int(sys.argv[4]), int(sys.argv[5]))")

    def __init__(self, process_id: int, name: str, stop: threading.Event) -> None:
        self.name = name
        self._read = 0
        shared_name = f"Local\\VoiceCaptions-{uuid.uuid4().hex}"
        self._shared = _SharedSound(shared_name)
        package, libraries = Path(__file__).resolve().parents[1], Path(np.__file__).resolve().parents[1]
        self._helper = subprocess.Popen(
            [sys.executable, "-I", "-c", self._CODE, str(libraries), str(package),
             shared_name, str(process_id), str(os.getpid())],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={**os.environ, "OPENBLAS_NUM_THREADS": "1"},   # numpy need not start a thread per core
            creationflags=subprocess.CREATE_NO_WINDOW)
        self.helpers.add(self._helper.pid)
        try:
            give_up = time.monotonic() + 10
            while self._shared.numbers[_SharedSound.STATE] != 1:
                self._check_helper()
                if stop.wait(0.01) or time.monotonic() > give_up:
                    raise OSError("The app helper did not start")
        except BaseException:
            self.close()
            raise

    def _check_helper(self) -> None:
        if self._helper.poll() is not None:
            raise _ComError("App helper", int(self._shared.numbers[_SharedSound.STATE]))

    def read(self) -> np.ndarray:
        end = int(self._shared.numbers[_SharedSound.WRITTEN])
        if end == self._read:
            self._check_helper()
            return np.zeros(0, np.float32)
        # The oldest part of the ring may be written over while it is read, so stay clear of it.
        start = max(self._read, end - self._shared.FRAMES + self.rate)
        self._read = end
        return self._shared.read(start, end)

    def close(self) -> None:
        self._shared.numbers[_SharedSound.STOP] = 1
        try:
            self._helper.wait(0.5)
        except subprocess.TimeoutExpired:
            self._helper.kill()
        finally:
            self.helpers.discard(self._helper.pid)


# The rest of this section runs in the helper process only.

_keep_alive: list[object] = []


def _open_app_client(process_id: int) -> _Com:
    """An IAudioClient that hears one process and its children."""
    params = _LoopbackParams(1, process_id, 0)   # process loopback; 0: include child processes
    variant = _PropVariant(type=65)              # VT_BLOB
    variant.value.blob = _Blob(ctypes.sizeof(params), ctypes.addressof(params))

    # Windows reports through a COM object that we must supply: a pointer to a table of functions.
    # It calls from a thread of its own, which it does only for objects that say they are "agile".
    done = threading.Event()
    known = [bytes(iid.data) for iid in (_IID_UNKNOWN, _IID_AGILE, _IID_ACTIVATION_HANDLER)]

    def query_interface(this: int, iid: int, result: int) -> int:
        fits = ctypes.string_at(iid, 16) in known
        ctypes.c_void_p.from_address(result).value = this if fits else None
        return 0 if fits else -2147467262   # E_NOINTERFACE

    def activate_completed(_this: int, _operation: int) -> int:
        done.set()
        return 0

    pointer, count = ctypes.c_void_p, ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)
    functions = (ctypes.WINFUNCTYPE(ctypes.c_long, pointer, pointer, pointer)(query_interface),
                 count(lambda _this: 1), count(lambda _this: 1),   # not counted: it is never freed
                 ctypes.WINFUNCTYPE(ctypes.c_long, pointer, pointer)(activate_completed))
    table = (pointer * 4)(*(ctypes.cast(function, pointer).value for function in functions))
    handler = ctypes.pointer(table)
    _keep_alive.extend((functions, table, handler))

    with _Com() as operation:
        _check("ActivateAudioInterfaceAsync", _mmdevapi.ActivateAudioInterfaceAsync(
            "VAD\\Process_Loopback", byref(_IID_AUDIO_CLIENT), byref(variant), ctypes.addressof(handler),
            byref(operation.pointer)))
        if not done.wait(5):
            raise OSError("Windows did not open the app connection")
        result = ctypes.c_long()
        with operation.get("GetActivateResult", 3, (POINTER(ctypes.c_long),), byref(result)) as unknown:
            _check("Process loopback", result.value)
            return unknown.query("IAudioClient", _IID_AUDIO_CLIENT)


def _read_packets(capture: _Com, channels: int) -> Iterator[np.ndarray]:
    """All sound that waits in an IAudioCaptureClient, mono."""
    while True:
        data, frames, flags = ctypes.c_void_p(), wintypes.UINT(), wintypes.DWORD()
        _check("GetBuffer", capture.call(
            3, (POINTER(ctypes.c_void_p), POINTER(wintypes.UINT), POINTER(wintypes.DWORD),
                ctypes.c_void_p, ctypes.c_void_p),
            byref(data), byref(frames), byref(flags), None, None))
        if not frames.value:
            return
        if flags.value & 2:   # AUDCLNT_BUFFERFLAGS_SILENT
            sound = np.zeros(frames.value, np.float32)
        else:
            raw = ctypes.string_at(data, frames.value * channels * 4)
            sound = _to_mono(np.frombuffer(raw, np.float32).reshape(-1, channels))
        _check("ReleaseBuffer", capture.call(4, (wintypes.UINT,), frames.value))
        yield sound


def _run_app_helper(shared_name: str, process_id: int, parent_id: int) -> None:
    """The whole helper process: copies an app's sound until it is told to stop or the program is gone."""
    shared = _SharedSound(shared_name)
    parent = _kernel32.OpenProcess(0x00100000, False, parent_id)   # SYNCHRONIZE
    arrived = _kernel32.CreateEventW(None, False, False, None)
    # Windows' own way to give sound threads their turn on a busy PC.
    ctypes.WinDLL("avrt").AvSetMmThreadCharacteristicsW("Audio", byref(wintypes.DWORD()))
    channels, rate = 2, shared.RATE
    try:
        if not parent:
            raise OSError("The program is gone")
        with _com(), _open_app_client(process_id) as client:
            frame = channels * 4
            wave = _WaveFormat(3, channels, rate, rate * frame, frame, 32, 0)   # 3: float
            loopback_with_event = 0x00020000 | 0x00040000
            _check("Initialize", client.call(
                3, (ctypes.c_int, wintypes.DWORD, ctypes.c_longlong, ctypes.c_longlong,
                    POINTER(_WaveFormat), ctypes.c_void_p),
                0, loopback_with_event, 0, 0, byref(wave), None))
            _check("SetEventHandle", client.call(13, (wintypes.HANDLE,), arrived))
            with client.get("GetService", 14, (POINTER(_GUID),), byref(_IID_CAPTURE_CLIENT)) as capture:
                _check("Start", client.call(10))
                shared.numbers[shared.STATE] = 1
                handles = (wintypes.HANDLE * 2)(parent, arrived)
                while not shared.numbers[shared.STOP]:
                    if _kernel32.WaitForMultipleObjects(2, handles, False, 100) == 0:
                        break
                    for sound in _read_packets(capture, channels):
                        shared.write(sound)
                client.call(11)
    except _ComError as error:
        shared.numbers[shared.STATE] = error.code
        raise


# ---------------------------------------------------------------------------------------------
# Finding, opening and following a source
# ---------------------------------------------------------------------------------------------

class _DeviceTarget:
    """One output device, or whichever device Windows plays to now. The key is Windows' device id."""

    def __init__(self, name: str | None) -> None:
        self._wanted = name
        self.name = name or ALL_SOUND.name
        self.missing = f"{name} is not connected" if name else "No speakers or headset found"
        self.log_name = "the sound device" if name else self.name   # "Anna's AirPods" must not be in the log

    def find(self, current: str | None) -> str | None:
        if self._wanted is None:
            return _default_output_id()
        if current and _is_active(current):
            return current
        return next((d.id for d in _output_devices() if d.label == self._wanted), None)

    def open(self, key: str, _stop: threading.Event) -> _Reader:
        device = next((d for d in _output_devices() if d.id == key), None)
        if device is None:
            raise OSError("The device has just gone")
        return _DeviceReader(device)

    def plays(self, key: str) -> bool:
        return _device_peak(key) > 0


class _MicTarget(_DeviceTarget):
    """One microphone, or whichever Windows uses now."""

    def __init__(self, name: str | None) -> None:
        super().__init__(name)
        self.name = name or WINDOWS_MIC.name
        self.missing = f"{name} is not connected" if name else "No microphone found"
        self.log_name = "the microphone"

    def find(self, current: str | None) -> str | None:
        if self._wanted is None:
            return _default_output_id(_CAPTURE)
        if current and _is_active(current):
            return current
        return next((d.id for d in _microphones() if d.label == self._wanted), None)

    def open(self, key: str, _stop: threading.Event) -> _Reader:
        device = next((d for d in _microphones() if d.id == key), None)
        if device is None:
            raise OSError("The microphone has just gone")
        return _MicReader(device)


class _AppTarget:
    """One app. The key is the id of its top process."""

    def __init__(self, exe: str) -> None:
        self._exe = exe
        self.name = self.log_name = _app_name(exe)
        self.missing = f"Open {self.name} to start"

    def find(self, current: int | None) -> int | None:
        return _root_process(self._exe, current)

    def open(self, key: int, stop: threading.Event) -> _Reader:
        return _AppReader(key, _app_name(self._exe, key), stop)

    def plays(self, _key: int) -> bool:
        return True   # an app connection delivers all the time, also while the app is quiet


def _target(source_id: str, microphone: bool = False) -> _DeviceTarget | _AppTarget:
    kind, _, name = source_id.partition(":")
    if microphone:
        return _MicTarget(name if kind == "mic" and name else None)
    if kind == "app" and name:
        return _AppTarget(name)
    if kind == "device" and name:
        return _DeviceTarget(name)
    if source_id != ALL_SOUND.id:
        log.warning("Unknown source %r, using all PC sound", source_id)
    return _DeviceTarget(None)


class _Worker(threading.Thread):
    """Listens to one source until it is stopped."""

    STABLE = 3.0   # a connection that lasted this many seconds counts as good again

    def __init__(self, source_id: str, on_block: Callable[[np.ndarray], None],
                 on_status: Callable[[str, str], None], microphone: bool = False) -> None:
        super().__init__(name="microphone" if microphone else "audio", daemon=True)
        self._target = _target(source_id, microphone)
        self._on_block, self._on_status = on_block, on_status
        self._stopping = threading.Event()
        self._gate = threading.RLock()   # held during a callback, so that stop() can wait for its end
        self._callback_failed = False
        self._last_status: tuple[str, str] | None = None

        self._reader: _Reader | None = None
        self._key: str | int | None = None
        self._opened = 0.0
        self._arrived = 0         # samples since the last check
        self._stalled = 0         # checks in a row in which sound played but did not arrive
        self._failures = 0
        self._next_check = 0.0

    @property
    def stopping(self) -> bool:
        return self._stopping.is_set()

    def stop(self) -> None:
        """May be called several times, also by several threads at once: each call waits for the end."""
        deadline = time.monotonic() + _STOP_TIMEOUT
        self._stopping.set()
        if threading.current_thread() is self:
            return
        if self._gate.acquire(timeout=_STOP_TIMEOUT):
            self._gate.release()
        self.join(max(0.0, deadline - time.monotonic()))
        if self.is_alive():
            log.warning("The sound driver does not answer; its thread is left behind")

    def run(self) -> None:
        with _com():
            timeline = _Timeline(lambda block: self._call(self._on_block, block), time.perf_counter())
            while not self._stopping.wait(_POLL):
                try:
                    self._step(timeline)
                except Exception as error:   # whatever a driver does, keep going
                    self._lost(error)
            self._close()

    def _step(self, timeline: _Timeline) -> None:
        now = time.perf_counter()
        if now >= self._next_check:
            self._next_check = now + _CHECK
            self._follow(timeline)
        asked = time.perf_counter()
        if self._reader:
            sound = self._reader.read()
            now = time.perf_counter()
            if len(sound):
                self._arrived += len(sound)
                timeline.sound(sound, asked, now)
            if now - self._opened > self.STABLE:
                self._failures = 0
            if len(sound) or self._failures < 2:   # after repeated trouble, not before it really works
                self._status("ok", f"Listening to {self._reader.name}")
        timeline.idle(asked)

    def _follow(self, timeline: _Timeline) -> None:
        """Open the source, or open it anew when it has moved to another device or process."""
        key = self._target.find(self._key)
        if self._reader and key == self._key:
            silent = not self._arrived and self._target.plays(key)
            self._stalled = self._stalled + 1 if silent else 0
            self._arrived = 0
            if self._stalled >= _STALLED_CHECKS:
                raise OSError("Sound plays but does not arrive")
            return
        self._close()
        if key is None:
            self._failures = 0
            self._status("waiting", self._target.missing)
            return
        self._reader = self._target.open(key, self._stopping)
        self._key = key
        self._opened = time.perf_counter()
        self._arrived = self._stalled = 0
        timeline.set_rate(self._reader.rate)

    def _lost(self, error: Exception) -> None:
        self._close()
        if self._stopping.is_set():
            return
        self._failures += 1
        self._next_check = time.perf_counter() + (_CHECK if self._failures == 1 else _RETRY)
        if self._failures <= 3:
            log.warning("Lost %s: %s", self._target.log_name, error, exc_info=not isinstance(error, OSError))
        if self._failures < 3:
            self._status("waiting", f"Connecting to {self._target.name}...")
        elif isinstance(self._target, _AppTarget) and sys.getwindowsversion().build < 20348:
            # Per-app loopback is not supported on all Windows 10 builds. Never broaden capture automatically.
            self._status("error", "Windows 10 could not capture this app. Try All PC sound with caption sharing off.")
        else:
            self._status("error", f"Cannot listen to {self._target.name}. Trying again.")

    def _close(self) -> None:
        reader, self._reader, self._key = self._reader, None, None
        if reader:
            try:
                reader.close()
            except Exception as error:
                log.warning("Could not close %s: %s", self._target.log_name, error)

    def _status(self, state: str, message: str) -> None:
        if self._last_status != (state, message):
            self._last_status = (state, message)
            self._call(self._on_status, state, message)

    def _call(self, callback: Callable, *args: object) -> None:
        with self._gate:
            if self._stopping.is_set():
                return
            try:
                callback(*args)
                self._callback_failed = False
            except Exception:
                if not self._callback_failed:   # not 31 times a second
                    log.exception("A receiver of the sound failed")
                self._callback_failed = True


class AudioCapture:
    """Gives `on_block` an unbroken stream of 16 kHz mono blocks, in real time, from one source.

    Both callbacks come from a worker thread. The stream keeps running, with silence, while the
    source is quiet, closed or being changed.
    """

    def __init__(self, source_id: str, on_block: Callable[[np.ndarray], None],
                 on_status: Callable[[str, str], None], microphone: bool = False) -> None:
        self._arguments = (source_id, on_block, on_status, microphone)
        self._worker: _Worker | None = None
        self._lock = threading.Lock()   # a worker must be running before another thread can stop it

    def start(self) -> None:
        with self._lock:
            if self._worker is None or self._worker.stopping:
                self._worker = _Worker(*self._arguments)
                self._worker.start()

    def stop(self) -> None:
        """Returns in less than 2 seconds. No callback comes after that."""
        with self._lock:
            worker = self._worker
        if worker:
            worker.stop()
