"""Local spelling corrections and name marks. Nothing here is a hint to the speech AI."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Iterator

MAX_WORDS = 100
MAX_LETTERS = 64


def entry(value: object) -> str:
    """One name or phrase. Do not silently shorten an entry into a different word."""
    if not isinstance(value, str):
        return ""
    text = unicodedata.normalize("NFC", " ".join(value.split()))
    if (len(text) > MAX_LETTERS or not any(c.isalnum() for c in text)
            or any(unicodedata.category(c) in ("Cc", "Cs") or c in "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
                   for c in text)):
        return ""
    return text


def tidy(pairs: dict, names: list) -> tuple[dict[str, str], list[str]]:
    corrections, calls = {}, {}
    for source, target in pairs.items():
        before, after = entry(source), entry(target)
        if before and after:
            corrections[before.casefold()] = (before, after)
        if len(corrections) >= MAX_WORDS:
            break
    for value in names:
        if name := entry(value):
            calls.setdefault(name.casefold(), name)
        if len(calls) >= MAX_WORDS:
            break
    return dict(corrections.values()), list(calls.values())


class _Whole:
    """Literal, longest first. A combining mark is part of its word too."""

    def __init__(self, words: Iterable[str]) -> None:
        self.words = sorted(set(words), key=len, reverse=True)
        choices = "|".join(f"({re.escape(word)})" for word in self.words)
        self.pattern = re.compile(rf"(?<!\w)(?:{choices})(?!\w)", re.IGNORECASE) if choices else None

    def matches(self, text: str) -> Iterator[re.Match]:
        if self.pattern:
            for match in self.pattern.finditer(text):
                if match.end() < len(text) and unicodedata.category(text[match.end()]).startswith("M"):
                    continue
                if match.start() and unicodedata.category(text[match.start() - 1]).startswith("M"):
                    continue
                yield match


class MyWords:
    """Compiled once when the lists change, then shared by the speech and translation workers."""

    def __init__(self, corrections: dict[str, str], names: list[str]) -> None:
        pairs, calls = tidy(corrections, names)
        self._wrong = _Whole(pairs)
        self._right = [pairs[key] for key in self._wrong.words]
        self._calls = _Whole(calls)
        self.protected = _Whole([*self._right, *calls])

    def correct(self, text: str) -> str:
        """One pass, so a replacement can never trigger another one."""
        if not self._right:
            return text
        text = unicodedata.normalize("NFC", text)
        parts, start = [], 0
        for match in self._wrong.matches(text):
            parts.extend((text[start:match.start()], self._right[match.lastindex - 1]))
            start = match.end()
        return "".join([*parts, text[start:]])

    def called(self, text: str) -> bool:
        return any(self._calls.matches(unicodedata.normalize("NFC", text)))
