"""Small data types that the parts of the program pass to each other."""

from __future__ import annotations

from dataclasses import dataclass

SAMPLE_RATE = 16000
BLOCK = 512  # samples in one audio block: 32 ms


@dataclass(frozen=True)
class Source:
    """Something we can listen to."""

    id: str    # "default", "device:<name>" or "app:<exe name>"
    name: str  # what the person sees
    kind: str  # "default", "device" or "app"


@dataclass(frozen=True)
class Caption:
    """One spoken sentence. The language tag always describes the voice.

    While someone is still talking, the same id is sent again and again with
    final=False and a better text. The last one has final=True. If it turned out
    not to be speech, the last one has final=True and an empty text, which means
    "remove this line".
    """

    id: int
    text: str
    language: str   # English name of the spoken language, "German"; "" if unknown
    final: bool
    started: float  # time.time() when the person started to speak
    seconds: float  # length of the speech
    delay: float    # seconds from the end of the speech to this text being ready


@dataclass(frozen=True)
class SoundEvent:
    """A sound that is not speech, such as a burp."""

    key: str      # "burp"
    label: str    # "Burp"
    emoji: str
    score: float  # 0..1
    time: float   # time.time()
