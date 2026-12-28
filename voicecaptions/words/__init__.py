"""The language of the program itself: its buttons, settings and messages.

The texts are English everywhere in the code, also in the log. Only the window and the VR panel ask tr() for the same
text in the language of the person. A text that has no translation stays English. Words of people are never looked up:
see Raw.

A translation is a line in <code>.json: {"English": "the same in that language"}. A part in braces can be anything:
{language} and {languages} are translated too, {n} is a number, {any} stays as it is, and {text} is looked up again.
"""

from __future__ import annotations

import ctypes
import json
import logging
import re
from functools import lru_cache
from pathlib import Path

from ..languages import CAPTION_LANGUAGES

log = logging.getLogger("voicecaptions.words")

# Their own names, so that everybody finds the own one.
PROGRAM_LANGUAGES = {
    "en": "English", "de": "Deutsch", "es": "Español", "fr": "Français", "pt": "Português (Brasil)", "ru": "Русский",
    "ja": "日本語", "ko": "한국어", "zh": "简体中文",
}
# Fonts for letters that Segoe UI does not have. Without the right one, Chinese and Japanese signs look wrong.
FONTS = {"ja": ["Yu Gothic UI"], "ko": ["Malgun Gothic"], "zh": ["Microsoft YaHei UI"]}

# Languages with another code in Windows, or that only the speech AI has
_IN_WINDOWS = {"zh-TR": "zh_Hant", "kk": "kk_Arab", "kk-Cyrl": "kk_Cyrl", "mn": "mn_Mong", "mn-Cyrl": "mn_Cyrl", "tl": "fil"}
_ONLY_HEARD = {
    "Bosnian": "bs", "Breton": "br", "Faroese": "fo", "Hausa": "ha", "Hawaiian": "haw", "Kazakh": "kk", "Latin": "la",
    "Lingala": "ln", "Maori": "mi", "Mongolian": "mn", "Nynorsk": "nn", "Occitan": "oc", "Shona": "sn", "Tagalog": "tl",
    "Yoruba": "yo",
}
_NAMES = {name: _IN_WINDOWS.get(code, code) for code, name in CAPTION_LANGUAGES.items()} | _ONLY_HEARD

# Between the last two names of a list of languages
_AND = {"de": " und ", "es": " y ", "fr": " et ", "ja": "と", "ko": ", ", "pt": " e ", "ru": " и ", "zh": "和"}

_PLACES = {"language": "|".join(sorted(map(re.escape, _NAMES), key=len, reverse=True)), "n": r"\d[\d.,]*", "text": ".+?",
           "any": r"(?:(?![.!?…]\s|  ·  )[^\n])+?"}    # not more than one sentence
_PLACES["languages"] = rf"(?:{_PLACES['language']})(?:(?: \+ |, | and )(?:{_PLACES['language']}))*"
_PLACE = re.compile(r"\{(language|languages|n|any|text)(\d?)\}")
_OWN = re.compile(r"\u2068[^\u2069]*\u2069")
# Where a longer text can be cut: between sentences, rows, and the parts of a row
_CUTS = re.compile(r"(\n+|  ·  |  |(?<=[.!?:…]) |, )")


class Raw(str):
    """Words of a person, a name or a number. They are shown as they are."""


def own(text: str) -> str:
    """Such words inside a longer text: the marks around them say that they stay as they are."""
    return f"\u2068{text}\u2069"


class _Language:
    def __init__(self, code: str) -> None:
        self.code = code
        self.exact: dict[str, str] = {}
        self.shapes: list[tuple[re.Pattern, list[str], str]] = []
        if code == "en":
            return
        try:
            words = json.loads((Path(__file__).parent / f"{code}.json").read_text("utf-8"))
        except (OSError, ValueError):
            log.exception("the texts of the program are missing for %s", code)
            return
        shapes = []
        for english, text in words.items():
            if not _PLACE.search(english):
                self.exact[english] = text
                continue
            pieces = _PLACE.split(english)      # text, kind, number, text, ...
            pattern = "".join(f"({_PLACES[piece]})" if index % 3 == 1 else "" if index % 3 == 2 else re.escape(piece)
                              for index, piece in enumerate(pieces))
            letters = sum(map(len, pieces[::3]))
            shapes.append((letters, re.compile(pattern, re.S), [kind + number for kind, number in _PLACE.findall(english)],
                           text))
        # The one with the most letters of its own fits best.
        self.shapes = [shape[1:] for shape in sorted(shapes, key=lambda shape: -shape[0])]


_now = _Language("en")


def windows_language() -> str:
    """The code of the language of Windows, when the program has it, else "en"."""
    try:
        name = ctypes.create_unicode_buffer(85)
        number = ctypes.windll.kernel32.GetUserDefaultUILanguage()
        ctypes.windll.kernel32.LCIDToLocaleName(number, name, len(name), 0)
        parts = name.value.split("-")
    except (OSError, AttributeError):
        return "en"
    if parts[0] == "zh" and {"TW", "HK", "MO", "Hant"} & set(parts):
        return "en"     # other signs than ours
    return parts[0] if parts[0] in PROGRAM_LANGUAGES else "en"


def choose(code: str) -> bool:
    """Use this language from now on, "auto" for the one of Windows. True when it is another one than before."""
    global _now
    code = windows_language() if code == "auto" or code not in PROGRAM_LANGUAGES else code
    if code == _now.code:
        return False
    _now = _Language(code)
    _look_up.cache_clear()
    return True


def current() -> str:
    return _now.code


def tr(text: str) -> str:
    """The same text in the language of the program."""
    if _now.code == "en" or not text or isinstance(text, Raw):
        return text
    return _look_up(text)


def language_name(name: str) -> str:
    """"German" in the language of the program, as it stands in a sentence."""
    code = _NAMES.get(name)
    return (code and _now.code != "en" and _windows_name(code, _now.code)) or name


@lru_cache(4096)
def _windows_name(code: str, shown_in: str) -> str:
    try:
        ask = ctypes.WinDLL("icu").uloc_getDisplayName
        ask.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_wchar_p, ctypes.c_int32, ctypes.POINTER(ctypes.c_int)]
        ask.restype = ctypes.c_int32
        name, error = ctypes.create_unicode_buffer(120), ctypes.c_int(0)
        ask(code.encode(), shown_in.encode(), name, len(name), ctypes.byref(error))
    except (OSError, AttributeError):
        return ""
    return name.value if error.value <= 0 and name.value.casefold() != code.casefold() else ""


@lru_cache(8192)
def _look_up(text: str) -> str:
    # A sign stands for the words of people meanwhile, so that nothing in them is cut or looked up.
    kept = dict(zip(map(chr, range(0xF0000, 0xF0000 + 64)), _OWN.findall(text)))
    signs = iter(kept)
    text = _OWN.sub(lambda words: next(signs, words[0]), text)
    result = "".join(piece if found is None else found for piece, found in _pieces(text))
    return re.sub("[\U000F0000-\U000F003F]", lambda sign: kept.get(sign[0], sign[0]), result) if kept else result


def untranslated(text: str) -> list[str]:
    """The parts of a text that stay English, for the tests."""
    return [piece for piece, found in _pieces(_OWN.sub("\U000F0000", text)) if found is None]


def _pieces(text: str) -> list[tuple[str, str | None]]:
    """The text in parts that stand in the file, as long as possible, each with its translation or None."""
    if (whole := _one(text)) is not None:
        return [(text, whole)]
    parts = _CUTS.split(text)   # words, cut, words, cut, ...
    result: list[tuple[str, str | None]] = []
    start = 0
    while start < len(parts):
        for end in range(len(parts), start, -2):
            piece = "".join(parts[start:end])
            found = _one(piece)
            if found is not None or end == start + 1:
                break
        result.append((piece, found))
        result += [(cut, cut) for cut in parts[end:end + 1]]
        start = end + 1
    return result


def _one(text: str) -> str | None:
    """The translation of a text that stands in the file, or None."""
    if not text.strip() or not any(map(str.isalpha, text)):
        return text
    if text in _now.exact:
        return _now.exact[text]
    if text in _NAMES:
        name = language_name(text)
        return name[:1].upper() + name[1:]
    for pattern, kinds, translation in _now.shapes:
        if found := pattern.fullmatch(text):
            words = {kind: _fill(kind, part) for kind, part in zip(kinds, found.groups())}
            result = re.sub(r"\{(\w+)\}", lambda place: words.get(place[1], place[0]), translation)
            if any(kind.startswith("language") for kind in kinds):
                if translation.startswith("{language"):
                    result = result[:1].upper() + result[1:]
                if _now.code == "es":       # "francés e inglés"
                    result = re.sub(r" y (?=h?i(?!e))", " e ", result)
            return result
    return None


def _fill(kind: str, words: str) -> str:
    if kind.startswith("language"):
        parts = re.split(r"( \+ |, | and )", words)
        return "".join(language_name(part) if index % 2 == 0 else _AND.get(_now.code, part) if part == " and " else part
                       for index, part in enumerate(parts))
    return _look_up(words) if kind.startswith("text") else words
