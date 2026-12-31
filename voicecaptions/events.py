"""Small data types that the parts of the program pass to each other."""

from __future__ import annotations

from dataclasses import dataclass

SAMPLE_RATE = 16000
BLOCK = 512  # samples in one audio block: 32 ms

UNSURE = " (?)"                      # words that may well be wrong
UNCLEAR = "(speech not clear)"       # someone spoke, but there is no usable text
MISSED = "(some words were missed)"  # speech that could not be translated at all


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
    second: str = ""       # the same words in the second caption language. It can come later, with the same id
    second_note: str = ""  # what stands in its place: "…" while it comes, or that it did not work
    tail: int = 0          # how many letters at the end of `text` are so new that they can still change
    original: str = ""     # English before corrections and translation, for "Fix a word" in the window
    called: bool = False   # highlight this sentence locally, never part of the shared words
    recovered: bool = False  # an extra try on unclear speech. Only for the person reading the captions


@dataclass(frozen=True)
class SoundEvent:
    """A sound that is not speech, such as a burp."""

    key: str      # "burp"
    label: str    # "Burp"
    emoji: str
    score: float  # 0..1
    time: float   # time.time()


@dataclass(frozen=True)
class Reply:
    """What happened to words that the person typed. The same id comes again when there is more news."""

    id: int
    typed: str
    sent: str = ""          # the words that went to VRChat, in the first language; "" while the translator works
    language: str = ""      # English name of the language of `sent`; "" when it is the person's own words
    failed: bool = False    # the first language did not work, so the person's own words were sent in its place
    more: tuple[str, ...] = ()     # the same words in the other languages. VRChat got them in brackets
    missing: tuple[str, ...] = ()  # English names of the other languages that did not work
    delivered: bool = True  # False: VRChat was not listening
    parts: int = 1          # how many chatbox messages
    unsent: int = 0         # how many of them did not leave, because VRChat was turned off
    meaning: str = ""       # `sent`, translated back. It comes last
    waits: bool = False     # needs no translation, but the message before it is not sent yet


@dataclass(frozen=True)
class Voice:
    """A computer voice of Windows, or one of an AI for one language."""

    id: str
    name: str      # "Hazel"
    language: str  # "en-GB"
    woman: bool
    ai: str = ""   # "fast AI voice"; "" for Windows


@dataclass(frozen=True)
class VoiceState:
    """What the computer voice can use now."""

    state: str = "off"                # "off", "ok" or "error"
    voices: tuple[Voice, ...] = ()
    microphone: str = ""              # the one to choose in VRChat; "" when there is no virtual microphone
    problem: str = ""
    ai: str = ""                      # what the chosen AI voice does now, a sentence for the person


@dataclass(frozen=True)
class FoundVoice:
    """A voice that somebody put on Hugging Face, see found_voice.py."""

    id: str                           # "hf:owner/name", also its Voice.id
    revision: str
    title: str                        # "Male podcast"
    code: str                         # its language, as in CAPTION_LANGUAGES
    script: str                       # "cyrillic", "" when it is not named
    licence: str                      # "CC BY-NC 4.0". NC: not for earning money
    size: int                         # bytes
    sha256: str
    downloads: int


@dataclass(frozen=True)
class FoundVoices:
    """The voices of other people: those on this PC, and what the last search found."""

    here: tuple[FoundVoice, ...] = ()
    found: tuple[FoundVoice, ...] = ()
    state: str = ""                   # "", "looking", "ready" or "error"
    message: str = ""


@dataclass(frozen=True)
class AiVoiceState:
    """The files of one AI voice, see AI_VOICES in languages.py."""

    key: str                          # "zonos", "vox" or FoundVoice.id
    state: str = "missing"            # "missing", "downloading", "ready" or "error"
    message: str = ""


@dataclass(frozen=True)
class LogNews:
    """How it is with the problem log that can go to the developer, see problem_log.py."""

    possible: bool       # this version can send
    state: str           # a sentence for the person
    sent: int = 0        # logs on the server that this PC can delete
    text: str = ""       # what is sent
    deleting: bool = False


@dataclass(frozen=True)
class Spoken:
    """What happened to the computer voice of a typed reply. The number is the one of the reply, 0 for a test."""

    id: int
    state: str     # "speaking", "done" or "problem"
    text: str      # a sentence for the person
