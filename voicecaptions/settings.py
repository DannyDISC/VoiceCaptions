"""The person's choices, saved in settings.json next to the program."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from . import my_words
from .languages import CAPTION_LANGUAGES, LIVE_CHAT, PHRASES


# The switch and the language of each choice, the first one first. One more needs its
# two fields below and its texts in ui.py.
CAPTION_CHOICES = (("", "caption_language"), ("caption_second", "caption_second_language"))
REPLY_CHOICES = (("reply_translate", "reply_language"), ("reply_second", "reply_second_language"),
                 ("reply_third", "reply_third_language"))


MAX_PHRASES = 12
PHRASE_LETTERS = 144    # one message in VRChat


def tidy_phrases(phrases: list[str]) -> list[str]:
    """Each one in one row, none empty, twice or too long for a message."""
    rows = (" ".join(phrase.split())[:PHRASE_LETTERS].strip() for phrase in phrases)
    return list(dict.fromkeys(filter(None, rows)))[:MAX_PHRASES]


# The caption languages that one press chooses, before the person has chosen others
QUICK_LANGUAGES = ("en", "ja", "ko", "es", "fr", "de", "pt", "ru", "zh")
VR_PLACES = ("face", "left", "right", "room")
VR_LIMITS = {"vr_size": (40, 250), "vr_distance": (50, 400), "vr_height": (-100, 100), "vr_opacity": (30, 100)}


@dataclass
class Settings:
    program_language: str = "auto"   # of the buttons and messages, a code of words.PROGRAM_LANGUAGES or "auto": of Windows

    # Listening
    captions: bool = True          # hear other people. Off: for a person who only speaks or types, saves memory
    source: str = "default"        # a Source.id
    language: str = "auto"         # "auto" or a Whisper code such as "de"
    caption_language: str = "en"  # text after a sentence ends
    caption_second: bool = False  # also show finished lines in a second language
    caption_second_language: str = "en"
    quick_languages: list[str] = field(default_factory=list)  # see quick_choices(); empty until one was changed
    model: str = "best"            # "best" (large-v3) or "fast" (medium)
    live: bool = True              # show words while the person is still talking
    live_translate: bool = False   # translate these words too. Off at first: it is more work for the graphics card
    retry_unclear: bool = True     # one more local check for an otherwise unreadable finished caption
    corrections: dict[str, str] = field(default_factory=dict)
    call_names: list[str] = field(default_factory=list)
    safe_graphics: bool = False    # for graphics drivers that give wrong text or crash
    graphics: str = "vulkan"       # or "rocm" or "cuda", for the translator and the AI voices, see engines.py

    # Sound labels
    sounds: bool = True
    sounds_off: list[str] = field(default_factory=list)  # category keys turned off

    # Caption window
    font_size: int = 26
    on_top: bool = True
    show_language: bool = True
    geometry: list[int] = field(default_factory=list)    # x, y, width, height

    # VRChat chatbox. Everyone near you can read the chatbox.
    vrchat: bool = True              # allow typed messages to be sent
    vrchat_captions: bool = False    # also send other people's translated words
    vrchat_live: bool = False        # also send words while people still talk, see chats_live()
    vrchat_second: bool = False      # with live words: both caption languages (experimental), see chats_both()
    vrchat_sounds: bool = False      # also send sound labels
    vrchat_host: str = "127.0.0.1"
    vrchat_port: int = 9000

    # Typed replies in another language
    reply_translate: bool = False
    reply_language: str = ""         # a code of CAPTION_LANGUAGES; "" = not chosen yet, which counts as off
    reply_second: bool = False       # also show a second language, in brackets
    reply_second_language: str = "en"
    reply_third: bool = False        # and a third one; only together with the second
    reply_third_language: str = ""   # "" = not chosen yet

    # Sentences that one press sends. They are never in the log
    phrases: list[str] = field(default_factory=lambda: list(PHRASES))

    # Speaking instead of typing. The microphone itself is always off when the program starts
    speak: bool = False              # show the microphone button
    speak_send: bool = True          # send each sentence at once; False: put it in the reply box first
    mic: str = "default"             # "default" or "mic:<name>"
    mic_language: str = "auto"       # as `language`, for the person's own voice

    # A computer voice says the typed words, for people who do not read the chatbox
    voice: bool = False
    voice_language: str = "en"       # of the words that the person types, when they are not translated
    voices: list[str] = field(default_factory=list)  # Voice.id, at most one for each language. The others: the first one
    voice_slow: bool = False         # the fast AI voice speaks slower

    # The caption panel in SteamVR
    vr_panel: bool = False
    vr_place: str = "face"           # "face", "left", "right" (the hands) or "room"
    vr_size: int = 100               # percent
    vr_distance: int = 120           # centimetres, not used on a hand
    vr_height: int = 0               # centimetres higher or lower, not used on a hand
    vr_opacity: int = 100            # percent

    # XSOverlay pop-ups
    xs_sounds: bool = True
    xs_captions: bool = False
    xs_trouble: bool = True          # say when captions stopped, and when they work again

    # Send problems to the developer, see problem_log.py. Only after the person said yes
    send_logs: bool = False

    # New versions
    check_updates: bool = True       # look on GitHub once a day, see update_check_due in app.py
    update_checked: int = 0          # time.time() of the last look
    ignored_update: str = ""         # the version that the person does not want, "1.4.0-dev"

    def _languages(self, choices: tuple[tuple[str, str], ...]) -> list[str]:
        """The codes that count, never the same twice. The first switch that is off or has no language ends it."""
        codes: list[str] = []
        for switch, name in choices:
            if switch and not getattr(self, switch) or not getattr(self, name):
                break
            codes.append(getattr(self, name))
        return list(dict.fromkeys(codes))

    def caption_languages(self) -> list[str]:
        return self._languages(CAPTION_CHOICES)

    def quick_choices(self) -> list[str]:
        """The caption languages that one press chooses. Each keeps its place, so that the person finds it again. A new
        one comes first, and the last one that is not in use makes room."""
        used = self.caption_languages()
        codes = list(dict.fromkeys(self.quick_languages or ["en", *self.reply_languages(), *QUICK_LANGUAGES]))
        codes = [code for code in used if code not in codes] + codes
        while len(codes) > len(QUICK_LANGUAGES):
            codes.remove(next(code for code in reversed(codes) if code not in used))
        return codes

    def reply_languages(self) -> list[str]:
        """[] when the person's own words are sent."""
        return self._languages(REPLY_CHOICES) if self.vrchat else []

    def spoken_language(self) -> str:
        """The language of the words that the computer voice says."""
        return (self.reply_languages() or [self.voice_language])[0]

    def replies_translated(self) -> bool:
        return bool(self.reply_languages())

    def live_language(self) -> str:
        """The one language that words are translated to while people talk, "" for none. English needs no translation."""
        languages = self.caption_languages()
        language = languages[0] if languages[0] != "en" else languages[-1]
        return language if self.live and self.live_translate and language != "en" else ""

    def chats_live(self) -> bool:
        """Whether VRChat gets words of people who still talk."""
        return (self.vrchat and self.vrchat_captions and self.vrchat_live and self.captions and self.live
                and self.caption_language in LIVE_CHAT and (self.live_translate or self.caption_language == "en"))

    def chats_both(self) -> bool:
        """Whether VRChat gets the second caption language too. With live words the text above the head changes often, and
        two languages are hard to read then, so that is an extra choice."""
        return self.vrchat_second or not self.chats_live()

    def needs_translator(self, hears: bool | None = None) -> bool:
        """hears: whether captions of other people are made now, if that is not only the choice of the person."""
        hears = self.captions if hears is None else hears
        return hears and self.caption_languages() != ["en"] or self.replies_translated()

    @classmethod
    def load(cls, path: Path) -> "Settings":
        """Read the file. A missing, broken or partly wrong file never stops the program."""
        settings = cls()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return settings
        if not isinstance(data, dict):
            return settings
        for f in fields(cls):
            if f.name not in data:
                continue
            value, default = data[f.name], getattr(settings, f.name)
            if type(value) is not type(default):
                continue
            if isinstance(default, list):
                item = int if f.name == "geometry" else str
                if not all(type(v) is item for v in value):
                    continue
            setattr(settings, f.name, value)
        settings.font_size = min(max(settings.font_size, 14), 72)
        for _, name in CAPTION_CHOICES + REPLY_CHOICES:
            if getattr(settings, name) not in CAPTION_LANGUAGES:
                setattr(settings, name, getattr(cls, name))  # the default
        settings.quick_languages = [code for code in settings.quick_languages if code in CAPTION_LANGUAGES]
        if settings.model not in ("best", "fast"):
            settings.model = "best"
        if settings.graphics not in ("vulkan", "rocm", "cuda"):
            settings.graphics = "vulkan"
        if settings.voice_language not in CAPTION_LANGUAGES:
            settings.voice_language = "en"
        if settings.vr_place not in VR_PLACES:
            settings.vr_place = "face"
        for name, (low, high) in VR_LIMITS.items():
            setattr(settings, name, min(max(getattr(settings, name), low), high))
        settings.phrases = tidy_phrases(settings.phrases)
        settings.corrections, settings.call_names = my_words.tidy(settings.corrections, settings.call_names)
        if len(settings.geometry) not in (0, 4):
            settings.geometry = []
        if not 1 <= settings.vrchat_port <= 65535:
            settings.vrchat_port = 9000
        return settings

    def save(self, path: Path) -> None:
        part = path.with_name(path.name + ".part")
        part.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(part, path)
