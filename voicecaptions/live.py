"""Live translation: the words of someone who still talks, in the caption language.

It decides when to ask the translator, which words may change, and when the graphics card needs a rest.
It has no thread and no window.
"""

from __future__ import annotations

import re
import threading
import time
import unicodedata
from collections.abc import Callable
from dataclasses import replace
from functools import partial

from .events import Caption
from .languages import FINISHED_ONLY

# In these languages the verb comes last, so a longer sentence changes many words.
_VERB_LAST = frozenset("ko ja tr hi ur fa bn ta te kn ml mr gu pa ne si or as my bo az uz kk kk-Cyrl ky tk tt ug ba ku "
                       "ckb ps sd am mn mn-Cyrl eu hy ka tg so sa".split())
_PACE = 1.8       # seconds between two changes of shown words in such a language

_REST = 4.0       # after an answer the translator rests this many times as long: the game needs the graphics card too
_SLOW = 0.8       # seconds for one answer. Above this the graphics card is too busy for live words
_PAUSES = (20.0, 40.0, 80.0, 120.0)  # seconds, longer each time
_LATE = 1.5       # seconds that the speech AI may be behind
_STILL = 2.0      # seconds: when no translation comes for so long, the newest English words are shown

_NO_SPACES = "\u0e00-\u0fff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff"
_UNIT = re.compile(rf"[{_NO_SPACES}]\s*|[^\s{_NO_SPACES}]+\s*")
_ENDS = " .,;。、…،-"  # a sentence that goes on has no end yet


def _is_accent(letter: str) -> bool:
    return unicodedata.category(letter)[0] == "M"


def units(text: str) -> list[str]:
    """The words, or the single letters of a language that has no spaces."""
    found: list[str] = []
    for piece in _UNIT.findall(text.strip()):
        if found and _is_accent(piece[0]) and not found[-1][-1].isspace():
            found[-1] += piece  # it belongs to the letter before it
        else:
            found.append(piece)
    return found


def common(first: list[str], second: list[str]) -> int:
    """How many units at the start are the same, without a look at capitals and marks."""
    def plain(unit: str) -> str:
        return "".join(c for c in unit.casefold() if c.isalnum() or _is_accent(c)) or unit.strip()

    count = 0
    for a, b in zip(first, second):
        if plain(a) != plain(b):
            break
        count += 1
    return count


class Steady:
    """Keeps the text calm: words that came twice stay in their place, the others may still change."""

    def __init__(self, pace: float = 0.0) -> None:
        self._shown: list[str] = []
        self._sure = 0                  # so many units came twice
        self._last: list[str] = []
        self._odd = False               # the last answer wanted to change words that came twice
        self._pace, self._changed = pace, float("-inf")

    def offer(self, text: str, now: float) -> bool:
        """A new translation of the whole sentence so far. True when the shown text changes."""
        new = units(text)
        if not new:
            return False
        last, self._last = self._last, new
        same = common(self._shown, new)
        if same < self._sure:
            if not self._odd:
                self._odd = True        # once: perhaps only a strange answer
                return False
            sure = common(last, new)
        else:
            if same < len(self._shown) and now - self._changed < self._pace:
                return False
            sure = max(self._sure, common(last, new))
        self._odd = False
        if new == self._shown and sure == self._sure:
            return False
        if same < len(self._shown) or not self._shown:
            self._changed = now
        self._shown, self._sure = new, sure
        return True

    @property
    def text(self) -> str:
        return "".join(self._shown).rstrip(_ENDS)

    @property
    def sure(self) -> str:
        """The words that came twice."""
        return self.text[:len(self.text) - self.tail].rstrip(_ENDS)

    @property
    def tail(self) -> int:
        """How many letters at the end of `text` can still change."""
        return max(0, len(self.text) - len("".join(self._shown[:self._sure]).rstrip()))


class Load:
    """Whether the graphics card has time for live words. Each new pause is longer."""

    def __init__(self) -> None:
        self.paused = False             # what the person is told. It ends after three good answers
        self._until = float("-inf")
        self._pauses = self._good = 0

    def answered(self, seconds: float, now: float) -> bool:
        """An answer needs about so long now. True when a pause begins."""
        if seconds > _SLOW:
            self._until = now + _PAUSES[min(self._pauses, len(_PAUSES) - 1)]
            self._pauses += 1
            self._good = 0
            self.paused = True
            return True
        self._good += 1
        if self._good >= 3:
            self.paused = False
        if self._good >= 60:
            self._pauses = 0
        return False

    def allows(self, now: float) -> bool:
        return now >= self._until


class _Sentence:
    """What is known about the sentence that is spoken now. No repr: its words must never reach the log."""

    def __init__(self, caption: Caption, language: str, english: bool, under: bool, now: float) -> None:
        self.id, self.started, self.language = caption.id, caption.started, language
        self.english = english          # the English words stand under their translation
        self.under = under              # or the translation stands under the English words
        self.caption = caption          # the newest English words
        self.steady = Steady(_PACE if language in _VERB_LAST else 0.0)
        self.asked = self.answered = 0  # numbers of the requests
        self.translated = False         # the window shows translated words
        self.changed = now              # when the last translation came, or the window got English words
        self.answers: dict[str, str] = {}  # the last two: English words and their translation


class SureWords:
    """The words that came twice in the English lines of someone who still talks."""

    def __init__(self) -> None:
        self._id, self._steady = 0, Steady()
        self._now = (0, "")             # the sentence and its sure words, for other threads

    def heard(self, id: int, text: str) -> str:
        if id != self._id:
            self._id, self._steady = id, Steady()
        self._steady.offer(text, 0.0)
        self._now = id, self._steady.sure
        return self._now[1]

    def of(self, id: int) -> str:
        now = self._now
        return now[1] if now[0] == id else ""


class LiveTranslation:
    """Knows the sentence that is spoken now. While its lock is held, nothing waits and nobody is called."""

    def __init__(self, show: Callable[[Caption], None], tell: Callable[[bool], None],
                 clean: Callable[[str, str], str] = lambda source, result: result,
                 clock: Callable[[], float] = time.monotonic,
                 share: Callable[[Caption, str, str], None] = lambda caption, words, language: None) -> None:
        """`show` gets the words for the window, `tell` whether live translation pauses, `clean` takes away
        what only a finished line needs. `share` gets the translated words that came twice and their language."""
        self._share = share
        self._show, self._tell, self._clean, self._clock = show, tell, clean, clock
        self._lock = threading.Lock()
        self._sentence: _Sentence | None = None
        self._next = float("-inf")      # the earliest moment for the next request
        self._load = Load()

    def heard(self, caption: Caption, text: str, language: str, translator, english: bool = False,
              under: bool = False) -> bool:
        """Newer English words. `text` is without the notes of the program (speech thread).

        `under`: English is the first language, so its words never wait, and the translation stands under them.
        True when `share` comes for these words later.
        """
        now, number = self._clock(), 0
        with self._lock:
            sentence = self._sentence
            if sentence is None or (sentence.id, sentence.started, sentence.language) != (
                    caption.id, caption.started, language):
                sentence = self._sentence = _Sentence(caption, language, english, under, now)
            sentence.caption = caption
            waits = sentence.asked > sentence.answered
            can = (bool(text) and language not in FINISHED_ONLY and translator is not None and translator.ready
                   and self._load.allows(now) and caption.delay <= _LATE)
            if can and now >= self._next:
                sentence.asked += 1
                number = sentence.asked
                self._next = now + _REST * translator.live_seconds
            # Translated words stay, but the line must never stand still while someone talks.
            english = (now - sentence.changed >= _STILL if sentence.translated else waits or not number)
            if under:
                english, caption = True, replace(caption, second=sentence.steady.text)
            elif english:
                sentence.translated, sentence.changed = False, now
        if english:
            self._show(caption)
        if number:
            done = partial(self._answer, sentence, number, text, translator)
            if not translator.submit(text, language, done, "live"):
                done(None)
        return under and bool(number)

    def _answer(self, sentence: _Sentence, number: int, text: str, translator, result: str | None) -> None:
        """The translation, or None when it did not work (any thread)."""
        now, news, told, sure, heard = self._clock(), None, None, "", None
        with self._lock:
            before = self._load.paused
            if self._load.answered(translator.live_seconds, now):
                translator.live_seconds = 0.3  # a new chance after the pause
            if self._load.paused != before:
                told = self._load.paused
            if sentence is self._sentence and number > sentence.answered:
                sentence.answered = number
                if sentence.under:
                    heard = sentence.caption    # its English words waited for this answer, also when it is none
                if result:
                    sentence.changed = now      # also when its words are held back for a moment: more will come
                    sentence.answers = dict([*sentence.answers.items(), (text, result)][-2:])
                    new = sentence.steady.offer(self._clean(text, result), now)
                    if (new or not sentence.translated) and sentence.steady.text:
                        sentence.translated = True
                        heard = sentence.caption
                        news = (replace(heard, second=sentence.steady.text) if sentence.under else
                                replace(heard, text=sentence.steady.text, tail=sentence.steady.tail,
                                        second=text if sentence.english else ""))
                elif not sentence.translated and not sentence.under:
                    news = sentence.caption
                sure = sentence.steady.sure
        if told is not None:
            self._tell(told)
        if news:
            self._show(news)
        if heard and (sure or sentence.under):
            self._share(heard, sure, sentence.language)

    def end(self, caption: Caption, text: str, language: str) -> tuple[str | None, bool]:
        """The sentence is finished. Its translation, when it is there already, and whether the window shows
        translated words."""
        with self._lock:
            sentence = self._sentence
            if sentence is None or (sentence.id, sentence.started) != (caption.id, caption.started):
                return None, False
            self._sentence = None
            if sentence.language != language:
                return None, False
            return sentence.answers.get(text), sentence.translated

    def forget(self) -> None:
        """Another caption language or another source: old answers are of no use."""
        with self._lock:
            self._sentence = None

    def fresh(self) -> None:
        """Another AI or another translator can have more time."""
        with self._lock:
            before, self._load = self._load.paused, Load()
            self._next = float("-inf")
        if before:
            self._tell(False)
