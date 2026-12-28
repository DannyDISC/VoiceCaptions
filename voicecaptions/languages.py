"""Caption destinations supported by Hy-MT3. These codes are never passed to Whisper."""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple, TYPE_CHECKING

if TYPE_CHECKING:
    from .events import Voice

CAPTION_LANGUAGES = {
    "en": "English", "zh": "Chinese", "it": "Italian", "km": "Khmer", "de": "German",
    "my": "Burmese", "fr": "French", "vi": "Vietnamese", "fa": "Persian", "pt": "Portuguese",
    "ms": "Malay", "gu": "Gujarati", "es": "Spanish", "id": "Indonesian", "ur": "Urdu",
    "ja": "Japanese", "tl": "Filipino", "te": "Telugu", "tr": "Turkish", "hi": "Hindi",
    "mr": "Marathi", "ru": "Russian", "zh-TR": "Traditional Chinese", "he": "Hebrew",
    "ar": "Arabic", "pl": "Polish", "bn": "Bengali", "ko": "Korean", "cs": "Czech",
    "ta": "Tamil", "th": "Thai", "nl": "Dutch", "uk": "Ukrainian", "bo": "Tibetan",
    "mn": "Traditional Mongolian", "yue": "Cantonese", "kk": "Arabic Kazakh", "ug": "Uyghur",
    "el": "Greek", "cy": "Welsh", "si": "Sinhala", "ro": "Romanian", "ca": "Catalan",
    "pa": "Punjabi", "hu": "Hungarian", "gl": "Galician", "sd": "Sindhi", "bg": "Bulgarian",
    "eu": "Basque", "as": "Assamese", "sr": "Serbian", "af": "Afrikaans", "or": "Odia",
    "hr": "Croatian", "lb": "Luxembourgish", "kn": "Kannada", "sk": "Slovak", "mt": "Maltese",
    "ml": "Malayalam", "sl": "Slovenian", "eo": "Esperanto", "sa": "Sanskrit", "sq": "Albanian",
    "yi": "Yiddish", "lo": "Lao", "mk": "Macedonian", "hy": "Armenian", "jv": "Javanese",
    "be": "Belarusian", "ka": "Georgian", "su": "Sundanese", "lt": "Lithuanian",
    "az": "Azerbaijani", "ceb": "Cebuano", "lv": "Latvian", "uz": "Uzbek", "war": "Waray",
    "et": "Estonian", "ky": "Kyrgyz", "sw": "Swahili", "fi": "Finnish", "tk": "Turkmen",
    "am": "Amharic", "sv": "Swedish", "tg": "Tajik", "so": "Somali", "da": "Danish",
    "tt": "Tatar", "mg": "Malagasy", "nb": "Norwegian", "ba": "Bashkir", "ht": "Haitian Creole",
    "nn": "Norwegian Nynorsk", "ku": "Kurdish", "kk-Cyrl": "Cyrillic Kazakh", "is": "Icelandic",
    "ckb": "Central Kurdish", "mn-Cyrl": "Cyrillic Mongolian", "ga": "Irish", "ps": "Pashto",
    "gd": "Scottish Gaelic", "ne": "Nepali",
}

# Languages that have another name in the speech AI. People mostly write the last two in Cyrillic letters.
_HEARD = {"Tagalog": "tl", "Nynorsk": "nn", "Kazakh": "kk-Cyrl", "Mongolian": "mn-Cyrl"}
_CODES = {name: code for code, name in CAPTION_LANGUAGES.items()} | _HEARD


def code_of(name: str) -> str:
    """The code of a language that the speech AI heard, "German". "" when the translator does not know it."""
    return _CODES.get(name, "")


# The translator writes these in Arabic letters. VRChat shows such letters broken.
ARABIC_LETTERS = frozenset(("ar", "fa", "ur", "ug", "sd", "ps", "ckb", "kk"))

# No live translation: these need about two word parts for each English letter, and "mn" does not work well.
FINISHED_ONLY = frozenset("mn lo km or my".split())

# The languages of the normal Windows voices (Microsoft, "Appendix A: Supported languages and voices").
WINDOWS_LANGUAGES = frozenset(
    "ar bg ca zh zh-TR yue hr cs da nl en fi fr de el he hi hu id it ja ko ms nb pl pt ro ru sk sl es sv ta th tr vi"
    .split())

class AiVoiceInfo(NamedTuple):
    name: str               # in the list of voices
    about: str
    download: str           # shown before the button is pressed
    languages: tuple[str, ...]


# Our tests with the speech AI heard the right words in these languages. The AIs know a few more.
AI_VOICES = {
    "zonos": AiVoiceInfo(
        "fast AI voice", "Natural and fast, 41 languages. Uses 3.6 GB of graphics memory, or only the processor when "
        "there is not enough. Then it needs a few seconds.",
        "2.0 GB · ZONOS3-Mini by Zyphra, from Hugging Face · Apache 2.0",
        tuple("""en fr es de it pt nl el sv da nb fi pl cs sk hu ro bg ru uk tr ar he ka zh ja ko vi id ms th tl hi
        bn ta te mr gu kn pa ur""".split())),
    "vox": AiVoiceInfo(
        "big AI voice", "For graphics cards with 24 GB or more. Natural, 27 languages. Uses 7.8 GB of graphics memory.",
        "3.6 GB · VoxCPM2 by OpenBMB, from Hugging Face · Apache 2.0",
        tuple("""en ar zh da nl fi fr de el he hi id it ja ko ms nb pl pt ru es sw sv tl th tr vi""".split())),
}


class EngineInfo(NamedTuple):
    name: str
    maker: str
    about: str
    download: str           # shown before the button is pressed


# For the translator and the AI voices, see engines.py. Without a choice, "vulkan" does the work.
GRAPHICS_ENGINES = {
    "rocm": EngineInfo(
        "ROCm", "AMD", "For AMD Radeon RX 5000 or newer. On our RX 7900 XT, the AI voices needed about half the time. "
        "The translator was as fast as with Vulkan.",
        "446 MB to download, 2.1 GB on the disk · llama.cpp with AMD ROCm 10, from GitHub · MIT and NCSA"),
    "cuda": EngineInfo(
        "CUDA", "NVIDIA", "For NVIDIA GeForce GTX 16, RTX 20 or newer, with a new driver. We could not test it yet. "
        "Please tell us how it works.",
        "656 MB to download, 0.8 GB on the disk · llama.cpp with NVIDIA CUDA 13.5, from GitHub · MIT, and the "
        "licence of NVIDIA CUDA"),
}

_TAGS = {"zh": ("zh-CN", "zh-SG"), "zh-TR": ("zh-TW", "zh-CN"), "yue": ("zh-HK",)}   # the others are the same


def voices_for(code: str, voices: Sequence[Voice]) -> list[Voice]:
    """The voices that speak this language of CAPTION_LANGUAGES. A wrong voice says nonsense, so there is no other."""
    return [voice for tag in _TAGS.get(code, (code,)) for voice in voices
            if f"{voice.language}-".lower().startswith(f"{tag}-".lower())]


def choose(code: str, voices: Sequence[Voice], chosen: Sequence[str]) -> Voice | None:
    """The voice that was chosen last, else the first one."""
    fitting = voices_for(code, voices)
    mine = [voice for voice in fitting if voice.id in chosen]
    return max(mine, key=lambda voice: chosen.index(voice.id)) if mine else fitting[0] if fitting else None
