"""A small WebSocket server, written with the standard library only, plays the part of XSOverlay."""

import base64
import hashlib
import json
import logging
import socket
import struct
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "libs"), str(ROOT)]

from voicecaptions import xsoverlay
from voicecaptions.xsoverlay import XSOverlayNotifier, notification_message

TEXT, CLOSE, PING, PONG = 1, 8, 9, 10


class FakeXSOverlay:
    """Accepts one connection at a time and remembers every frame (RFC 6455)."""

    def __init__(self, port: int = 0, answer: bytes | None = None):
        self.answer = answer
        self.requests, self.frames, self.errors = [], [], []
        self.connection = None
        self.listener = socket.create_server(("127.0.0.1", port))
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                connection, _ = self.listener.accept()
            except OSError:
                return
            try:
                self._talk(connection)
            except ConnectionError:
                pass
            except Exception as error:
                self.errors.append(error)
            finally:
                connection.close()

    def _talk(self, connection):
        head = b""
        while b"\r\n\r\n" not in head:
            head += connection.recv(4096) or self._gone()
        lines = head.decode("ascii").split("\r\n")
        headers = {k.lower(): v.strip() for k, v in (line.split(":", 1) for line in lines[1:] if line)}
        self.requests.append((lines[0], headers))
        if self.answer is not None:
            connection.sendall(self.answer)
            return
        magic = headers["sec-websocket-key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
        accept = base64.b64encode(hashlib.sha1(magic.encode()).digest()).decode()
        connection.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                            f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
        self.connection = connection
        while True:
            first, second = self._read(connection, 2)
            assert first & 0x80 and second & 0x80, "whole, masked frames only"
            size = second & 0x7F
            if size == 126:
                size = struct.unpack(">H", self._read(connection, 2))[0]
            elif size == 127:
                size = struct.unpack(">Q", self._read(connection, 8))[0]
            mask = self._read(connection, 4)
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(self._read(connection, size)))
            self.frames.append((time.monotonic(), first & 0x0F, data))
            if first & 0x0F == CLOSE:
                self.send(CLOSE, data)
                return

    def _read(self, connection, size):
        data = b""
        while len(data) < size:
            data += connection.recv(size - len(data)) or self._gone()
        return data

    @staticmethod
    def _gone():
        raise ConnectionError("client left")

    def send(self, opcode, data):
        self.connection.sendall(bytes([0x80 | opcode, len(data)]) + data)

    def messages(self):
        return [(t, json.loads(d.decode("utf-8"))) for t, op, d in list(self.frames) if op == TEXT]

    def close(self):
        self.listener.close()
        if self.connection:
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def wait_for(check, seconds=3.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


class Message(unittest.TestCase):
    def inner(self, *args):
        outer = json.loads(notification_message(*args))
        self.assertIsInstance(outer["jsonData"], str, "jsonData is a string with JSON inside, not an object")
        return outer, json.loads(outer["jsonData"])

    def test_exact_fields(self):
        outer, inner = self.inner("😂 Laugh", "Line with \"quotes\", a \\ and\na new line", 3.0)
        self.assertEqual({k: v for k, v in outer.items() if k != "jsonData"},
                         {"sender": "VoiceCaptions", "target": "xsoverlay", "command": "SendNotification",
                          "rawData": None})
        self.assertEqual(inner, {
            "type": 1, "title": "😂 Laugh", "content": "Line with \"quotes\", a \\ and\na new line",
            "timeout": 3.0, "height": 95, "opacity": 1.0, "audioPath": "", "volume": 0.0, "icon": "default",
            "useBase64Icon": False, "sourceApp": "VoiceCaptions"})

    def test_formatting_words_are_shown_not_used(self):
        _, inner = self.inner("<size=900>big", "I <3 you <b>x</b> <br> 1 < 2", 3)
        for text in (inner["title"], inner["content"]):
            for tag in ("<size", "<b>", "</b>", "<br>"):
                self.assertNotIn(tag, text)
        self.assertIn("I <3 you", inner["content"])
        self.assertIn("1 < 2", inner["content"])

    def test_height_grows_with_the_text(self):
        heights = [self.inner("t", "word " * n, 3)[1]["height"] for n in (1, 15, 60, 500)]
        self.assertEqual(heights, sorted(heights))
        self.assertLessEqual(heights[-1], 240)

    def test_long_text_is_cut_between_words(self):
        content = self.inner("t", "word " * 500, 3)[1]["content"]
        self.assertTrue(content.endswith("word…"))
        self.assertGreater(len(content), 350)
        self.assertTrue(self.inner("t", "x" * 5000, 3)[1]["content"].endswith("…"))

    def test_broken_letters(self):
        notification_message("a\ud83d", "b\udc00", 3).encode("utf-8")


class Connection(unittest.TestCase):
    def setUp(self):
        self.status, self.things = [], []
        self.fast = mock.patch.multiple(xsoverlay, RETRY=0.2, CLOSING=0.1, READ_EVERY=0.05)
        self.fast.start()

    def tearDown(self):
        for thing in self.things:
            (thing.stop if isinstance(thing, XSOverlayNotifier) else thing.close)()
        self.fast.stop()

    def server(self, **options):
        self.things.append(FakeXSOverlay(**options))
        return self.things[-1]

    def notifier(self, port):
        self.things.insert(0, XSOverlayNotifier(lambda s, m: self.status.append((s, m)), port))
        return self.things[0]

    def states(self):
        return [s for s, _ in self.status]

    def test_pop_up_arrives(self):
        server = self.server()
        notifier = self.notifier(server.port)
        self.assertTrue(wait_for(lambda: "ok" in self.states()))
        start = time.monotonic()
        notifier.notify("💨 Fart", "", 2)
        self.assertLess(time.monotonic() - start, 0.05)
        self.assertTrue(wait_for(server.messages))
        at, message = server.messages()[0]
        self.assertLess(at - start, 0.2)
        self.assertEqual(json.loads(message["jsonData"])["title"], "💨 Fart")
        request, headers = server.requests[0]
        self.assertEqual(request, "GET /?client=VoiceCaptions HTTP/1.1")
        self.assertEqual(headers["host"], f"localhost:{server.port}")
        self.assertNotIn("origin", headers, "with an Origin we would be treated as a web page")
        self.assertEqual(server.errors, [])

    def test_ping_is_answered(self):
        server = self.server()
        self.notifier(server.port)
        self.assertTrue(wait_for(lambda: "ok" in self.states()))
        server.send(TEXT, b'{"command":"UpdateTheme"}')
        server.send(PING, b"are you there")
        self.assertTrue(wait_for(lambda: any(op == PONG and d == b"are you there" for _, op, d in server.frames)))

    def test_not_open_then_open_then_closed_then_open(self):
        with socket.create_server(("127.0.0.1", 0)) as probe:
            port = probe.getsockname()[1]
        notifier = self.notifier(port)
        self.assertTrue(wait_for(lambda: self.states() == ["waiting"]))
        notifier.notify("lost", "nobody sees this")
        first = self.server(port=port)
        self.assertTrue(wait_for(lambda: self.states() == ["waiting", "ok"]))
        time.sleep(0.2)
        self.assertEqual(first.messages(), [], "old news must not be shown later")
        first.close()
        self.assertTrue(wait_for(lambda: self.states() == ["waiting", "ok", "waiting"]))
        second = self.server(port=port)
        self.assertTrue(wait_for(lambda: self.states()[-1] == "ok"))
        notifier.notify("back", "again")
        self.assertTrue(wait_for(second.messages))

    def test_busy_moment_shows_newest_one_at_a_time(self):
        server = self.server()
        notifier = self.notifier(server.port)
        self.assertTrue(wait_for(lambda: "ok" in self.states()))
        for i in range(20):
            notifier.notify(f"n{i}", "", 1)
        time.sleep(3.8)
        got = [(t, json.loads(m["jsonData"])["title"]) for t, m in server.messages()]
        self.assertEqual([title for _, title in got][-3:], ["n17", "n18", "n19"])
        self.assertLessEqual(len(got), 4)
        self.assertTrue(all(b[0] - a[0] > 1.0 for a, b in zip(got, got[1:])))

    def test_waiting_words_are_joined_and_none_are_lost(self):
        server = self.server()
        notifier = self.notifier(server.port)
        self.assertTrue(wait_for(lambda: "ok" in self.states()))
        notifier.caption("German", "One.")
        self.assertTrue(wait_for(server.messages))
        notifier.caption("German", "Two.")
        time.sleep(0.05)    # the clock of Windows moves in steps of 16 ms
        notifier.notify("😂 Laugh", "", 2)
        time.sleep(0.05)
        notifier.caption("French", "Three.")
        notifier.caption("French", "And four.")
        self.assertTrue(wait_for(lambda: len(server.messages()) == 2, 5))
        first, second = [json.loads(m["jsonData"]) for _, m in server.messages()]
        self.assertEqual((first["title"], first["content"]), ("German", "One."))
        self.assertEqual((second["title"], second["content"]), ("German, French", "Two.\n😂 Laugh\nThree.\nAnd four."))

    def test_a_second_language_has_its_own_row_while_nothing_else_waits(self):
        server = self.server()
        notifier = self.notifier(server.port)
        self.assertTrue(wait_for(lambda: "ok" in self.states()))
        with mock.patch.multiple(xsoverlay, MIN_READING=0.1, MAX_READING=0.1):
            notifier.caption("German", "Salut !", "안녕!")
            self.assertTrue(wait_for(server.messages))
            with notifier._wake:   # both wait for the next pop-up
                notifier.caption("German", "Un", "하나")
                notifier.caption("French", "Deux", "둘")
            self.assertTrue(wait_for(lambda: len(server.messages()) == 2))
            with notifier._wake:
                notifier.caption("German", "Trois", "셋")
                notifier.notify("😂 Laugh", "", 2)
            self.assertTrue(wait_for(lambda: len(server.messages()) == 3))
        texts = [json.loads(m["jsonData"])["content"] for _, m in server.messages()]
        self.assertEqual(texts, ["Salut !\n안녕!", "Un\nDeux", "Trois\n😂 Laugh"])

    def test_time_to_read_one_of_two_languages(self):
        with mock.patch.object(xsoverlay.threading, "Thread"):
            notifier = XSOverlayNotifier(lambda *_: None)
        notifier._connected = True
        for first, second, letters in (("Salut ! " * 9, "안녕! " * 5, 72), ("안녕! " * 5, "Salut ! " * 9, 72)):
            notifier.caption("German", first, second)
            _, text, seconds = notifier._next(0)
            self.assertEqual(text, f"{first}\n{second}")
            self.assertAlmostEqual(seconds, 1.5 + letters / xsoverlay.READING_SPEED)
        notifier.caption("German", "a " * 100, "b " * 150)   # no room for both in one pop-up
        self.assertEqual(notifier._next(0)[1], "a " * 100)

    def test_too_many_waiting_words_show_that_some_are_missing(self):
        server = self.server()
        notifier = self.notifier(server.port)
        self.assertTrue(wait_for(lambda: "ok" in self.states()))
        notifier.caption("German", "One.")
        self.assertTrue(wait_for(server.messages))
        for i in range(12):
            notifier.caption("German", f"Sentence {i}.")
        self.assertTrue(wait_for(lambda: len(server.messages()) == 2, 5))
        content = json.loads(server.messages()[1][1]["jsonData"])["content"]
        self.assertTrue(content.startswith("… "))
        self.assertTrue(content.endswith("Sentence 11."))

    def test_wrong_answers_are_an_error_not_a_crash(self):
        with self.assertLogs("voicecaptions.xsoverlay", logging.INFO):
            for answer in (b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n", b"garbage\r\n\r\n",
                           b"HTTP/1.1 302 Found\r\nLocation: ws://example.invalid/\r\n\r\n"):
                self.status.clear()
                server = self.server(answer=answer)
                notifier = self.notifier(server.port)
                self.assertTrue(wait_for(lambda: self.states() == ["error"]), answer)
                self.assertTrue(notifier._thread.is_alive())
                notifier.stop()

    def test_another_program_on_the_port_does_not_fill_the_log(self):
        server = self.server(answer=b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
        with self.assertLogs("voicecaptions.xsoverlay", logging.INFO) as logs:
            self.notifier(server.port)
            self.assertTrue(wait_for(lambda: len(server.requests) >= 4))
        self.assertEqual(len(logs.records), 1)
        self.assertEqual(self.states(), ["error"])

    def test_stop_is_quick_and_final(self):
        server = self.server()
        notifier = self.notifier(server.port)
        self.assertTrue(wait_for(lambda: "ok" in self.states()))
        start = time.monotonic()
        notifier.stop()
        self.assertLess(time.monotonic() - start, 1.0)
        self.assertFalse(notifier._thread.is_alive())
        self.assertEqual(server.frames[-1][1], CLOSE)
        count = len(self.status)
        notifier.notify("late", "")
        time.sleep(0.1)
        self.assertEqual(len(self.status), count)

    def test_failing_status_callback(self):
        server = self.server()

        def broken(state, message):
            raise RuntimeError("broken window")
        with self.assertLogs("voicecaptions.xsoverlay", logging.ERROR):
            notifier = XSOverlayNotifier(broken, server.port)
            self.things.insert(0, notifier)
            self.assertTrue(wait_for(lambda: notifier._connected))
            time.sleep(0.05)
        notifier.notify("still", "works")
        self.assertTrue(wait_for(server.messages))


if __name__ == "__main__":
    unittest.main()
