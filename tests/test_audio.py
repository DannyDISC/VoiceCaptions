"""Tests for voicecaptions/audio.py.   python -I tests/test_audio.py [-v] [TestClass...]

The tests in "Real..." classes use this PC's own sound system. They play a quiet test signal, and only
to Steam's virtual speakers, which nobody can hear. Without that device they are skipped.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "libs"), str(ROOT)]

import numpy as np  # noqa: E402

from voicecaptions import audio  # noqa: E402
from voicecaptions.events import BLOCK, SAMPLE_RATE  # noqa: E402

VIRTUAL = "Speakers (Steam Streaming Speakers)"
NO_WINDOW = 0x08000000

PLAYER = """
import sys, time, wave
sys.path.insert(0, sys.argv[1])
import numpy as np, pyaudiowpatch as pa
path, name, delay = sys.argv[2], sys.argv[3], float(sys.argv[4])
assert "Steam Streaming Speakers" in name   # never a device that somebody can hear
with wave.open(path) as f:
    rate, data = f.getframerate(), f.readframes(f.getnframes())
audio = pa.PyAudio()
wasapi = audio.get_host_api_info_by_type(pa.paWASAPI)["index"]
device = next(d["index"] for d in audio.get_device_info_generator()
              if d["hostApi"] == wasapi and d["name"] == name and d["maxOutputChannels"])
time.sleep(delay)
stream = audio.open(format=pa.paInt16, channels=2, rate=rate, output=True, output_device_index=device,
                    frames_per_buffer=rate // 2)
print(time.time(), flush=True)
stream.write(data)
time.sleep(0.7)   # half a second is still in the buffer
stream.close()
audio.terminate()
"""

# A program that takes the device for itself alone. All others lose their connection to it.
TAKER = """
import ctypes, sys, time
from ctypes import POINTER, byref, wintypes
sys.path[:0] = sys.argv[1:3]
from voicecaptions import audio
with audio._com():
    device_id = next(d.id for d in audio._output_devices() if d.name == sys.argv[3])
    wave = audio._WaveFormat(1, 2, 48000, 192000, 4, 16, 0)
    with audio._device_enumerator() as devices, \\
            devices.get("GetDevice", 5, (wintypes.LPCWSTR,), device_id) as device, \\
            audio._activate(device, audio._IID_AUDIO_CLIENT) as client:
        audio._check("Initialize", client.call(
            3, (ctypes.c_int, wintypes.DWORD, ctypes.c_longlong, ctypes.c_longlong,
                POINTER(audio._WaveFormat), ctypes.c_void_p), 1, 0, 1000000, 100000, byref(wave), None))
        print("taken", flush=True)
        time.sleep(float(sys.argv[4]))
"""

# A program whose sound comes from another program that it starts later, as browsers do.
PARENT = """
import subprocess, sys, time
time.sleep(1.5)
sys.exit(subprocess.run(sys.argv[1:], creationflags=0x08000000).returncode)
"""


def signal(seconds: float, rate: int = SAMPLE_RATE, seed: int = 1) -> np.ndarray:
    """Noise from 200 to 6000 Hz that gets louder and quieter like syllables. Peak 1."""
    random = np.random.default_rng(seed)
    count = int(seconds * rate)
    spectrum = np.fft.rfft(random.standard_normal(count))
    hertz = np.fft.rfftfreq(count, 1 / rate)
    spectrum[(hertz < 200) | (hertz > 6000)] = 0
    t = np.arange(count) / rate
    noise = np.fft.irfft(spectrum, count) * (0.55 + 0.45 * np.sin(2 * np.pi * 4 * t))
    return (noise / np.abs(noise).max()).astype(np.float32)


def find(part: np.ndarray, whole: np.ndarray) -> tuple[int, float]:
    """Where `part` lies in `whole`, and how alike they are there (1 = the same shape).

    The sound card's samples do not fall on the clip's samples, so parts of a sample are tried too.
    """
    size = 1 << int(np.ceil(np.log2(len(part) + len(whole))))
    product = np.fft.irfft(np.fft.rfft(whole, size) * np.conj(np.fft.rfft(part, size)), size)
    at = int(np.argmax(product[:max(1, len(whole) - len(part) + 1)]))
    there = whole[at:at + len(part)]
    turn = -2j * np.pi * np.fft.rfftfreq(len(part))
    spectrum = np.fft.rfft(part)
    moved = [np.fft.irfft(spectrum * np.exp(turn * shift), len(part)) for shift in np.linspace(-0.6, 0.6, 25)]
    return at, max(float(there @ m / np.sqrt((there @ there) * (m @ m) + 1e-20)) for m in moved)


class Recorder:
    """Receives what an AudioCapture sends, in memory only."""

    def __init__(self, source_id: str) -> None:
        self.blocks: list[np.ndarray] = []
        self.times: list[float] = []
        self.statuses: list[tuple[str, str]] = []
        self.status_times: list[float] = []
        self.capture = audio.AudioCapture(source_id, self._block, self._status)

    def _block(self, block: np.ndarray) -> None:
        self.times.append(time.time())
        self.blocks.append(block)

    def _status(self, state: str, message: str) -> None:
        self.status_times.append(time.time())
        self.statuses.append((state, message))

    @property
    def sound(self) -> np.ndarray:
        return np.concatenate(self.blocks) if self.blocks else np.zeros(0, np.float32)

    @property
    def seconds(self) -> float:
        return len(self.blocks) * BLOCK / SAMPLE_RATE


def wait_until(condition, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.01)
    return False


class ResamplerTest(unittest.TestCase):
    RATES = (8000, 16000, 22050, 44100, 48000, 88200, 96000, 192000)

    def test_pieces_give_the_same_as_the_whole(self):
        random = np.random.default_rng(3)
        for rate in self.RATES:
            with self.subTest(rate=rate):
                sound = signal(1.0, 48000)[:int(rate * 0.7)]
                whole = audio._Resampler(rate).process(sound)
                self.assertAlmostEqual(len(whole), len(sound) * SAMPLE_RATE / rate, delta=1)
                pieces, resampler, at = [], audio._Resampler(rate), 0
                while at < len(sound):
                    size = int(random.integers(1, rate // 40))
                    pieces.append(resampler.process(sound[at:at + size]))
                    at += size
                np.testing.assert_allclose(np.concatenate(pieces), whole, atol=1e-5)

    def test_keeps_speech_and_removes_what_would_fold_back(self):
        for rate in (44100, 48000, 96000, 192000):
            for hertz, low, high in ((100, 0.99, 1.01), (1000, 0.99, 1.01), (6000, 0.98, 1.02),
                                     (8400, 0, 0.001), (10000, 0, 0.001), (15000, 0, 0.001)):
                with self.subTest(rate=rate, hertz=hertz):
                    tone = np.sin(2 * np.pi * hertz * np.arange(rate) / rate).astype(np.float32)
                    out = audio._Resampler(rate).process(tone)[2000:-2000]
                    loudness = float(np.sqrt(2 * np.mean(out ** 2)))
                    self.assertGreaterEqual(loudness, low)
                    self.assertLessEqual(loudness, high)


class MonoTest(unittest.TestCase):
    def test_channels(self):
        for channels in (1, 2, 4, 6, 8):
            with self.subTest(channels=channels):
                same = np.full((10, channels), 0.1, np.float32)
                mono = audio._to_mono(same)
                self.assertEqual(mono.shape, (10,))
                self.assertGreaterEqual(float(mono[0]), 0.0999)
        center_only = np.zeros((4, 6), np.float32)
        center_only[:, 2] = 0.5   # where films put the voices
        self.assertAlmostEqual(float(audio._to_mono(center_only)[0]), 0.35, places=5)

    def test_broken_numbers_do_not_pass(self):
        frames = np.array([[np.nan, 0], [np.inf, 0], [-np.inf, 0]], np.float32)
        self.assertEqual(audio._to_mono(frames).tolist(), [0.0, 1.0, -1.0])


class TimelineTest(unittest.TestCase):
    """The clock logic, with a made-up clock."""

    def setUp(self):
        self.blocks: list[np.ndarray] = []
        self.line = audio._Timeline(self.blocks.append, 0.0)

    @property
    def seconds(self) -> float:
        return len(self.blocks) * BLOCK / SAMPLE_RATE

    def test_only_silence_follows_the_clock(self):
        now = 0.0
        while now < 600:
            now += 0.016
            self.line.idle(now)
            self.assertLess(now - self.seconds, 0.08 + 0.032 + 0.002)
            self.assertLessEqual(self.seconds, now)
        for block in self.blocks:
            self.assertEqual((block.dtype, block.shape), (np.float32, (BLOCK,)))
        self.assertFalse(np.concatenate(self.blocks).any())

    def test_steady_sound_is_not_touched_whatever_the_thread_does(self):
        random = np.random.default_rng(5)
        sound, at, now = signal(20, 48000), 0, 0.0
        while now < 19.5:
            now += random.choice([0.004, 0.016, 0.03, 0.4], p=[0.3, 0.5, 0.18, 0.02])
            ready = int(now * 48000) // 480 * 480   # Windows gives pieces of 10 ms
            if ready > at:
                self.line.sound(sound[at:ready], now, now)
                at = ready
            self.line.idle(now)
        expected = audio._Resampler(48000).process(sound[:at])
        got = np.concatenate(self.blocks)
        np.testing.assert_allclose(got, expected[:len(got)], atol=1e-6)
        self.assertLess(len(expected) - len(got), BLOCK)

    def test_hours_with_a_device_clock_that_is_wrong(self):
        for wrong in (-300e-6, 300e-6):   # 300 ppm is worse than real sound devices are
            with self.subTest(wrong=wrong):
                self.setUp()
                count = 0

                def emit(_block):
                    nonlocal count
                    count += 1

                line = audio._Timeline(emit, 0.0)
                line._resampler = mock.Mock(process=lambda samples: samples[::3])   # only for speed
                piece = np.full(4800, 0.25, np.float32)
                now, pieces = 0.1, 1
                line.sound(piece, now, now)
                with mock.patch.object(line, "_silence", side_effect=AssertionError("silence in sound")):
                    while now < 4 * 3600:
                        now += 0.1 * (1 + wrong)
                        line.sound(piece, now, now)
                        line.idle(now)
                        pieces += 1
                self.assertAlmostEqual(count * BLOCK, pieces * 1600, delta=BLOCK)   # all of it, at once
                self.assertLess(abs(now - line._done), 0.01)   # after hours, silence still starts in time

    def test_a_pause_keeps_its_length(self):
        sound, now, starts = signal(1, 48000), 0.0, []

        def play():
            nonlocal now
            starts.append(now)
            for start in range(0, 48000, 480):
                now += 0.01
                self.line.sound(sound[start:start + 480], now, now)
                self.line.idle(now)

        play()
        for pause in (0.09, 0.5, 3.0):
            before = now
            while now < before + pause:
                now += 0.01
                self.line.idle(now)
            play()
        self.line.idle(now + 0.2)
        got = np.concatenate(self.blocks)
        clip = audio._Resampler(48000).process(sound)[:-200]
        first, alike = find(clip, got[:18000])
        self.assertGreater(alike, 0.999)
        for start in starts[1:]:
            at, alike = find(clip, got[int((start - 0.3) * SAMPLE_RATE):int((start + 1.3) * SAMPLE_RATE)])
            self.assertGreater(alike, 0.999)
            self.assertAlmostEqual(at / SAMPLE_RATE - 0.3 - first / SAMPLE_RATE, 0, delta=0.002)

    def test_a_sleeping_pc_does_not_send_hours_of_silence(self):
        self.line.idle(1.0)
        before = self.seconds
        self.line.idle(8 * 3600.0)
        self.assertLessEqual(self.seconds - before, 1.0 + 0.032)
        self.line.idle(8 * 3600.0 + 1)
        self.assertAlmostEqual(self.seconds - before, 2.0, delta=0.05)

    def test_change_of_rate(self):
        now = 0.0
        for rate in (48000, 44100, 192000, 16000):
            self.line.set_rate(rate)
            for _ in range(100):
                now += 0.01
                self.line.sound(np.full(rate // 100, 2.0, np.float32), now, now)
        got = np.concatenate(self.blocks)
        self.assertAlmostEqual(len(got) / SAMPLE_RATE, 4.0, delta=0.04)
        self.assertLessEqual(float(np.abs(got).max()), 1.0)


class ProcessTest(unittest.TestCase):
    """Which process stands for an app, with a made-up list of processes."""

    def root(self, exe, table, started=None, sessions=(), current=None):
        processes = {pid: audio._Process(parent, name) for pid, (parent, name) in table.items()}
        with mock.patch.object(audio, "_processes", return_value=processes), \
                mock.patch.object(audio, "_started", side_effect=(started or {}).get if started else lambda p: p), \
                mock.patch.object(audio, "_audio_sessions", return_value=list(sessions)):
            return audio._root_process(exe, current)

    def test_top_of_a_browser(self):
        table = {4: (0, "explorer.exe"), 100: (4, "Discord.exe"), 110: (100, "Discord.exe"),
                 120: (100, "Discord.exe"), 130: (120, "Discord.exe"), 140: (4, "other.exe")}
        self.assertEqual(self.root("discord.EXE", table), 100)
        self.assertIsNone(self.root("VRChat.exe", table))

    def test_two_copies(self):
        table = {10: (4, "vlc.exe"), 20: (4, "vlc.exe"), 21: (20, "vlc.exe")}
        quiet, silent, loud = (audio._Session(10, False, 0.0), audio._Session(21, True, 0.0),
                               audio._Session(21, True, 0.2))
        self.assertEqual(self.root("vlc.exe", table), 10)
        self.assertEqual(self.root("vlc.exe", table, sessions=[quiet, loud]), 20)
        self.assertEqual(self.root("vlc.exe", table, sessions=[quiet, silent]), 20)
        both = [audio._Session(10, True, 0.1), loud]
        self.assertEqual(self.root("vlc.exe", table, sessions=both, current=20), 20)
        self.assertEqual(self.root("vlc.exe", table, sessions=both, current=10), 10)

    def test_a_process_number_that_was_used_again(self):
        # The browser's own starter had number 50 and is gone; a later helper of the browser got it.
        table = {60: (50, "chrome.exe"), 50: (60, "chrome.exe")}
        self.assertEqual(self.root("chrome.exe", table, started={60: 1, 50: 2}), 60)

    def test_never_this_program(self):
        table = {os.getpid(): (4, "python.exe"), 70: (os.getpid(), "python.exe"), 80: (4, "python.exe")}
        with mock.patch.object(audio._AppReader, "helpers", {70}):
            self.assertEqual(self.root("python.exe", table), 80)
            del table[80]   # the app was closed: its place must not be taken by the helper
            self.assertIsNone(self.root("python.exe", table))

    def test_list_of_apps(self):
        table = {1: (0, "msedgewebview2.exe"), 7: (0, "ms-teams.exe"), 8: (7, "msedgewebview2.exe"),
                 9: (0, "vrchat.exe"), os.getpid(): (0, "python.exe"), 12: (0, "Spotify.exe")}
        processes = {pid: audio._Process(parent, name) for pid, (parent, name) in table.items()}
        sessions = [audio._Session(pid, True, 0.0) for pid in (8, 9, os.getpid(), 12, 12, 99999)]
        with mock.patch.object(audio, "_processes", return_value=processes), \
                mock.patch.object(audio, "_process_path", return_value=""), \
                mock.patch.object(audio, "_audio_sessions", return_value=sessions):
            apps = [(s.id, s.name) for s in audio.list_sources() if s.kind == "app"]
        self.assertEqual(apps, [("app:VRChat.exe", "VRChat"), ("app:ms-teams.exe", "ms-teams"),
                                ("app:Spotify.exe", "Spotify")])

    def test_list_survives_a_dead_sound_system(self):
        with mock.patch.object(audio, "_device_enumerator", side_effect=OSError("no audio service")), \
                self.assertLogs("voicecaptions.audio", "ERROR"):
            self.assertEqual([s.id for s in audio.list_sources()], ["default", "app:VRChat.exe"])


class FakeReader:
    rate = 48000

    def __init__(self, name="Fake", fail_after=1e9):
        self.name, self.closed = name, False
        self._last, self._end = time.perf_counter(), time.perf_counter() + fail_after

    def read(self):
        now = time.perf_counter()
        if now > self._end:
            raise OSError("unplugged")
        count = int((now - self._last) * 100) * 480
        self._last += count / 48000
        return np.full(count, 0.5, np.float32)

    def close(self):
        self.closed = True


class FakeTarget:
    log_name = "the test device"
    name, missing = "Fake", "Fake is not here"

    def __init__(self):
        self.key, self.readers, self.open_errors, self.fail_after = "a", [], 0, 1e9
        self.reader_class = FakeReader

    def find(self, _current):
        return self.key

    def open(self, key, _stop):
        if self.open_errors:
            self.open_errors -= 1
            raise OSError("busy")
        self.readers.append(self.reader_class(f"Fake {key}", self.fail_after))
        self.fail_after = 1e9
        return self.readers[-1]

    def plays(self, _key):
        return True


class DeafReader(FakeReader):
    def read(self):
        return np.zeros(0, np.float32)


class OlderWindowsTest(unittest.TestCase):
    def test_failed_app_capture_does_not_switch_to_all_pc_sound(self):
        for build in (19045, 22631):
            tell = mock.Mock()
            worker = audio._Worker("app:VRChat.exe", mock.Mock(), tell)
            target = worker._target
            with mock.patch.object(audio.sys, "getwindowsversion", return_value=mock.Mock(build=build)), \
                    self.assertLogs("voicecaptions.audio", "WARNING"):
                for _ in range(3):
                    worker._lost(OSError())
            self.assertIs(worker._target, target)
            state, message = tell.call_args.args
            self.assertEqual(state, "error")
            self.assertEqual("All PC sound" in message, build == 19045)


class WorkerTest(unittest.TestCase):
    """Following, losing and finding sources again, with made-up sources."""

    def setUp(self):
        self.target = FakeTarget()
        patch = mock.patch.object(audio, "_target", return_value=self.target)
        patch.start()
        self.addCleanup(patch.stop)
        for name, value in (("_CHECK", 0.1), ("_RETRY", 0.1)):
            patch = mock.patch.object(audio, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.recorder = Recorder("default")
        self.addCleanup(self.recorder.capture.stop)

    def test_moves_with_the_device_and_waits_for_it(self):
        self.recorder.capture.start()
        self.assertTrue(wait_until(lambda: self.recorder.statuses, 1))
        self.target.key = "b"
        self.assertTrue(wait_until(lambda: len(self.recorder.statuses) == 2, 1))
        self.target.key = None
        self.assertTrue(wait_until(lambda: len(self.recorder.statuses) == 3, 1))
        start, before = time.monotonic(), self.recorder.seconds
        time.sleep(0.5)
        self.assertAlmostEqual(self.recorder.seconds - before, time.monotonic() - start, delta=0.08)
        self.target.key = "c"
        self.assertTrue(wait_until(lambda: len(self.recorder.statuses) == 4, 1))
        self.assertEqual(self.recorder.statuses, [
            ("ok", "Listening to Fake a"), ("ok", "Listening to Fake b"),
            ("waiting", "Fake is not here"), ("ok", "Listening to Fake c")])
        self.recorder.capture.stop()
        self.assertTrue(all(reader.closed for reader in self.target.readers))

    def test_unplugged_and_back(self):
        self.target.fail_after = 0.3
        with self.assertLogs("voicecaptions.audio", "WARNING"):
            self.recorder.capture.start()
            self.assertTrue(wait_until(lambda: len(self.recorder.statuses) == 3, 2))
        self.assertEqual([state for state, _ in self.recorder.statuses], ["ok", "waiting", "ok"])
        self.assertTrue(self.target.readers[0].closed)

    def test_says_when_it_does_not_work_and_when_it_works_again(self):
        self.target.open_errors = 6
        with self.assertLogs("voicecaptions.audio", "WARNING") as logs, \
                mock.patch.object(audio._Worker, "STABLE", 0.3):
            self.recorder.capture.start()
            self.assertTrue(wait_until(lambda: len(self.recorder.statuses) == 3, 4))
        self.assertEqual([state for state, _ in self.recorder.statuses], ["waiting", "error", "ok"])
        self.assertEqual(len(logs.output), 3)   # the log is not flooded
        self.assertGreater(self.recorder.seconds, 0.5)   # silence went on meanwhile

    def test_opens_again_when_sound_plays_but_none_arrives(self):
        self.target.reader_class = DeafReader
        with self.assertLogs("voicecaptions.audio", "WARNING"):
            self.recorder.capture.start()
            self.assertTrue(wait_until(lambda: self.recorder.statuses[-1:] == [
                ("error", "Cannot listen to Fake. Trying again.")], 4))
            self.target.reader_class = FakeReader
            with mock.patch.object(audio._Worker, "STABLE", 0.3):
                self.assertTrue(wait_until(lambda: self.recorder.statuses[-1][0] == "ok", 3))

    def test_a_receiver_that_fails_does_not_end_it(self):
        calls = []

        def broken(block):
            calls.append(block)
            raise ValueError("bug in another part")

        capture = audio.AudioCapture("default", broken, lambda *_: None)
        with self.assertLogs("voicecaptions.audio", "ERROR") as logs:
            capture.start()
            self.assertTrue(wait_until(lambda: len(calls) > 10, 2))
            capture.stop()
        self.assertEqual(len(logs.output), 1)

    def test_stop_from_inside_a_callback(self):
        calls = []

        def stop_now(block):
            calls.append(block)
            capture.stop()

        capture = audio.AudioCapture("default", stop_now, lambda *_: None)
        capture.start()
        self.assertTrue(wait_until(lambda: calls, 1))
        time.sleep(0.2)
        self.assertEqual(len(calls), 1)

    def test_stop_waits_for_a_callback_but_not_forever(self):
        entered, leave, calls = threading.Event(), threading.Event(), []

        def slow(_block):
            calls.append(1)
            entered.set()
            leave.wait(5)

        capture = audio.AudioCapture("default", slow, lambda *_: None)
        capture.start()
        self.assertTrue(entered.wait(1))
        start = time.monotonic()
        with self.assertLogs("voicecaptions.audio", "WARNING"):
            capture.stop()
        self.assertLess(time.monotonic() - start, 2)
        leave.set()
        time.sleep(0.2)
        self.assertEqual(len(calls), 1)

    def test_start_again(self):
        for _ in range(20):
            self.recorder.capture.start()
            self.recorder.capture.start()   # a second start does nothing
            count = len(self.recorder.blocks)
            self.assertTrue(wait_until(lambda: len(self.recorder.blocks) > count, 1))
            self.recorder.capture.stop()
            self.recorder.capture.stop()
            count = len(self.recorder.blocks)
            time.sleep(0.02)
            self.assertEqual(len(self.recorder.blocks), count)

    def test_stop_while_another_thread_stops(self):
        """The second stop() must wait as well, not return because the first one is busy with it."""
        entered, leave = threading.Event(), threading.Event()

        def slow(_block):
            entered.set()
            leave.wait(5)

        capture = audio.AudioCapture("default", slow, lambda *_: None)
        capture.start()
        self.assertTrue(entered.wait(1))
        stops = [threading.Thread(target=capture.stop) for _ in range(2)]
        for thread in stops:
            thread.start()
        time.sleep(0.1)
        self.assertTrue(all(thread.is_alive() for thread in stops))
        leave.set()
        for thread in stops:
            thread.join(1)
        self.assertFalse(any(thread.is_alive() for thread in stops))

    def test_start_and_stop_from_different_threads(self):
        failures = []

        def call(method):
            try:
                gate.wait()
                method()
            except Exception as error:
                failures.append(error)

        interval = sys.getswitchinterval()
        self.addCleanup(sys.setswitchinterval, interval)
        sys.setswitchinterval(1e-6)
        for _ in range(200):
            gate, capture = threading.Barrier(3), audio.AudioCapture("default", lambda _: None, lambda *_: None)
            threads = [threading.Thread(target=call, args=(method,))
                       for method in (capture.start, capture.stop, capture.stop)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            capture.stop()
        self.assertEqual(failures, [])
        self.assertNotIn("audio", [thread.name for thread in threading.enumerate()])


class TargetTest(unittest.TestCase):
    def test_source_ids(self):
        self.assertEqual(audio._target("app:VRChat.exe").missing, "Open VRChat to start")
        self.assertEqual(audio._target("device:Headset: left").missing, "Headset: left is not connected")
        self.assertEqual(audio._target("default").missing, "No speakers or headset found")

    def test_no_device_name_in_the_log(self) -> None:
        for target in (audio._target("device:Anna's AirPods"), audio._MicTarget("mic:Anna's AirPods")):
            self.assertIn("Anna", target.missing)          # the window says it
            self.assertNotIn("Anna", target.log_name)
        with self.assertLogs("voicecaptions.audio", "WARNING"):
            self.assertEqual(audio._target("nonsense").name, "All PC sound")

    def test_two_devices_with_one_name(self):
        first = audio._Device("x", "Headset", 0, 0)
        second = audio._Device("y", "Headset", 1, 1)
        with mock.patch.object(audio, "_output_devices", return_value=[first, second]):
            self.assertEqual(audio._DeviceTarget("Headset").find(None), "x")
            self.assertEqual(audio._DeviceTarget("Headset #2").find(None), "y")
            self.assertIsNone(audio._DeviceTarget("Headset #3").find(None))


def has_virtual_device() -> bool:
    return any(source.name == VIRTUAL for source in audio.list_sources())


class RealSystemTest(unittest.TestCase):
    """This PC's devices and apps. Nothing is played."""

    def test_sources(self):
        sources = audio.list_sources()
        for source in sources:
            print("   ", source)
        self.assertEqual(sources[0].id, "default")
        self.assertIn("app:VRChat.exe", [source.id for source in sources])
        self.assertEqual(len({source.id for source in sources}), len(sources))
        with audio._com():
            self.assertEqual(sum(source.kind == "device" for source in sources), len(audio._output_devices()))
            self.assertIn(audio._default_output_id(), [device.id for device in audio._output_devices()])

    def test_a_broken_device_does_not_hide_the_others(self):
        names = iter(["first", audio._ComError("GetValue", -2147024891), "third", "fourth", "fifth"])

        def name(_device):
            answer = next(names, "more")
            if isinstance(answer, Exception):
                raise answer
            return answer

        with audio._com():
            everything = audio._output_devices()
            if len(everything) < 2:
                self.skipTest("needs two output devices")
            with mock.patch.object(audio, "_device_name", side_effect=name):
                rest = audio._output_devices()
        self.assertEqual([(d.id, d.order) for d in rest],
                         [(d.id, d.order) for d in everything if d.order != 1])

    def test_sources_from_a_window_thread(self):
        """Qt starts COM on its thread in the other mode ("apartment")."""
        result = []

        def window_thread():
            ole32 = ctypes.WinDLL("ole32")
            ole32.OleInitialize(None)
            result.append(audio.list_sources())
            ole32.OleUninitialize()

        thread = threading.Thread(target=window_thread)
        thread.start()
        thread.join(10)
        self.assertEqual([s.id for s in result[0] if s.kind == "device"],
                         [s.id for s in audio.list_sources() if s.kind == "device"])

    def test_app_that_is_not_open(self):
        recorder = Recorder("app:NotInstalled-1234.exe")
        start = time.monotonic()
        recorder.capture.start()
        time.sleep(2)
        elapsed = time.monotonic() - start
        recorder.capture.stop()
        self.assertEqual(recorder.statuses, [("waiting", "Open NotInstalled-1234 to start")])
        self.assertAlmostEqual(recorder.seconds, elapsed, delta=0.15)
        self.assertFalse(recorder.sound.any())


@unittest.skipUnless(has_virtual_device(), "Steam's virtual speakers are not on this PC")
class RealPlaybackTest(unittest.TestCase):
    """A quiet test signal through Steam's virtual speakers, and back."""

    @classmethod
    def setUpClass(cls):
        cls.folder = Path(tempfile.mkdtemp(prefix="voicecaptions-test-"))
        cls.addClassCleanup(shutil.rmtree, cls.folder, ignore_errors=True)
        # A copy of Python with its own name, so that the tests find it and no other Python program.
        cls.exe = cls.folder / f"VoiceCaptionsTest{os.getpid()}.exe"
        home = Path(sys.base_prefix)
        shutil.copy(home / "python.exe", cls.exe)
        for library in home.glob("*.dll"):
            shutil.copy(library, cls.folder)
        (cls.folder / "pyvenv.cfg").write_text(f"home = {home}\n", encoding="utf-8")
        if (home / "python314._pth").is_file():   # the Python that comes with the exe finds its parts this way
            (cls.folder / "python314._pth").write_text(f"{home}\\python314.zip\n{home}\n", encoding="utf-8")
        cls.clip = signal(6)
        cls.clip_path = cls.write("clip.wav", 6, 48000)

    @classmethod
    def write(cls, name: str, seconds: float, rate: int) -> Path:
        count = int(seconds * rate)
        sound = np.fft.irfft(np.fft.rfft(signal(seconds)), count) * (rate / SAMPLE_RATE) * 0.1
        path = cls.folder / name
        with wave.open(str(path), "wb") as file:
            file.setparams((2, 2, rate, 0, "NONE", ""))
            file.writeframes(np.repeat((sound * 32767).astype("<i2"), 2).tobytes())
            file.writeframes(bytes(4 * rate))   # a second of silence, because the end can get lost
        return path

    def command(self, exe: Path, delay: float = 0, clip: Path | None = None) -> list[str]:
        return [str(exe), "-I", "-c", PLAYER, str(ROOT / "libs"), str(clip or self.clip_path), VIRTUAL, str(delay)]

    def run_child(self, command: list[str]) -> subprocess.Popen:
        child = subprocess.Popen(command, stdout=subprocess.PIPE, text=True, creationflags=NO_WINDOW)

        def end():
            if child.poll() is None:
                child.kill()
            child.communicate()

        self.addCleanup(end)
        return child

    def play(self, *arguments, **keywords) -> float:
        """Play to the end. Returns when the sound started (time.time())."""
        child = self.run_child(self.command(*arguments, **keywords))
        output, _ = child.communicate(timeout=30)
        self.assertEqual(child.returncode, 0)
        return float(output.split()[0])

    def record(self, source_id: str) -> Recorder:
        recorder = Recorder(source_id)
        self.addCleanup(recorder.capture.stop)
        recorder.capture.start()
        return recorder

    def assert_heard(self, recorder: Recorder, clip: np.ndarray, played: float | None, name: str) -> None:
        """Every second of the clip must be there, in the right place."""
        sound = recorder.sound
        first, alike = find(clip, sound)
        places, worst = [], 1.0
        for start in range(0, len(clip) - SAMPLE_RATE + 1, SAMPLE_RATE):
            at, same = find(clip[start:start + SAMPLE_RATE], sound)
            places.append(at - start - first)
            worst = min(worst, same)
        late = f", {1000 * (recorder.times[first // BLOCK] - played):.0f} ms after play()" if played else ""
        print(f"    {name}: alike {alike:.4f}, worst second {worst:.4f}, moved {places}{late}")
        self.assertGreater(alike, 0.98)
        self.assertGreater(worst, 0.98)
        self.assertLessEqual(max(map(abs, places)), 1)

    def test_heard_by_device_and_by_app(self):
        device = self.record(f"device:{VIRTUAL}")
        app = self.record(f"app:{self.exe.name}")
        time.sleep(0.8)
        started = time.time() - 0.8
        played = self.play(self.exe, 1.0)
        time.sleep(0.3)
        for recorder in (device, app):
            recorder.capture.stop()
        self.assert_heard(device, self.clip, played, "device")
        self.assert_heard(app, self.clip, played, "app")
        self.assertEqual([state for state, _ in app.statuses][:2], ["waiting", "ok"])
        self.assertAlmostEqual(device.seconds, device.times[-1] - started, delta=0.2)

    def test_app_whose_child_plays_and_app_that_is_opened_again(self):
        app = self.record(f"app:{self.exe.name}")
        self.assertTrue(wait_until(lambda: app.statuses, 2))
        for _ in range(2):
            count = len(app.blocks)
            child = self.run_child([str(self.exe), "-I", "-c", PARENT, *self.command(Path(sys.executable))])
            child.communicate(timeout=30)
            self.assertTrue(wait_until(lambda: app.statuses[-1][0] == "waiting", 2))
            heard = Recorder("default")
            heard.blocks, heard.times = app.blocks[count:], app.times[count:]
            self.assert_heard(heard, self.clip, None, "child of the app")
        self.assertEqual([state for state, _ in app.statuses], ["waiting", "ok"] * 2 + ["waiting"])

    def test_other_apps_are_not_heard(self):
        quiet = self.run_child([str(self.exe), "-I", "-c", "import time; time.sleep(8)"])
        app = self.record(f"app:{self.exe.name}")
        self.assertTrue(wait_until(lambda: app.statuses[-1:] and app.statuses[-1][0] == "ok", 3))
        self.play(Path(sys.executable), clip=self.write("short.wav", 2, 48000))
        self.assertIsNone(quiet.poll())
        app.capture.stop()
        self.assertGreater(app.seconds, 2.5)
        self.assertEqual(float(np.abs(app.sound).max()), 0.0)

    def test_follows_the_default_device(self):
        """Windows' setting is not touched: only the question "which one is it?" gets another answer."""
        with audio._com():
            devices = audio._output_devices()
        virtual = next(device.id for device in devices if device.name == VIRTUAL)
        current = next(device.id for device in devices if "VIVE Virtual" in device.name or device.id != virtual)
        with mock.patch.object(audio, "_default_output_id", side_effect=lambda: current):
            recorder = self.record("default")
            self.assertTrue(wait_until(lambda: recorder.statuses, 2))
            child = self.run_child(self.command(self.exe))
            played = float(child.stdout.readline())
            time.sleep(1.5)
            current, changed = virtual, time.time()
            self.assertTrue(wait_until(lambda: len(recorder.statuses) == 2, 2))
            took = recorder.status_times[1] - changed
            child.communicate(timeout=30)
            recorder.capture.stop()
        self.assertEqual(recorder.statuses[1], ("ok", f"Listening to {VIRTUAL}"))
        at, alike = find(self.clip[-2 * SAMPLE_RATE:], recorder.sound)
        print(f"    changed device in {took:.2f} s, then alike {alike:.4f}")
        self.assertLess(took, 1.0)
        self.assertGreater(alike, 0.98)
        # Time went on during the change: the end of the clip is where the clock says.
        self.assertAlmostEqual(recorder.times[(at + 2 * SAMPLE_RATE) // BLOCK] - played, 6, delta=0.3)

    def test_device_taken_by_another_program_and_given_back(self):
        recorder = self.record(f"device:{VIRTUAL}")
        self.assertTrue(wait_until(lambda: recorder.statuses, 2))
        with self.assertLogs("voicecaptions.audio", "WARNING"):
            taker = self.run_child([sys.executable, "-I", "-c", TAKER, str(ROOT / "libs"), str(ROOT), VIRTUAL, "5"])
            self.assertEqual(taker.stdout.readline().strip(), "taken")
            self.assertTrue(wait_until(lambda: recorder.statuses[-1][0] == "waiting", 1))
            self.assertTrue(wait_until(lambda: recorder.statuses[-1][0] == "error", 4))
            taker.communicate(timeout=20)
        given_back = time.time()
        time.sleep(1.7)
        played = self.play(self.exe)
        recorder.capture.stop()
        self.assert_heard(recorder, self.clip, played, "after the device came back")
        self.assertEqual([state for state, _ in recorder.statuses], ["ok", "waiting", "error", "ok"])
        print(f"    ok again {recorder.status_times[-1] - given_back:.1f} s after the device was given back")

    def test_nothing_is_lost_while_the_program_is_busy(self):
        """Threads that compute in Python without a pause: far worse than the real program."""
        recorders = {"device": self.record(f"device:{VIRTUAL}"), "app": self.record(f"app:{self.exe.name}")}
        child = self.run_child(self.command(self.exe, 1.0))
        child.stdout.readline()
        finished = threading.Event()

        def compute():
            while not finished.is_set():
                sum(range(2000))

        threads = [threading.Thread(target=compute) for _ in range(2)]
        for thread in threads:
            thread.start()
        child.communicate(timeout=60)
        finished.set()
        for thread in threads:
            thread.join()
        time.sleep(0.5)
        for name, recorder in recorders.items():
            recorder.capture.stop()
            self.assert_heard(recorder, self.clip, None, f"{name}, busy program")

    def test_helper_that_dies_is_replaced(self):
        self.run_child([str(self.exe), "-I", "-c", "import time; time.sleep(30)"])
        app = self.record(f"app:{self.exe.name}")
        self.assertTrue(wait_until(lambda: app.statuses[-1:] and app.statuses[-1][0] == "ok", 3))
        (helper,) = audio._AppReader.helpers
        with self.assertLogs("voicecaptions.audio", "WARNING"):
            os.kill(helper, 9)
            self.assertTrue(wait_until(lambda: app.statuses[-1][0] == "waiting", 1))
            self.assertTrue(wait_until(lambda: app.statuses[-1][0] == "ok", 3))
        self.assertNotIn(helper, audio._AppReader.helpers)

    def test_helper_ends_with_a_program_that_was_killed(self):
        self.run_child([str(self.exe), "-I", "-c", "import time; time.sleep(30)"])
        code = ("import sys, time; sys.path[:0] = sys.argv[1:3]; from voicecaptions import audio\n"
                "capture = audio.AudioCapture(sys.argv[3], lambda block: None, lambda state, _:"
                " state == 'ok' and print(*audio._AppReader.helpers, flush=True))\n"
                "capture.start(); time.sleep(30)")
        program = self.run_child([sys.executable, "-I", "-c", code, str(ROOT / "libs"), str(ROOT),
                                  f"app:{self.exe.name}"])
        helper = int(program.stdout.readline())
        self.assertIn(helper, audio._processes())
        program.kill()
        self.assertTrue(wait_until(lambda: helper not in audio._processes(), 2))

    def test_silence_follows_the_clock(self):
        recorders = {name: self.record(name) for name in ("default", f"device:{VIRTUAL}")}
        self.assertTrue(wait_until(lambda: all(r.blocks for r in recorders.values()), 2))
        time.sleep(0.5)
        start, counts = time.monotonic(), {name: r.seconds for name, r in recorders.items()}
        time.sleep(6)
        elapsed = time.monotonic() - start
        for name, recorder in recorders.items():
            got = recorder.seconds - counts[name]
            print(f"    {name}: {got:.3f} s of sound in {elapsed:.3f} s, "
                  f"longest wait {1000 * max(np.diff(recorder.times)):.0f} ms")
            self.assertAlmostEqual(got, elapsed, delta=0.1)

    def test_start_and_stop_many_times(self):
        quiet = self.run_child([str(self.exe), "-I", "-c", "import time; time.sleep(30)"])
        time.sleep(0.3)
        threads, slowest = threading.active_count(), 0.0
        for source_id in (f"device:{VIRTUAL}", f"app:{self.exe.name}", "default"):
            for turn in range(15):
                recorder = Recorder(source_id)
                recorder.capture.start()
                if turn % 3:   # else stop at once, while it is still opening
                    self.assertTrue(wait_until(lambda: recorder.blocks and recorder.statuses, 3))
                    self.assertEqual(recorder.statuses[-1][0], "ok")
                start = time.monotonic()
                recorder.capture.stop()
                slowest = max(slowest, time.monotonic() - start)
                count = len(recorder.blocks)
                time.sleep(0.03)
                self.assertEqual(len(recorder.blocks), count)
        self.assertIsNone(quiet.poll())
        print(f"    45 times, slowest stop {slowest * 1000:.0f} ms")
        self.assertLess(slowest, 1.0)
        self.assertLessEqual(threading.active_count(), threads)
        self.assertFalse(audio._AppReader.helpers)


if __name__ == "__main__":
    unittest.main()
