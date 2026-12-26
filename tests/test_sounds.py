"""Rules are tested with made-up scores, the model with computed sounds and Windows' own sound files.

For the tests with recordings of people, set VOICECAPTIONS_TEST_CLIPS to a folder with
16 kHz mono 16-bit files such as burp_2.wav, fart_3.wav and de_de_1581.wav.
Nothing is played: the sound goes straight into the detector.
"""

import logging
import os
import sys
import threading
import time
import unittest
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "libs"), str(ROOT)]

import numpy as np

from voicecaptions import sounds
from voicecaptions.events import BLOCK, SAMPLE_RATE, SoundEvent
from voicecaptions.sounds import CATEGORIES, HOP_SECONDS, SoundDetector, SoundJudge, load_class_names

MODELS = ROOT / "models"
CLIPS = Path(os.environ.get("VOICECAPTIONS_TEST_CLIPS", "no clips"))
MEDIA = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Media"
NAMES = load_class_names(MODELS)


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(seconds * SAMPLE_RATE), np.float32)


def smoke_alarm(seconds: float) -> np.ndarray:
    t = np.arange(int(seconds * SAMPLE_RATE)) / SAMPLE_RATE
    return (0.2 * np.sin(2 * np.pi * 3100 * t) * (t % 1 < 0.5)).astype(np.float32)


def read_wav(path: Path) -> np.ndarray:
    """Any 16-bit file as 16 kHz mono."""
    with wave.open(str(path)) as file:
        data = np.frombuffer(file.readframes(file.getnframes()), "<i2").reshape(-1, file.getnchannels())
        rate = file.getframerate()
    audio = data.mean(1) / 32768
    size = round(len(audio) * SAMPLE_RATE / rate)
    spectrum = np.fft.rfft(audio)
    if size < len(audio):
        spectrum = spectrum[:size // 2 + 1]
    return (np.fft.irfft(spectrum, size) * size / len(audio)).astype(np.float32)


def listen(*pieces: np.ndarray, disabled=(), on_sound=None) -> list[SoundEvent]:
    """Send the sound through a real detector, faster than real time but without losing any."""
    events: list[SoundEvent] = []
    detector = SoundDetector(MODELS, on_sound or events.append, disabled)
    audio = np.concatenate([silence(1), *pieces, silence(1.5)])
    try:
        for i in range(0, len(audio) - BLOCK + 1, BLOCK):
            detector.feed(audio[i:i + BLOCK])
            while len(detector._blocks) > 40:
                time.sleep(0.001)
        while len(detector._blocks) >= sounds.HOP_BLOCKS:
            time.sleep(0.001)
        time.sleep(0.05)
    finally:
        detector.stop()
    return events


def keys(events: list[SoundEvent]) -> list[str]:
    return [e.key for e in events]


class Categories(unittest.TestCase):
    def test_complete_and_unique(self):
        self.assertEqual(len({c.key for c in CATEGORIES}), len(CATEGORIES))
        self.assertEqual(len({c.emoji for c in CATEGORIES}), len(CATEGORIES))
        for c in CATEGORIES:
            self.assertIn(c.group, ("funny", "people", "alert", "other"))
            self.assertTrue(c.label and c.emoji)
            self.assertTrue(set(c.classes) <= set(NAMES), f"{c.key} has a class that YAMNet does not know")
            self.assertTrue(0 < c.threshold < 1)

    def test_alerts_never_trust_a_single_score(self):
        for c in CATEGORIES:
            if c.group == "alert":
                self.assertGreater(c.peak, 1)
                self.assertGreaterEqual(c.windows, 2)


class Judge(unittest.TestCase):
    def setUp(self):
        self.judge = SoundJudge(NAMES)

    def play(self, *steps: tuple[float, dict]) -> list[tuple[float, str]]:
        """Each step is (seconds, {class name: score})."""
        shown, now = [], 0.0
        for seconds, scores in steps:
            row = np.zeros(len(NAMES), np.float32)
            for name, score in scores.items():
                row[NAMES.index(name)] = score
            for _ in range(round(seconds / HOP_SECONDS)):
                now += HOP_SECONDS
                shown += [(round(now, 1), c.key) for c, _ in self.judge.update(row)]
        return shown

    def names(self, *steps):
        return [key for _, key in self.play(*steps)]

    def test_one_long_sound_is_one_event(self):
        self.assertEqual(self.names((10, {"Laughter": 0.8})), ["laugh"])
        self.assertEqual(self.names((600, {"Music": 0.9})), ["music"])

    def test_two_sounds_are_two_events(self):
        burp = (0.8, {"Burping, eructation": 0.9})
        self.assertEqual(self.names(burp, (3, {}), burp, (3, {})), ["burp", "burp"])
        self.assertEqual(self.names(burp, (0.5, {}), burp), ["burp"], "too close: the same sound")

    def test_music_with_short_pauses_is_not_repeated(self):
        self.assertEqual(self.names(*[(8, {"Music": 0.9}), (5, {})] * 10), ["music"])
        self.assertEqual(self.names((30, {}), (8, {"Music": 0.9})), ["music"])

    def test_short_chime_is_not_music(self):
        self.assertEqual(self.names((2, {"Music": 0.99})), [])

    def test_an_alarm_that_goes_on_is_shown_again(self):
        times = [t for t, key in self.play((70, {"Alarm": 0.9}))]
        self.assertEqual(len(times), 3)
        self.assertAlmostEqual(times[1] - times[0], 30, delta=0.6)

    def test_one_or_two_high_scores_are_no_alert(self):
        one = (HOP_SECONDS, {"Siren": 1.0, "Alarm": 1.0, "Gunshot, gunfire": 1.0, "Knock": 1.0})
        self.assertEqual(self.names(one, (5, {})), [])
        self.assertEqual(self.names((2 * HOP_SECONDS, {"Siren": 1.0, "Alarm": 1.0}), (5, {})), [])

    def test_look_alikes_give_the_best_match(self):
        self.assertEqual(self.names((1, {"Cough": 0.95, "Sneeze": 0.92, "Burping, eructation": 0.5})), ["cough"])
        self.assertEqual(self.names((3, {}), (1, {"Fart": 0.9, "Laughter": 0.9})), ["fart", "laugh"])

    def test_the_end_of_a_sound_is_no_new_sound(self):
        self.assertEqual(self.names((1.6, {"Ringtone": 0.9}), (0.6, {"Whistling": 0.95})), ["phone"])

    def test_a_ringing_phone_cannot_hide_a_fire_alarm(self):
        shown = self.play((2, {"Ringtone": 0.9}), (8, {"Ringtone": 0.9, "Fire alarm": 0.95}))
        self.assertEqual([key for _, key in shown], ["phone", "alarm"])
        self.assertLess(shown[1][0], 5)

    def test_quiet_click_is_no_gunshot(self):
        row = np.zeros(len(NAMES), np.float32)
        row[NAMES.index("Explosion")] = 0.95
        self.assertEqual([self.judge.update(row, 0.03) for _ in range(8)], [[]] * 8)
        self.assertTrue(any(self.judge.update(row, 0.3) for _ in range(8)))


class Model(unittest.TestCase):
    def test_smoke_alarm_loud_and_quiet(self):
        for volume in (1, 0.1):
            events = listen(smoke_alarm(6) * volume)
            self.assertEqual(keys(events), ["alarm"])
            self.assertAlmostEqual(events[0].time, time.time(), delta=30)
            self.assertTrue(0 < events[0].score <= 1)
            self.assertEqual((events[0].label, events[0].emoji), ("Alarm", "⏰"))

    def test_nothing_in_silence_or_noise(self):
        noise = np.random.default_rng(0).normal(0, 0.05, 20 * SAMPLE_RATE).astype(np.float32)
        self.assertEqual(listen(silence(5), noise, noise * 0.05), [])

    def test_silence_does_not_use_the_model(self):
        detector = SoundDetector(MODELS, lambda e: None)
        try:
            detector._session = None  # any use would raise and be logged
            with self.assertNoLogs("voicecaptions.sounds", logging.ERROR):
                for _ in range(40):
                    detector.feed(np.zeros(BLOCK, np.float32))
                time.sleep(0.1)
        finally:
            detector.stop()

    @unittest.skipUnless((MEDIA / "Windows Ringin.wav").exists(), "no Windows sound files")
    def test_windows_phone_ring(self):
        self.assertEqual(keys(listen(read_wav(MEDIA / "Windows Ringin.wav"))), ["phone"])


class Detector(unittest.TestCase):
    def test_disabled_can_change_while_running(self):
        self.assertEqual(listen(smoke_alarm(5), disabled=["alarm"]), [])
        events = []
        detector = SoundDetector(MODELS, events.append, ["alarm"])
        try:
            detector.disabled = set()
            for i in range(0, 80000 - BLOCK, BLOCK):
                detector.feed(smoke_alarm(5)[i:i + BLOCK])
                time.sleep(0.001)
            time.sleep(0.2)
        finally:
            detector.stop()
        self.assertEqual(keys(events), ["alarm"])

    def test_bad_samples_and_failing_callback_do_not_stop_it(self):
        seen = []

        def broken(event):
            seen.append(event.key)
            raise RuntimeError("broken window")
        bad = np.full(BLOCK * 8, np.nan, np.float32)
        bad[::2] = np.inf
        with self.assertLogs("voicecaptions.sounds", logging.ERROR):
            listen(bad, smoke_alarm(4), silence(8), smoke_alarm(4), on_sound=broken)
        self.assertEqual(seen, ["alarm", "alarm"])

    def test_feed_is_quick_and_the_block_is_copied(self):
        detector = SoundDetector(MODELS, lambda e: None)
        try:
            block, slowest = np.zeros(BLOCK, np.float32), 0.0
            for i in range(2000):
                block[:] = np.sin(np.arange(BLOCK) * 0.1 + i) * 0.5
                start = time.perf_counter()
                detector.feed(block)
                slowest = max(slowest, time.perf_counter() - start)
            self.assertLess(slowest, 0.02)
            self.assertLessEqual(len(detector._blocks), sounds.MAX_WAITING)
            detector.feed(block)
            self.assertIsNot(detector._blocks[-1], block)
        finally:
            detector.stop()

    def test_stop_is_quick_and_final(self):
        events, inside = [], threading.Event()
        detector = SoundDetector(MODELS, lambda e: (events.append(e), inside.set()))
        for i in range(0, 48000 - BLOCK, BLOCK):
            detector.feed(smoke_alarm(3)[i:i + BLOCK])
        start = time.monotonic()
        detector.stop()
        self.assertLess(time.monotonic() - start, 0.5)
        self.assertFalse(detector._thread.is_alive())
        count = len(events)
        for i in range(0, 48000 - BLOCK, BLOCK):
            detector.feed(smoke_alarm(3)[i:i + BLOCK])
        time.sleep(0.1)
        self.assertEqual(len(events), count)

    def test_missing_model_is_an_error_at_once(self):
        with self.assertRaises(OSError):
            SoundDetector(ROOT / "nowhere", lambda e: None)


@unittest.skipUnless(CLIPS.is_dir(), "VOICECAPTIONS_TEST_CLIPS is not set")
class Recordings(unittest.TestCase):
    def heard(self, name: str, volume: float = 1.0) -> list[str]:
        return keys(listen(read_wav(CLIPS / f"{name}.wav") * volume))

    def test_funny_sounds_at_three_volumes(self):
        for name, key in (("burp_2", "burp"), ("burp_3", "burp"), ("fart_1", "fart"), ("fart_3", "fart"),
                          ("cough_1", "cough"), ("laugh_1", "laugh")):
            for volume in (1, 0.1, 0.02):
                with self.subTest(name=name, volume=volume):
                    self.assertEqual(self.heard(name, volume), [key])

    def test_speech_gives_no_events(self):
        for path in sorted(CLIPS.glob("??_??_*.wav")):
            for volume in (1, 0.1):
                with self.subTest(name=path.stem, volume=volume):
                    self.assertEqual(self.heard(path.stem, volume), [])


if __name__ == "__main__":
    unittest.main()
