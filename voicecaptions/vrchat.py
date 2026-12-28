"""Sends text to the VRChat chatbox with OSC over UDP.

Facts from the VRChat documentation and release notes:
- /chatbox/input takes a string, a bool "send now" and a bool "play the notification sound".
- 144 characters and 9 lines at most. UTF-8 text is allowed since 2022.4.1, newlines since 2024.1.1.
- 5 messages in 5 seconds, then you have to wait (2026.2.1). Older versions muted you for 30 seconds.
- Only the newest message is visible over your head.
"""

from __future__ import annotations

import ctypes
import logging
import math
import re
import socket
import struct
import threading
import time
import unicodedata
from collections import deque
from typing import NamedTuple

from .live import common, units

log = logging.getLogger("voicecaptions.vrchat")

MAX_CHARS = 144
MAX_LINES = 9
# VRChat wraps long lines but does not say where. This low guess can only make our messages shorter.
WRAP_CHARS = 28

MAX_SYMBOL = 16          # longest letter with accents, or joined emoji, that is kept in one piece

MIN_GAP = 1.5            # seconds between any two messages: at most 4 in 5 seconds
CAPTION_GAP = 2.0        # other people's words come more slowly
READING_SPEED = 20.0     # characters per second, to decide how long a message must stay
MIN_READING, MAX_READING = 2.0, 6.0
OWN_WORDS = 8.0          # seconds the person's own words stay before other people's words cover them
MAX_CAPTION_BACKLOG = 2  # messages of waiting captions; older words are dropped
HURRY = 0.5              # messages. When more words of several lines wait, there is no time for a second language
LIVE_GAP = 2.0           # seconds between two messages with words of someone who still talks
LIVE_FRESH = 6.0         # older live words are not sent any more
LIVE_MARK = " …"         # the sentence goes on
KNOWN_READING = 3.0      # a finished line whose live words people have read already needs no more time than this
TOGETHER = 12.0          # so long the last finished line stays above the live words
RETRY = 2.0              # seconds to wait when Windows refuses to send


# ---- OSC 1.0 -----------------------------------------------------------------

def _osc_string(text: str) -> bytes:
    """Text, then 1 to 4 zero bytes, so that the length is a multiple of 4."""
    data = text.replace("\0", "").encode("utf-8", "replace")
    return data + b"\0" * (4 - len(data) % 4)


def osc_message(address: str, *args: str | bool | int | float) -> bytes:
    tags, body = ",", b""
    for arg in args:
        if isinstance(arg, bool):  # before int: True is also an int. Bools have no data, only a tag.
            tags += "T" if arg else "F"
        elif isinstance(arg, str):
            tags += "s"
            body += _osc_string(arg)
        elif isinstance(arg, int):
            tags += "i"
            body += struct.pack(">i", arg)
        elif isinstance(arg, float):
            tags += "f"
            body += struct.pack(">f", arg)
        else:
            raise TypeError(f"OSC cannot send {type(arg).__name__}")
    return _osc_string(address) + _osc_string(tags) + body


# ---- Text --------------------------------------------------------------------

def count_chars(text: str) -> int:
    """Length as C# counts it (UTF-16 units), so most emoji count as two.

    VRChat does not say how it counts. This is never less than counting letters.
    """
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def count_lines(text: str) -> int:
    return sum(max(1, math.ceil(count_chars(line) / WRAP_CHARS)) for line in text.split("\n"))


def fits(text: str) -> bool:
    return count_chars(text) <= MAX_CHARS and count_lines(text) <= MAX_LINES


def clean(text: str) -> str:
    """Keep words, emoji and newlines. Remove control characters, broken letters and extra spaces."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(" " if c != "\n" and unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") else c for c in text)
    lines = [re.sub(r"[^\S\n]+", " ", line).strip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _symbols(word: str) -> list[str]:
    """Split a word into what a person sees as one letter or one emoji."""
    symbols: list[str] = []
    for char in word:
        joins = symbols and len(symbols[-1]) < MAX_SYMBOL and (
            unicodedata.combining(char)
            or unicodedata.category(char) in ("Mn", "Me", "Mc")   # accents, emoji style marks
            or char == "\u200d" or symbols[-1].endswith("\u200d")  # joined emoji such as a family
            or "\U0001f3fb" <= char <= "\U0001f3ff"                # skin colours
            or (_is_flag_letter(char) and _is_flag_letter(symbols[-1]))
        )
        if joins:
            symbols[-1] += char
        else:
            symbols.append(char)
    return symbols


def _is_flag_letter(text: str) -> bool:
    return len(text) == 1 and "\U0001f1e6" <= text <= "\U0001f1ff"


def split_text(text: str) -> list[str]:
    """Cut text into messages that VRChat accepts, between words when possible."""
    parts: list[str] = []
    current = ""
    for piece in re.findall(r"\S+|\s+", clean(text)):
        if fits((current + piece).rstrip()):
            current += piece
            continue
        if current.strip():
            parts.append(current.strip())
        current = ""
        if piece.isspace():
            continue
        for symbol in _symbols(piece):  # only a word that is longer than a whole message is cut
            if not fits(current + symbol):
                parts.append(current)
                current = ""
            current += symbol
    if current.strip():
        parts.append(current.strip())
    return parts


def compose(main: str, *others: str) -> list[str]:
    """Messages with the words, and the same words in other languages in brackets under them.

    As many languages as fit stand together. A language that does not fit begins a new message.
    """
    texts = [clean(main), *(f"({text})" for text in map(clean, others) if text)]
    messages: list[str] = []
    together = ""
    for text in filter(None, texts):
        joined = f"{together}\n{text}" if together else text
        if fits(joined):
            together = joined
            continue
        if together:
            messages.append(together)
        together = text if fits(text) else ""
        if not together:
            messages += split_text(text)
    return messages + ([together] if together else [])


def pair(text: str, second: str) -> str:
    return "\n".join(filter(None, (text, second and f"({second})")))


def split_pair(text: str, second: str) -> list[tuple[str, str]]:
    """Cut the same words in two languages into messages with a part of both."""
    texts = clean(text), clean(second)
    if texts[1]:
        for count in range(1, 9):
            parts = list(zip(*(_share_out(each, count) for each in texts)))
            if all(fits(pair(*part)) for part in parts):
                return [part for part in parts if any(part)]
    return [(part, "") for part in split_text(text)]


def _share_out(text: str, count: int) -> list[str]:
    """The text in so many parts of about the same length, cut between words."""
    parts, at = [""] * count, 0.0
    for unit in units(text):
        parts[int((at + len(unit) / 2) * count / len(text))] += unit
        at += len(unit)
    return [part.strip() for part in parts]


def reading_time(text: str) -> float:
    return min(max(len(text) / READING_SPEED, MIN_READING), MAX_READING)


def ending(text: str, second: str = "") -> str:
    """The text, and the same in a second language in brackets under it. When they are too long together, only the
    last words of each."""
    texts = [part.split() for part in (text, second) if part]
    cut = [""] * len(texts)
    while True:
        first, *more = (start + " ".join(words) for start, words in zip(cut, texts))
        message = "\n".join([first, *(f"({words})" for words in more)])
        longest = max(range(len(texts)), key=lambda place: (len(texts[place]) > 1, len(" ".join(texts[place]))))
        if fits(message) or len(texts[longest]) < 2:
            return message if fits(message) else split_text(message)[-1]
        texts[longest].pop(0)
        cut[longest] = "… "


def grows(before: str, after: str) -> bool:
    """Whether the second text is the first one with more words at its end."""
    old, new = units(before), units(after)
    return len(new) > len(old) and common(old, new) == len(old)


# ---- Sending -----------------------------------------------------------------

def is_listening(host: str, port: int) -> bool:
    """Whether a program on this PC waits for UDP messages at this port.

    VRChat does so only while it is open and its OSC switch is on. For another PC, or when
    Windows gives no answer, we cannot know, and say True.
    """
    if host not in ("127.0.0.1", "localhost"):
        return True
    get_table = ctypes.WinDLL("iphlpapi").GetUdpTable
    get_table.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_int]
    get_table.restype = ctypes.c_uint32
    size = ctypes.c_uint32(0)
    get_table(None, ctypes.byref(size), False)
    for _ in range(3):  # the table can grow between two calls
        table = ctypes.create_string_buffer(size.value + 256)
        size.value = len(table)
        result = get_table(table, ctypes.byref(size), False)
        if result == 0:
            count = struct.unpack_from("<I", table)[0]
            rows = struct.iter_unpack("<4s2s2x", table.raw[4:4 + 8 * count])
            return any(
                int.from_bytes(row_port, "big") == port and address in (bytes(4), b"\x7f\0\0\1")
                for address, row_port in rows
            )
        if result != 122:  # ERROR_INSUFFICIENT_BUFFER
            break
    log.warning("Windows did not list the open ports: error %d", result)
    return True


class _Part(NamedTuple):
    """A piece of a caption that waits. Pieces of the same line have the same number."""
    words: str
    second: str     # the same in a second language
    spoken: bool    # False for a sound label
    rest: str       # the first language from here to the end of the line
    line: int


class VRChatChatbox:
    """Sends typed messages and captions, never faster than VRChat allows.

    All methods except stop() return at once. One thread does the sending.
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 9000) -> None:
        self._address = (host, port)
        self._typed: deque[tuple[str, bool]] = deque()  # (message, is it the first part)
        self._captions: deque[_Part] = deque()
        self._lines = 0                 # counts the captions
        # The sentence that is spoken now: its id, its words, the same in a second language, and when they came
        self._live: tuple[int, str, str, float] | None = None
        self._live_sent = (0, "", "")   # the id and the words that people can read already
        self._live_ended = 0            # the id of the last finished sentence
        self._above = ("", "")          # the last finished line, and it with its second language. It stays above the
                                        # live words
        self._joined = False            # the last message was that line with live words under it
        self._typing_wanted = False
        self._typing_sent = False
        self._typed_at = -math.inf      # earliest moment for a new typed message
        self._next_part_at = -math.inf  # earliest moment for the rest of a long message
        self._caption_at = -math.inf    # earliest moment for a caption
        self._live_at = -math.inf       # earliest moment for the next live words
        self._above_at = -math.inf      # when the last finished line was sent
        self._read_at = -math.inf       # when people have read the last caption message
        self._reading = 0.0             # how long that takes. Nobody reads both languages
        self._gap = CAPTION_GAP         # seconds from this caption to the next one
        self._retry_at = -math.inf
        self._failing = False
        self._wake = threading.Condition()
        self._running = True
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._thread = threading.Thread(target=self._run, name="vrchat", daemon=True)
        self._thread.start()

    def say(self, text: str | list[str]) -> None:
        """Send what the person typed, or the messages of compose(). Always sent, in order."""
        texts = [text] if isinstance(text, str) else text
        parts = [part for one in texts for part in split_text(one)]
        with self._wake:
            if self._running:
                self._typed.extend((part, i == 0) for i, part in enumerate(parts))
                self._wake.notify()

    def caption(self, text: str, second: str = "", spoken: bool = True) -> None:
        """Send translated words or a sound label. The oldest are dropped when there are too many.
        `spoken` is False for a sound label.

        `second` is the same in another language. The two never take turns: a long text is cut so that each message has
        a part of both. When the words of more than one line wait, and they are many, only the first language goes on,
        so that the second one does not cost words of the first.
        """
        parts = split_pair(text, second)
        with self._wake:
            self._lines += 1
            self._put(parts, clean(text), spoken, self._lines)
            if self._waiting() > MAX_CHARS * HURRY and self._captions[0].line != self._captions[-1].line:
                self._only_first()
            while self._waiting() > MAX_CHARS * MAX_CAPTION_BACKLOG:
                self._captions.popleft()
            self._wake.notify()

    def _put(self, parts: list[tuple[str, str]], text: str, spoken: bool, line: int) -> None:
        at = 0
        for words, second in parts:
            at = max(at, text.find(words, at))
            self._captions.append(_Part(words, second, spoken, text[at:], line))
            at += len(words)

    def _waiting(self) -> int:
        return sum(count_chars(part.words) + 1 for part in self._captions)

    def _only_first(self) -> None:
        """Leave out the second language of all that waits, and fill the messages again."""
        waiting, self._captions, line = self._captions, deque(), 0
        for part in waiting:
            if part.line != line:
                self._put([(words, "") for words in split_text(part.rest)], part.rest, part.spoken, part.line)
            line = part.line

    def live(self, id: int, text: str, second: str = "") -> None:
        """Send words of someone who still talks, when there is time. Newer words take their place.

        Within one sentence words are only added. When others changed, people wait for the finished line.
        """
        texts = clean(text), clean(second)
        with self._wake:
            if not self._running or id <= self._live_ended or not texts[0]:
                return
            if not texts[1] and self._live and self._live[0] == id:
                texts = texts[0], self._live[2]     # its translation still waits here
            before = self._live_sent[1:] if id == self._live_sent[0] else ("", "")
            now = tuple(new if grows(old, new) else old for old, new in zip(before, texts))
            self._live = (id, *now, time.monotonic()) if now != before else None  # older words that wait are wrong now
            self._wake.notify()

    def end_live(self, id: int) -> None:
        """This sentence is finished. Its live words must not come after its finished line."""
        with self._wake:
            self._live_ended = max(self._live_ended, id)
            if self._live and self._live[0] <= id:
                self._live = None

    def forget_live(self) -> None:
        """No more live words, also not those that still wait."""
        with self._wake:
            self._live, self._joined = None, False

    def forget_second(self) -> None:
        """The person wants only the first language now. Finished lines that wait stay, without the second one."""
        with self._wake:
            self._only_first()
            self._live, self._joined = None, False
            self._live_sent = (*self._live_sent[:2], "")
            self._above = (self._above[0],) * 2

    def forget_captions(self) -> None:
        """Do not send the captions that still wait. Typed messages stay."""
        with self._wake:
            self._captions.clear()
            self._live, self._above, self._joined = None, ("", ""), False
            self._live_sent = (0, "", "")           # perhaps in another language than the next words

    def typing(self, on: bool) -> None:
        """Show or hide the "is typing" dots over the person's head."""
        with self._wake:
            self._typing_wanted = bool(on)
            self._wake.notify()

    def close(self) -> list[int]:
        """The person turned VRChat off: nothing more is sent. Gives for each typed text that waited, or of which
        only the start was sent, how many messages it still had."""
        with self._wake:
            self._running = False
            waiting: list[int] = []
            for _, first in self._typed:
                if first or not waiting:
                    waiting.append(0)
                waiting[-1] += 1
            self._typed.clear()
            self._live = None
            self._wake.notify()
        return waiting

    def stop(self) -> None:
        """Hide the typing dots and stop. A typed message that is due now still leaves, the others do not."""
        with self._wake:
            self._running = False
            self._wake.notify()
        if threading.current_thread() is not self._thread:
            self._thread.join(2.0)

    def _run(self) -> None:
        running = True
        while running:
            try:
                running = self._step()
            except Exception:
                log.exception("Could not send to VRChat")
                self._retry_at = time.monotonic() + RETRY
        if self._typing_sent:
            self._send(osc_message("/chatbox/typing", False))
        self._socket.close()

    def _step(self) -> bool:
        """Wait for the next thing to do, and do it. False when it is time to stop."""
        with self._wake:
            running = self._running
            if not running:
                self._captions.clear()
                self._live = None
                self._typing_wanted = self._typing_sent  # the dots are hidden at the very end
            job, wait = self._next_job(time.monotonic())
            if job is None and not running:
                return False
            if job is None:
                self._wake.wait(wait)
                return True
        kind, text, first = job
        if kind == "typing":
            wanted = text == "on"
            if self._send(osc_message("/chatbox/typing", wanted)):
                self._typing_sent = wanted
            return True
        # The sound tells others that there is a new message. Captions stay quiet.
        if self._send(osc_message("/chatbox/input", text, True, kind == "typed" and first)):
            self._sent(kind, text)
        return True

    def _next_job(self, now: float) -> tuple[tuple[str, str, bool] | None, float | None]:
        """The next thing to send, or how long to wait. Called with the lock held."""
        if now < self._retry_at:
            return None, self._retry_at - now
        if self._typing_wanted != self._typing_sent:
            return ("typing", "on" if self._typing_wanted else "off", False), None
        if self._typed:
            text, first = self._typed[0]
            due = self._typed_at if first else self._next_part_at
            return (("typed", text, first), None) if now >= due else (None, due - now)
        if self._captions:
            if now < self._caption_at:
                return None, self._caption_at - now
            lines = [self._captions.popleft()]
            while self._captions and fits("\n".join(pair(*line[:2]) for line in [*lines, self._captions[0]])):
                lines.append(self._captions.popleft())
            both = "\n".join(pair(*line[:2]) for line in lines)
            first, second = ("\n".join(line[place] for line in lines) for place in (0, 1))
            self._reading = max(self._time_for(first, 1), self._time_for(second, 2))
            self._gap = max(CAPTION_GAP, min(self._reading, KNOWN_READING)) if second.strip() else CAPTION_GAP
            if self._joined:  # people read that line now. It does not go away at once
                both = self._under_last(both, now) or self._under_last(both, now, short=True) or both
            for words, second, spoken, *_ in lines:
                if spoken and words:
                    self._above, self._above_at = (words, pair(words, second)), now
            return ("caption", both, False), None
        live = self._live if not self._typing_wanted else None
        if live and now - live[3] > LIVE_FRESH:
            live = self._live = None
        if live:
            id, first, second, _ = live
            words, more = first + LIVE_MARK, second and second + LIVE_MARK
            both = pair(words, more)
            together = self._under_last(both, now)
            due = max(self._caption_at, self._live_at, -math.inf if together else self._read_at)
            if now < due:
                return None, due - now
            together = together or self._under_last(both, now, short=True)
            self._live, self._live_sent, self._joined = None, (id, first, second), bool(together)
            return ("live", together or ending(words, more), False), None
        return None, None

    def _time_for(self, text: str, place: int) -> float:
        """Reading time of a finished text. `place`: 1 for the first language, 2 for the second one."""
        known = 0 < self._live_ended == self._live_sent[0] and self._live_sent[place]
        return min(reading_time(text), KNOWN_READING) if known else reading_time(text)

    def _under_last(self, text: str, now: float, short: bool = False) -> str:
        """The last finished line with this text under it, "" when that is too old or too long. `short`: without the
        second language of that line."""
        above = self._above[0 if short else 1]
        both = f"{above}\n{text}"
        return both if above and now - self._above_at < TOGETHER and fits(both) else ""

    def _sent(self, kind: str, text: str) -> None:
        now = time.monotonic()
        self._typed_at = now + MIN_GAP
        self._next_part_at = now + reading_time(text)
        if kind == "typed":
            with self._wake:
                if self._typed:  # not after close()
                    self._typed.popleft()
                self._above, self._joined = ("", ""), False
            self._caption_at = now + max(OWN_WORDS, 2 * reading_time(text))
        elif kind == "live":
            self._caption_at, self._live_at = now + MIN_GAP, now + LIVE_GAP
        else:
            self._joined = False
            self._read_at = now + self._reading
            self._caption_at = now + self._gap

    def _send(self, packet: bytes) -> bool:
        try:
            self._socket.sendto(packet, self._address)
        except (OSError, UnicodeError) as error:  # UnicodeError: a host name that cannot exist
            if not self._failing:
                log.warning("Cannot send to VRChat: %s", error)
            self._failing = True
            self._retry_at = time.monotonic() + RETRY
            return False
        self._failing = False
        return True
