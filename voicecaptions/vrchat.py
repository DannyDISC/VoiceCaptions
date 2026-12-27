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


def reading_time(text: str) -> float:
    return min(max(len(text) / READING_SPEED, MIN_READING), MAX_READING)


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


class VRChatChatbox:
    """Sends typed messages and captions, never faster than VRChat allows.

    All methods except stop() return at once. One thread does the sending.
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 9000) -> None:
        self._address = (host, port)
        self._typed: deque[tuple[str, bool]] = deque()  # (message, is it the first part)
        self._captions: deque[tuple[str, str]] = deque()  # (words, the same words in a second language)
        self._typing_wanted = False
        self._typing_sent = False
        self._typed_at = -math.inf      # earliest moment for a new typed message
        self._next_part_at = -math.inf  # earliest moment for the rest of a long message
        self._caption_at = -math.inf    # earliest moment for a caption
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

    def caption(self, text: str, second: str = "") -> None:
        """Send translated words or a sound label. The oldest are dropped when there are too many.

        The second language only uses room that is free: it never costs words of the first one.
        """
        parts = split_text(text)
        with self._wake:
            self._captions.extend((part, clean(second) if len(parts) == 1 else "") for part in parts)
            while sum(count_chars(c) + 1 for c, _ in self._captions) > MAX_CHARS * MAX_CAPTION_BACKLOG:
                self._captions.popleft()
            self._wake.notify()

    def forget_captions(self) -> None:
        """Do not send the captions that still wait. Typed messages stay."""
        with self._wake:
            self._captions.clear()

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
            while self._captions and fits("\n".join(words for words, _ in [*lines, self._captions[0]])):
                lines.append(self._captions.popleft())
            both = "\n".join(f"{words}\n({second})" if second else words for words, second in lines)
            if self._captions or not fits(both):  # people talk fast, or it is too long
                both = "\n".join(words for words, _ in lines)
            return ("caption", both, False), None
        return None, None

    def _sent(self, kind: str, text: str) -> None:
        now = time.monotonic()
        self._typed_at = now + MIN_GAP
        self._next_part_at = now + reading_time(text)
        if kind == "typed":
            with self._wake:
                if self._typed:  # not after close()
                    self._typed.popleft()
            self._caption_at = now + max(OWN_WORDS, 2 * reading_time(text))
        else:
            self._caption_at = now + CAPTION_GAP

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
