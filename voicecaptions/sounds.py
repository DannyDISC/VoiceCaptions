"""Names sounds that are not words: burp, fart, laugh, alarm and so on.

The model is YAMNet (521 AudioSet classes). It looks at about one second of sound
at a time and gives every class a score. The scores are not calibrated: 0.3 can be
sure for one class and noise for another, so every category has its own limits.
"""

from __future__ import annotations

import csv
import ctypes
import logging
import math
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import onnxruntime as ort

from .events import BLOCK, SAMPLE_RATE, SoundEvent

log = logging.getLogger("voicecaptions.sounds")

WINDOW = 15600                    # samples the model needs for one answer (0.975 s)
HOP_BLOCKS = 8                    # look again every 8 blocks
HOP = HOP_BLOCKS * BLOCK          # 0.256 s
HOP_SECONDS = HOP / SAMPLE_RATE

SILENCE = 0.003                   # a window whose loudest sample is below this is skipped
BOOST_TO = 0.5                    # quiet windows are made louder: YAMNet misses quiet sounds
SAME_SOUND = 1.0                  # a look-alike this soon after a sound is the same sound...
LOOK_ALIKE = 3.0                  # ...but only so long, or a phone could hide a fire alarm
MAX_WAITING = 4 * SAMPLE_RATE // BLOCK  # blocks; older ones are dropped if the PC is too busy


@dataclass(frozen=True)
class SoundCategory:
    """A sound the person can turn on or off, and when to believe the model.

    It is announced when three quarters of the last `windows` scores reach
    `threshold`, or at once when a single score reaches `peak`.
    """

    key: str
    label: str
    emoji: str
    group: str                    # "funny" | "people" | "alert" | "other"
    threshold: float
    classes: tuple[str, ...]      # AudioSet names; the highest score counts
    peak: float = 2.0             # 2.0 = a single score is never enough
    windows: int = 2
    family: str = ""              # look-alikes: one real sound gives only the best match
    gap: float = 1.5              # seconds of quiet before the same sound is new again
    repeat: float = math.inf      # seconds after which a sound that goes on is shown again
    loudness: float = 0.0         # loudest sample it needs before quiet windows are boosted


CATEGORIES: tuple[SoundCategory, ...] = (
    # Funny
    SoundCategory("burp", "Burp", "🤭", "funny", 0.25, ("Burping, eructation",), peak=0.5, family="body"),
    SoundCategory("fart", "Fart", "💨", "funny", 0.2, ("Fart",), peak=0.5, family="body"),
    SoundCategory("laugh", "Laugh", "😂", "funny", 0.18,
                  ("Laughter", "Belly laugh", "Giggle", "Snicker", "Chuckle, chortle", "Baby laughter"),
                  peak=0.4, family="voice", gap=2.5),
    SoundCategory("hiccup", "Hiccup", "😳", "funny", 0.35, ("Hiccup",), peak=0.85, family="body"),
    SoundCategory("snore", "Snoring", "😴", "funny", 0.35, ("Snoring",), peak=0.8, family="body", gap=8.0),
    SoundCategory("toilet", "Toilet flush", "🚽", "funny", 0.45, ("Toilet flush",), windows=4, gap=5.0),
    # People
    SoundCategory("cough", "Cough", "😷", "people", 0.35, ("Cough", "Throat clearing"),
                  peak=0.9, family="body", gap=2.5),
    SoundCategory("sneeze", "Sneeze", "🤧", "people", 0.35, ("Sneeze",), peak=0.9, family="body"),
    SoundCategory("crying", "Crying", "😭", "people", 0.4,
                  ("Crying, sobbing", "Baby cry, infant cry", "Whimper"), peak=0.85, family="voice", gap=5.0),
    SoundCategory("scream", "Scream or shout", "😱", "people", 0.4,
                  ("Screaming", "Shout", "Yell", "Bellow", "Whoop", "Children shouting"),
                  peak=0.8, family="voice", gap=2.5),
    SoundCategory("clap", "Clapping or cheering", "👏", "people", 0.4,
                  ("Clapping", "Applause", "Cheering"), peak=0.8, gap=4.0),
    SoundCategory("whistle", "Whistle", "😗", "people", 0.45, ("Whistling", "Whistle"), peak=0.9, family="ring", gap=3.0),
    SoundCategory("singing", "Singing", "🎤", "people", 0.35,
                  ("Singing", "Child singing", "Choir", "Rapping", "Humming"), windows=6, gap=10.0),
    # Alerts. A false alarm is frightening: one score is never enough, ringing needs about a
    # second of proof, and bangs must be loud (a boosted microphone click looks like fireworks).
    SoundCategory("alarm", "Alarm", "⏰", "alert", 0.5,
                  ("Alarm", "Alarm clock", "Smoke detector, smoke alarm", "Fire alarm", "Car alarm"),
                  windows=5, family="ring", gap=6.0, repeat=30.0),
    SoundCategory("siren", "Siren", "🚨", "alert", 0.7,
                  ("Siren", "Civil defense siren", "Police car (siren)", "Ambulance (siren)",
                   "Fire engine, fire truck (siren)"),
                  windows=5, family="ring", gap=6.0, repeat=30.0),
    SoundCategory("phone", "Phone ringing", "📞", "alert", 0.5,
                  ("Telephone bell ringing", "Ringtone", "Telephone"), windows=5, family="ring", gap=6.0, repeat=30.0),
    SoundCategory("doorbell", "Doorbell", "🔔", "alert", 0.6, ("Doorbell", "Ding-dong"),
                  windows=3, family="ring", gap=3.0),
    SoundCategory("knock", "Knock or door", "🚪", "alert", 0.4, ("Knock", "Door", "Slam"), family="bang", gap=3.0, loudness=0.05),
    SoundCategory("gunshot", "Gunshot or explosion", "💥", "alert", 0.4,
                  ("Gunshot, gunfire", "Machine gun", "Fusillade", "Artillery fire", "Explosion", "Fireworks",
                   "Firecracker"), family="bang", gap=4.0, loudness=0.05),
    SoundCategory("glass", "Glass breaking", "🍾", "alert", 0.4, ("Shatter",), family="bang", gap=3.0, loudness=0.05),
    SoundCategory("horn", "Car horn", "🚗", "alert", 0.5,
                  ("Vehicle horn, car horn, honking", "Air horn, truck horn"), windows=3, family="ring", gap=4.0),
    # Other
    SoundCategory("music", "Music", "🎵", "other", 0.5, ("Music",), windows=14, gap=15.0),
    SoundCategory("dog", "Dog", "🐶", "other", 0.4, ("Dog", "Bark", "Bow-wow", "Yip", "Howl"),
                  peak=0.85, family="animal", gap=5.0),
    SoundCategory("cat", "Cat", "🐱", "other", 0.4, ("Cat", "Meow", "Purr", "Caterwaul"),
                  peak=0.85, family="animal", gap=5.0),
    SoundCategory("thunder", "Thunder", "⛈️", "other", 0.5, ("Thunder", "Thunderstorm"),
                  windows=3, family="bang", gap=20.0, loudness=0.05),
)


def load_class_names(model_dir: Path) -> list[str]:
    with open(model_dir / "yamnet_class_map.csv", encoding="utf-8", newline="") as file:
        return [row["display_name"] for row in csv.DictReader(file)]


class _Track:
    """What we remember about one category."""

    def __init__(self, category: SoundCategory) -> None:
        self.hits: deque[bool] = deque([False] * category.windows, maxlen=category.windows)
        self.needed = math.ceil(category.windows * 0.75)
        self.sounding = False
        self.last_heard = -math.inf
        self.last_shown = -math.inf


class SoundJudge:
    """Turns the scores of each window into "this sound just started". No threads, no clock."""

    def __init__(self, class_names: list[str], categories: tuple[SoundCategory, ...] = CATEGORIES) -> None:
        index = {name: i for i, name in enumerate(class_names)}
        self._categories = categories
        self._columns = [np.array([index[name] for name in c.classes]) for c in categories]
        self._tracks = [_Track(c) for c in categories]
        self._family_shown: dict[str, _Track] = {}  # the last one shown of each family
        self._now = 0.0

    def update(self, scores: np.ndarray | None, loudest: float = 1.0) -> list[tuple[SoundCategory, float]]:
        """Take the scores of the next window (None for silence) and its loudest sample before boosting."""
        self._now += HOP_SECONDS
        heard: list[tuple[SoundCategory, float, _Track]] = []
        for category, columns, track in zip(self._categories, self._columns, self._tracks):
            score = 0.0 if scores is None or loudest < category.loudness else float(scores[columns].max())
            if track.sounding and self._now - track.last_heard > category.gap:
                track.sounding = False
            track.hits.append(score >= category.threshold)
            if score >= category.peak or (track.hits[-1] and sum(track.hits) >= track.needed):
                track.last_heard = self._now
                if not track.sounding or self._now - track.last_shown >= category.repeat:
                    heard.append((category, score, track))
            elif track.sounding and score >= category.threshold / 2:
                track.last_heard = self._now  # still going on, only weaker

        shown = []
        for category, score, track in sorted(heard, key=lambda h: h[1], reverse=True):
            other = self._family_shown.get(category.family)
            if (other is not None and other is not track and self._now - other.last_heard < SAME_SOUND
                    and self._now - other.last_shown < LOOK_ALIKE):
                continue  # not marked as sounding, so it is shown later if it goes on
            track.sounding = True
            track.last_shown = self._now
            if category.family:
                self._family_shown[category.family] = track
            shown.append((category, score))
        return shown


class SoundDetector:
    """Listens on its own thread and calls on_sound once for every sound it knows.

    Raises an error at once if the model files are missing or broken.
    """

    def __init__(self, model_dir: Path, on_sound: Callable[[SoundEvent], None],
                 disabled: Iterable[str] = ()) -> None:
        self.disabled: set[str] = set(disabled)
        self._on_sound = on_sound
        self._judge = SoundJudge(load_class_names(model_dir))
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1  # keep the processor free for VRChat
        options.inter_op_num_threads = 1
        self._session = ort.InferenceSession(str(model_dir / "yamnet.onnx"), options,
                                             providers=["CPUExecutionProvider"])
        self._window = np.zeros(WINDOW, np.float32)
        self._blocks: deque[np.ndarray] = deque(maxlen=MAX_WAITING)
        self._wake = threading.Condition()
        self._running = True
        self._thread = threading.Thread(target=self._run, name="sounds", daemon=True)
        self._thread.start()

    def feed(self, block: np.ndarray) -> None:
        """Called from the audio thread. Only stores the block."""
        copy = np.array(block, np.float32)
        with self._wake:
            self._blocks.append(copy)
            if len(self._blocks) >= HOP_BLOCKS:
                self._wake.notify()

    def stop(self) -> None:
        with self._wake:
            self._running = False
            self._wake.notify()
        if threading.current_thread() is not self._thread:
            self._thread.join(2.0)

    def _run(self) -> None:
        _lower_thread_priority()
        while True:
            with self._wake:
                self._wake.wait_for(lambda: not self._running or len(self._blocks) >= HOP_BLOCKS)
                if not self._running:
                    return
                blocks = [self._blocks.popleft() for _ in range(HOP_BLOCKS)]
            try:
                self._listen(np.concatenate(blocks))
            except Exception:
                log.exception("Could not check a piece of sound")

    def _listen(self, new: np.ndarray) -> None:
        # Bad samples would stay in the window and spoil every score for a second.
        new = np.nan_to_num(new, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
        self._window = np.concatenate((self._window[len(new):], new))
        loudest = float(np.abs(self._window).max())
        for category, score in self._judge.update(self._scores(loudest), loudest):
            if not self._running:
                return
            if category.key in self.disabled:
                continue
            event = SoundEvent(category.key, category.label, category.emoji, score, time.time())
            try:
                self._on_sound(event)
            except Exception:
                log.exception("Could not show a sound")

    def _scores(self, loudest: float) -> np.ndarray | None:
        if loudest < SILENCE:
            return None
        window = self._window if loudest >= BOOST_TO else self._window * (BOOST_TO / loudest)
        return self._session.run(["output_0"], {"waveform": window})[0][0]


def _lower_thread_priority() -> None:
    """Let the game go first when the processor is full."""
    if sys.platform != "win32":
        return
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentThread.restype = ctypes.c_void_p
    kernel32.SetThreadPriority.argtypes = (ctypes.c_void_p, ctypes.c_int)
    kernel32.SetThreadPriority(kernel32.GetCurrentThread(), -1)  # THREAD_PRIORITY_BELOW_NORMAL
