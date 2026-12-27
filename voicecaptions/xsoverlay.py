"""Shows small pop-ups in VR through XSOverlay's WebSocket API.

https://xsoverlay.vercel.app/Developer/websocket-api/commands/notifications
"""

from __future__ import annotations

import json
import logging
import math
import re
import select
import socket
import threading
import time
from collections import deque
from collections.abc import Callable

import websocket

log = logging.getLogger("voicecaptions.xsoverlay")

HOST = "127.0.0.1"
PORT = 42070
CLIENT = "VoiceCaptions"

RETRY = 5.0             # seconds between looks for XSOverlay
CONNECT_TIMEOUT = 0.5
REPLY_TIMEOUT = 1.0
READ_EVERY = 0.5        # how often we read what XSOverlay sends, to answer its pings

# XSOverlay shows one pop-up at a time and keeps the others in a queue. We wait for our turn
# here instead, so that a busy moment cannot fill that queue with old news.
CLOSING = 0.5           # seconds a pop-up needs to disappear
MAX_WAITING = 3
MIN_SECONDS, MAX_SECONDS = 1.0, 15.0
MAX_AGE = 6.0           # a sound that waited longer than this is old news
READING_SPEED = 15.0    # letters per second
MIN_READING, MAX_READING = 2.5, 10.0

# Size of XSOverlay's pop-up, measured from its own page: 30 px text, about 59 letters in a line.
LINE_CHARS = 48
MAX_LINES = 9
BASE_HEIGHT = 55
LINE_HEIGHT = 20


def plain(text: str) -> str:
    """Repair broken letters, and stop words such as "<b>" from being used as formatting."""
    text = text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace").strip()
    return re.sub(r"<(?=[A-Za-z/#])", "<\u200b", text)  # an invisible space breaks the tag


def _count_lines(text: str) -> int:
    return sum(max(1, math.ceil(len(line) / LINE_CHARS)) for line in text.split("\n"))


def _shorten(text: str) -> str:
    """Cut text that does not fit in the largest pop-up."""
    if _count_lines(text) <= MAX_LINES:
        return text
    words = re.findall(r"\s*\S{1,%d}" % LINE_CHARS, text)
    kept = ""
    for word in words:
        if _count_lines(kept + word + "…") > MAX_LINES:
            break
        kept += word
    return kept + "…"


def notification_message(title: str, text: str, seconds: float) -> str:
    """The exact message XSOverlay expects. jsonData is JSON inside a JSON string."""
    content = _shorten(plain(text))
    notification = {
        "type": 1,
        "title": plain(title),
        "content": content,
        "timeout": seconds,
        "height": BASE_HEIGHT + LINE_HEIGHT * _count_lines(content),
        "opacity": 1.0,
        # The documentation says that an empty path is silent, but XSOverlay then plays its
        # default sound. Only volume 0 is really silent.
        "audioPath": "",
        "volume": 0.0,
        "icon": "default",
        "useBase64Icon": False,
        "sourceApp": CLIENT,
    }
    return json.dumps({
        "sender": CLIENT,
        "target": "xsoverlay",
        "command": "SendNotification",
        "jsonData": json.dumps(notification, ensure_ascii=False),
        "rawData": None,
    }, ensure_ascii=False)


class XSOverlayNotifier:
    """Connects when XSOverlay is open and connects again quietly when it was closed."""

    def __init__(self, on_status: Callable[[str, str], None], port: int = PORT) -> None:
        self._on_status = on_status
        self._port = port
        self._status = ""
        self._waiting: deque[tuple[float, str, str, float]] = deque(maxlen=MAX_WAITING)
        self._words: deque[tuple[float, str, str, str]] = deque()  # time, language, text, in a second language
        self._words_lost = False
        self._connected = False
        self._running = True
        self._wake = threading.Condition()
        self._thread = threading.Thread(target=self._run, name="xsoverlay", daemon=True)
        self._thread.start()

    def notify(self, title: str, text: str, seconds: float = 3.0) -> None:
        """Show a pop-up. Does nothing when XSOverlay is not open. The newest pop-ups win."""
        seconds = min(max(float(seconds), MIN_SECONDS), MAX_SECONDS)
        with self._wake:
            if self._connected:
                self._waiting.append((time.monotonic(), title, text, seconds))
                self._wake.notify()

    def caption(self, language: str, text: str, second: str = "") -> None:
        """Show someone's words. Words that must wait are joined into one pop-up, so that none are lost.
        The second language only shows while nothing waits."""
        with self._wake:
            if not self._connected:
                return
            self._words.append((time.monotonic(), language, text, second))
            # Room stays for the sounds that may wait too.
            while (len(self._words) > 1 and
                   _count_lines("\n".join(words for _, _, words, _ in self._words)) > MAX_LINES - MAX_WAITING):
                self._words.popleft()
                self._words_lost = True
            self._wake.notify()

    def forget_captions(self) -> None:
        """Drop pending speech without losing sound notifications."""
        with self._wake:
            self._words.clear()
            self._words_lost = False

    def _next(self, now: float) -> tuple[str, str, float] | None:
        """The next pop-up: all words that wait, with the sounds between them, or else one sound.
        Called with the lock held."""
        while self._waiting and now - self._waiting[0][0] > MAX_AGE:
            self._waiting.popleft()
        if not self._words:
            return self._waiting.popleft()[1:] if self._waiting else None
        lines = ([(at, text) for at, _, text, _ in self._words]
                 + [(at, title) for at, title, _, _ in self._waiting])
        text = ("… " if self._words_lost else "") + "\n".join(line for _, line in sorted(lines, key=lambda line: line[0]))
        title = ", ".join(dict.fromkeys(language for _, language, _, _ in self._words))
        second = self._words[0][3] if len(lines) == 1 else ""
        seconds = 1.5 + max(len(text), len(second)) / READING_SPEED  # a person reads one of them
        if second and _count_lines(f"{text}\n{second}") <= MAX_LINES:
            text += "\n" + second
        self._words.clear()
        self._waiting.clear()
        self._words_lost = False
        return title, text, min(max(seconds, MIN_READING), MAX_READING)

    def stop(self) -> None:
        with self._wake:
            self._running = False
            self._wake.notify()
        if threading.current_thread() is not self._thread:
            self._thread.join(3.0)

    def _run(self) -> None:
        while self._running:
            try:
                self._visit()
            except (OSError, websocket.WebSocketException) as error:
                log.info("XSOverlay is gone: %s", error)
            except Exception:
                log.exception("Could not talk to XSOverlay")
            with self._wake:
                self._connected = False
                self._waiting.clear()
                self._words.clear()
                self._wake.wait_for(lambda: not self._running, RETRY)

    def _visit(self) -> None:
        """One connection, from start to end."""
        try:
            line = socket.create_connection((HOST, self._port), CONNECT_TIMEOUT)
        except OSError:
            self._report("waiting", "Open XSOverlay to see pop-ups in VR.")
            return
        try:
            # Our own socket keeps the library away from proxies. No Origin: we are not a web page.
            line.settimeout(REPLY_TIMEOUT)
            connection = websocket.create_connection(
                f"ws://localhost:{self._port}/?client={CLIENT}", timeout=REPLY_TIMEOUT, socket=line,
                suppress_origin=True, redirect_limit=0)
        except (OSError, ValueError, websocket.WebSocketException) as error:
            line.close()
            if self._status != "error":  # once, not every few seconds for hours
                log.info("No WebSocket answer: %s", error)
            self._report("error", "XSOverlay does not answer. Restart XSOverlay.")
            return
        try:
            with self._wake:
                self._connected = True
            self._report("ok", "XSOverlay pop-ups are ready.")
            self._serve(connection)
            connection.close(timeout=1)
        except (OSError, websocket.WebSocketException):
            with self._wake:
                self._connected = False
            self._report("waiting", "Open XSOverlay to see pop-ups in VR.")
            raise
        finally:
            connection.shutdown()

    def _serve(self, connection: websocket.WebSocket) -> None:
        free_at = 0.0
        while True:
            with self._wake:
                if not self._running:
                    return
                now = time.monotonic()
                item = self._next(now) if now >= free_at else None
                if item is None:
                    self._wake.wait(min(READ_EVERY, free_at - now) if now < free_at else READ_EVERY)
            if item is not None:
                title, text, seconds = item
                connection.send(notification_message(title, text, seconds))
                free_at = now + seconds + CLOSING
            self._read(connection)

    @staticmethod
    def _read(connection: websocket.WebSocket) -> None:
        """Take what XSOverlay sent. We need nothing from it; the library answers pings."""
        while select.select([connection.sock], [], [], 0)[0]:
            try:
                opcode, _ = connection.recv_data(control_frame=True)
            except websocket.WebSocketTimeoutException:
                return
            if opcode == websocket.ABNF.OPCODE_CLOSE:
                raise websocket.WebSocketConnectionClosedException("closed by XSOverlay")

    def _report(self, state: str, message: str) -> None:
        if state == self._status or not self._running:
            return
        self._status = state
        try:
            self._on_status(state, message)
        except Exception:
            log.exception("Could not show the XSOverlay status")
