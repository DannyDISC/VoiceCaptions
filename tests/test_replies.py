"""The whole program: from the key that the person presses to the message that VRChat gets.

main(), the window, the controller, the translator, the chatbox and the updater are the real ones. Stand-ins are only
the sound, the speech AI, the process of the translator's server, and the other sides: a UDP port of this PC is VRChat,
and a small web server is GitHub. No window appears, no sound plays and nothing comes from the internet.
"""

from __future__ import annotations

import ctypes
import hashlib
import io
import json
import re
import socket
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "libs"), str(ROOT)]

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402
import shiboken6  # noqa: E402

from voicecaptions import __version__, app, translation, ui, update_helper as helper, updater, vrchat  # noqa: E402
from voicecaptions.settings import Settings  # noqa: E402

ctypes.windll.kernel32.SetErrorMode(3)  # no error boxes of Windows
application = QApplication.instance() or QApplication([])

# What the translator knows. For everything else its answer is broken.
WORDS = {
    ("Welcome back!", "French"): "Bon retour !",   # the first request of each start
    ("Where are you?", "Russian"): "Где ты?", ("Где ты?", "English"): "Where are you now?",
    ("Where are you?", "German"): "Wo bist du?", ("Wo bist du?", "English"): "Where are you now?",
    ("Where are you?", "English"): "Where are you?",
    ("Hello my friend", "Russian"): "Привет, мой друг", ("Привет, мой друг", "English"): "Hi, my friend",
    ("Hello my friend", "English"): "Hello, my friend!",
    ("I am late", "Russian"): "Я опаздываю", ("Я опаздываю", "English"): "I'm running late",
}
LONG = ("This is a long story about my cat and the neighbour's dog", " ".join(["длинная история про кота и собаку"] * 5))
WORDS[LONG[0], "Russian"] = LONG[1]


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, handler: type, port: int = 0) -> None:
        super().__init__(("127.0.0.1", port), handler)
        threading.Thread(target=self.serve_forever, args=(0.02,), daemon=True).start()

    def handle_error(self, *_) -> None:
        pass  # the program did not wait for the end of an answer


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_) -> None:
        pass

    def answer(self, body: bytes, status: int = 200, **headers: str) -> None:
        self.send_response(status)
        for name, value in {"Content_Length": str(len(body)), **headers}.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)


class Llama:
    """The process of llama-server.exe. `held` has the texts whose answers wait for `go`."""

    made: list["Llama"] = []
    held: set[str] = set()
    go = threading.Event()

    def __init__(self, args: list[str], **_) -> None:
        self.made.append(self)
        self.code: int | None = None
        self.asked: list[tuple[str, str]] = []
        process = self

        class Answers(Handler):
            def do_GET(self) -> None:
                self.answer(b'{"status": "ok"}')

            def do_POST(self) -> None:
                prompt = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["messages"][0]["content"]
                language, text = re.fullmatch(r"(?s).+? into (.+?)\. Note.+?\n\n(.+)", prompt).groups()
                process.asked.append((text, language))
                while text in process.held and not process.go.wait(0.01):
                    if process.code is not None:
                        return   # it was killed: the connection ends without an answer
                words = WORDS.get((text, language), "\ufffd")
                self.answer(json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": words}}]}).encode())

        self.server = LocalServer(Answers, int(args[args.index("--port") + 1]))

    def poll(self) -> int | None:
        return self.code

    def kill(self) -> None:
        self.code = 1

    def wait(self, timeout: float | None = None) -> int | None:
        self.server.shutdown()
        self.server.server_close()
        return self.code


class VRChat:
    """Keeps what arrives in the chatbox: when, the text, and whether others hear a sound."""

    def __init__(self) -> None:
        self.got: list[tuple[float, str, bool]] = []
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._socket.bind(("127.0.0.1", 0))   # a free port, never 9000
        self.port = self._socket.getsockname()[1]
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def _read(self) -> None:
        while (packet := self._socket.recv(65536)) != b"end":
            if packet.startswith(b"/chatbox/input\0"):
                assert packet[16:19] == b",sT" and len(packet) % 4 == 0, "the OSC tags are wrong"
                self.got.append((time.monotonic(), packet[24:].rstrip(b"\0").decode(), packet[19:20] == b"T"))
        self._socket.close()

    def close(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            sender.sendto(b"end", ("127.0.0.1", self.port))
        self._thread.join(5)

    @property
    def texts(self) -> list[str]:
        return [text for _, text, _ in self.got]


class GitHub(LocalServer):
    """Offers one release. `held`: the download stops in the middle until `go`."""

    def __init__(self, version: str = "99.1.0-dev") -> None:
        site = self
        self.asked: list[tuple[str, dict]] = []
        self.status, self.held, self.go = 200, False, threading.Event()
        files = dict.fromkeys(updater.NEEDED, b"new") | {
            "voicecaptions/__init__.py": f'__version__ = "{version}"\n'.encode()}
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as archive:
            for name, data in files.items():
                archive.writestr(updater.TOP + name, data)
        self.data = out.getvalue()

        class Answers(Handler):
            def do_GET(self) -> None:
                site.asked.append((self.path, dict(self.headers)))
                if self.path == "/api":
                    return self.answer(json.dumps(site.releases).encode(), site.status)
                start = int(self.headers["Range"][6:-1]) if "Range" in self.headers else 0
                self.send_response(206 if start else 200)
                self.send_header("Content-Length", str(len(site.data) - start))
                if start:
                    self.send_header("Content-Range", f"bytes {start}-{len(site.data) - 1}/{len(site.data)}")
                self.end_headers()
                if site.held and not start:
                    self.wfile.write(site.data[:len(site.data) // 2])
                    self.wfile.flush()
                    site.go.wait(20)
                    start = len(site.data) // 2
                self.wfile.write(site.data[start:])

        super().__init__(Answers)
        self.address = f"http://127.0.0.1:{self.server_port}"
        self.releases: list = [{
            "tag_name": f"v{version}", "draft": False, "body": "# New\n- **Faster** captions",
            "assets": [{"name": updater.ASSET, "size": len(self.data), "browser_download_url": self.address + "/zip",
                        "digest": "sha256:" + hashlib.sha256(self.data).hexdigest()}]}]


class ProgramCase(unittest.TestCase):
    """run(act) starts the real main() in a new folder, calls act() in it, and ends when the window is closed."""

    FAST = dict(MIN_GAP=0.05, MIN_READING=0.05, MAX_READING=0.05)   # the real speed has its own test

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        Llama.made, Llama.held, Llama.go = [], set(), threading.Event()
        self.addCleanup(lambda: Llama.go.set())
        self.vrchat = VRChat()
        self.addCleanup(self.vrchat.close)
        self.message = mock.Mock()
        self.prepare = mock.Mock(return_value=True)
        for target, values in (
            (app, dict(AudioCapture=mock.Mock(), SpeechEngine=mock.Mock(), SpeechPipeline=mock.Mock(),
                       SoundDetector=mock.Mock(), XSOverlayNotifier=mock.Mock(), list_sources=lambda: [],
                       set_up_log=mock.Mock(), QMessageBox=self.message, CaptionWindow=self.make_window,
                       is_only_copy=lambda root: True)),   # Windows frees the name only at the end of this test program
            (translation, dict(subprocess=mock.Mock(Popen=Llama), _TiedProcesses=mock.Mock())),
            (translation.files, dict(prepare=self.prepare)),
            (translation.Translator, dict(_device=mock.Mock(return_value="Vulkan0"))),
            (vrchat, self.FAST),
        ):
            self.enterContext(mock.patch.multiple(target, **values))

    def make_window(self, *arguments) -> ui.CaptionWindow:
        self.window = ui.CaptionWindow(*arguments)
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        # A window that is not on a screen does not end the program by itself.
        self.window.closing.connect(application.quit, Qt.ConnectionType.QueuedConnection)
        return self.window

    def run_program(self, act, **settings) -> Settings:
        settings = dict(on_top=False, xs_sounds=False, check_updates=False, vrchat_port=self.vrchat.port) | settings
        Settings(**settings).save(self.root / "settings.json")
        problems, began = [], []

        def begin() -> None:
            began.append(True)
            try:
                act()
            except BaseException as problem:   # Qt would only print it
                problems.append(problem)
            finally:
                self.window.close()

        start = app.Controller.start

        def started(controller) -> None:
            self.controller = controller
            start(controller)
            app.QTimer.singleShot(0, begin)

        with mock.patch.object(app.Controller, "start", started):
            self.assertEqual(app.main(self.root), 0)
        shiboken6.delete(self.window)   # and its timers, as at the end of the real program
        self.assertTrue(began, "the program did not start")
        if problems:
            raise problems[0]
        return Settings.load(self.root / "settings.json")

    # What the person does and sees

    def wait_for(self, what, seconds: float = 8) -> None:
        end = time.monotonic() + seconds
        while not what():
            self.assertLess(time.monotonic(), end, "it did not happen")
            application.processEvents()
            time.sleep(0.003)

    def pause(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        self.wait_for(lambda: time.monotonic() >= end)

    def click(self, widget: QWidget) -> None:
        self.assertTrue(widget.isEnabled())
        self.assertTrue(widget.isVisibleTo(self.window), "the person cannot see it")
        QTest.mouseClick(widget, Qt.MouseButton.LeftButton)
        application.processEvents()

    def back(self) -> None:
        QTest.keyClick(self.window, Qt.Key.Key_Escape)

    def type(self, text: str) -> None:
        edit = self.window.reply.edit
        QTest.keyClicks(edit, text) if text.isascii() else edit.insertPlainText(text)
        QTest.keyClick(edit, Qt.Key.Key_Return)

    def arrived(self, count: int) -> None:
        """The chatbox keeps to a speed limit, so the last message can leave a little later."""
        self.wait_for(lambda: len(self.vrchat.got) >= count)

    def lines(self) -> list[tuple]:
        """For each line in the window: its tag, the words, and the smaller lines under it."""
        application.processEvents()
        return [(line.tag, line.text.replace("\u2028", "\n"), *(note.translate({0x2068: None, 0x2069: None})
                                                                for note, _ in line.notes))
                for line in self.window.view._lines]


RU = dict(reply_translate=True, reply_language="ru")
OWN = "Not translated. Your own words were sent."


class RepliesTest(ProgramCase):
    def translator_ready(self) -> None:
        self.wait_for(lambda: self.window._translation[0] == "ready")

    def test_off_sends_the_words_as_they_are(self) -> None:
        def act() -> None:
            self.assertEqual(self.window.reply.language.text(), "Translate: off")
            self.type("Where are you?")
            self.assertEqual(self.lines(), [("You", "Where are you?")])   # at once
            self.wait_for(lambda: self.vrchat.got)
            self.assertTrue(self.window.translation_notice.isHidden())

        self.run_program(act)
        self.assertEqual([got[1:] for got in self.vrchat.got], [("Where are you?", True)])
        self.assertEqual(Llama.made, [])
        self.prepare.assert_not_called()

    def test_the_person_turns_it_on_and_adds_a_second_language(self) -> None:
        def act() -> None:
            w = self.window
            self.click(w.reply.language)
            self.assertIs(w.pages.currentWidget(), w.replies_page)
            self.click(w.replies_page.on)
            pages = w.reply_language_pages
            self.assertIs(w.pages.currentWidget(), pages["reply_language"])   # nothing was chosen yet
            self.click(pages["reply_language"].rows["ru"])
            self.back()
            self.assertIs(w.pages.currentWidget(), w._main)
            self.assertEqual(w.reply.language.accessibleName(), "To Russian")
            self.assertIn("Your own words are sent for now.", w.translation_notice.text())
            self.translator_ready()
            self.assertTrue(w.translation_notice.isHidden())

            Llama.held = {"Where are you?"}
            self.type("Where are you?")
            self.assertEqual(self.lines(), [("Translating", "Where are you?")])
            Llama.go.set()
            done = ("You", "Где ты?", "You typed: Where are you?", "It means: Where are you now?")
            self.wait_for(lambda: self.lines() == [done])

            self.click(w.reply.language)
            self.click(w.replies_page.second_on)
            self.back()
            self.assertEqual(w.reply.language.accessibleName(), "To Russian + English")
            self.type("Hello my friend")
            self.wait_for(lambda: len(self.lines()[-1]) == 4)
            # The person's own words are the second language, so "You typed" would only repeat them.
            self.assertEqual(self.lines(), [done, ("You", "Привет, мой друг", "Hello my friend",
                                                   "It means: Hi, my friend")])
            self.arrived(2)

        saved = self.run_program(act)
        self.assertEqual(self.vrchat.texts, ["Где ты?", "Привет, мой друг\n(Hello my friend)"])
        self.assertEqual((saved.reply_translate, saved.reply_language, saved.reply_second), (True, "ru", True))
        self.assertEqual(len(Llama.made), 1, "one server does every language")

    def test_when_a_translation_fails_the_own_words_are_sent(self) -> None:
        def act() -> None:
            self.translator_ready()
            self.type("These words are unknown")
            self.wait_for(lambda: self.lines() == [("You", "These words are unknown", OWN)])
            self.type("Hello my friend")   # the next one works again
            self.wait_for(lambda: self.lines()[-1][1] == "Привет, мой друг")
            self.arrived(2)

        self.run_program(act, **RU)
        self.assertEqual(self.vrchat.texts, ["These words are unknown", "Привет, мой друг"])

    def test_without_the_files_of_the_translator(self) -> None:
        def missing(_root, status, _stop, download=False) -> bool:
            status("missing", "The translator needs these downloads.\nmodel")
            return False

        def act() -> None:
            w = self.window
            self.wait_for(lambda: "needs files" in w.translation_notice.text())
            self.type("Hello my friend")
            self.wait_for(lambda: self.lines() == [("You", "Hello my friend", OWN)])
            w.open_settings()
            self.prepare.side_effect = None
            self.click(w.settings_page.repair)
            self.translator_ready()
            self.assertIs(self.prepare.call_args.kwargs["download"], True)
            self.back()
            self.type("Hello my friend")
            self.wait_for(lambda: self.lines()[-1][1] == "Привет, мой друг")
            self.arrived(2)

        self.prepare.side_effect = missing
        self.run_program(act, **RU)
        self.assertEqual(self.vrchat.texts, ["Hello my friend", "Привет, мой друг"])

    def test_a_slow_answer_is_not_awaited_and_comes_too_late(self) -> None:
        def act() -> None:
            self.translator_ready()
            Llama.held = {"Where are you?"}
            with mock.patch.object(app, "REPLY_SECONDS", 0.3):
                self.type("Where are you?")
                self.wait_for(lambda: self.lines() == [("You", "Where are you?", OWN)])
            Llama.go.set()
            self.pause(0.3)
            self.assertEqual(self.lines(), [("You", "Where are you?", OWN)])

        self.run_program(act, **RU)
        self.assertEqual(self.vrchat.texts, ["Where are you?"])

    def test_three_quick_replies_keep_their_order_and_the_speed_limit(self) -> None:
        def act() -> None:
            self.translator_ready()
            Llama.held = {"Where are you?"}
            for text in ("Where are you?", "😂", "I am late"):   # the second one needs no translator
                self.type(text)
            self.pause(0.2)
            self.assertEqual([line[0] for line in self.lines()], ["Translating"] * 3)
            self.assertEqual(self.vrchat.got, [])
            Llama.go.set()
            self.arrived(3)
            self.wait_for(lambda: len(self.lines()[-1]) == 4)
            self.assertEqual([line[1] for line in self.lines()], ["Где ты?", "😂", "Я опаздываю"])

        with mock.patch.multiple(vrchat, MIN_GAP=1.5, MIN_READING=2.0, MAX_READING=6.0):
            self.run_program(act, **RU)
        self.assertEqual(self.vrchat.texts, ["Где ты?", "😂", "Я опаздываю"])
        times = [at for at, _, _ in self.vrchat.got]
        self.assertGreater(min(b - a for a, b in zip(times, times[1:])), 1.4)

    def test_too_long_for_one_message(self) -> None:
        def act() -> None:
            self.translator_ready()
            self.assertIn("before translation", self.window.reply.counter.text())
            self.type(LONG[0])
            self.arrived(2)
            self.wait_for(lambda: self.lines()[0][0] == "You")
            self.assertEqual(self.lines()[0][2:], (f"You typed: {LONG[0]}", "Sent in 2 parts"))

        self.run_program(act, **RU)
        self.assertEqual(" ".join(self.vrchat.texts), LONG[1])
        self.assertEqual([sound for *_, sound in self.vrchat.got], [True, False])

    def test_vrchat_is_not_listening(self) -> None:
        def act() -> None:
            self.translator_ready()
            self.vrchat.close()
            self.type("Where are you?")
            self.wait_for(lambda: self.lines()[0][0] == "Not sent")
            self.assertIn("VRChat did not get your message", self.window.banner.text())

        self.run_program(act, **RU)
        self.assertEqual(self.vrchat.got, [])

    def test_changes_while_a_reply_waits(self) -> None:
        def wait_again() -> None:
            Llama.go.clear()
            Llama.held = {"Where are you?"}
            self.type("Where are you?")
            self.wait_for(lambda: Llama.made[-1].asked[-1][0] == "Where are you?")

        def act() -> None:
            w = self.window
            self.translator_ready()
            wait_again()
            w._change("reply_language", "de")   # it is for the next reply
            Llama.go.set()
            self.wait_for(lambda: self.lines()[-1][1] == "Где ты?")
            self.type("Where are you?")
            self.wait_for(lambda: self.lines()[-1][1] == "Wo bist du?")
            self.assertEqual(len(Llama.made), 1)

            wait_again()
            w._change("reply_translate", False)   # no translator any more, but nothing is lost
            self.wait_for(lambda: self.lines()[-1] == ("You", "Where are you?", OWN))
            self.arrived(3)
            self.assertTrue(w.translation_notice.isHidden())

            w._change("reply_translate", True)
            self.translator_ready()
            wait_again()
            w._change("vrchat", False)   # off means off
            self.wait_for(lambda: self.lines()[-1] == ("Not sent", "Where are you?"))
            Llama.go.set()
            self.pause(0.2)
            w._change("vrchat", True)
            self.translator_ready()
            self.type("Where are you?")
            self.wait_for(lambda: self.lines()[-1][1] == "Wo bist du?")
            self.arrived(4)

        self.run_program(act, **RU)
        self.assertEqual(self.vrchat.texts, ["Где ты?", "Wo bist du?", "Where are you?", "Wo bist du?"])

    def test_the_program_is_closed_while_a_reply_waits(self) -> None:
        def act() -> None:
            self.translator_ready()
            Llama.held = {"Where are you?"}
            self.type("Where are you?")
            self.wait_for(lambda: ("Where are you?", "Russian") in Llama.made[0].asked)

        start = time.monotonic()
        self.run_program(act, **RU)
        self.assertLess(time.monotonic() - start, 7, "it did not wait for the answer")
        self.arrived(1)
        self.assertEqual(self.vrchat.texts, ["Where are you?"])
        self.assertIsNotNone(Llama.made[0].poll(), "the server is still open")


class UpdatesTest(ProgramCase):
    VERSION = "99.1.0-dev"

    def setUp(self) -> None:
        super().setUp()
        self.site = GitHub(self.VERSION)
        self.addCleanup(self.site.server_close)
        self.addCleanup(self.site.shutdown)
        self.addCleanup(self.site.go.set)
        (self.root / "python").mkdir()
        (self.root / "python" / "python.exe").write_bytes(b"not a program")
        self.update = self.root / "update"
        self.helper = mock.Mock(return_value=True)
        for target, values in (
            (app, dict(LOOK_AFTER=30, Updater=lambda root, version, status: updater.Updater(
                root, version, status, self.site.address + "/api", _test=["no program"]))),
            (updater, dict(NOTE_AFTER=0.1)),
            (helper, dict(start_helper=self.helper)),
        ):
            self.enterContext(mock.patch.multiple(target, **values))

    def bar(self) -> str:
        """What the bar on the main page says, "" when it is not there."""
        bar = self.window.update_bar
        return "" if bar.isHidden() else bar.words.text()

    def press(self, name: str) -> None:
        button = self.window.update_bar.buttons[name]
        self.wait_for(button.isEnabled)   # a new button does nothing for a moment
        self.click(button)

    def test_from_the_news_to_the_restart(self) -> None:
        def act() -> None:
            w = self.window
            self.wait_for(self.bar)
            self.assertEqual(self.bar(), f"New version {self.VERSION} is available.")
            self.assertEqual([path for path, _ in self.site.asked], ["/api"], "nothing is downloaded yet")
            self.press("notes")
            self.assertEqual(w.notes_page.notes.text(), "New\n• Faster captions")
            self.back()
            w._change("font_size", 31)
            self.press("update")
            self.wait_for(lambda: "is ready" in self.bar())
            self.type("See you soon")
            self.helper.side_effect = lambda *_: self.assertEqual(self.vrchat.texts, ["See you soon"]) or True
            self.press("restart")

        saved = self.run_program(act, check_updates=True)
        self.helper.assert_called_once_with(self.root, self.VERSION)
        job = json.loads((self.update / helper.JOB).read_text("utf-8"))
        self.assertEqual((job["state"], job["version"], job["old_version"]), ("ready", self.VERSION, __version__))
        self.assertEqual(helper.version_in(self.update / helper.NEW), self.VERSION)
        self.message.warning.assert_not_called()
        self.assertEqual(saved.update_checked, 0, "the next start looks again, until the new version is here")
        self.assertEqual(saved.font_size, 31)
        for _, headers in self.site.asked:
            self.assertEqual(headers["User-Agent"], updater.USER_AGENT)
            self.assertLessEqual(set(headers), {"Host", "User-Agent", "Accept-Encoding", "Connection"})

    def test_cancel_then_later(self) -> None:
        def act() -> None:
            self.site.held = True
            self.wait_for(self.bar)
            self.press("update")
            self.wait_for(lambda: re.search("4[89]%|50%", self.bar()))
            self.press("cancel")
            self.assertEqual(self.bar(), f"New version {self.VERSION} is available.")
            self.site.go.set()
            self.pause(0.3)
            self.assertEqual(self.bar(), f"New version {self.VERSION} is available.", "the old download is really over")
            self.press("update")
            self.wait_for(lambda: "is ready" in self.bar())
            whole = [path for path, headers in self.site.asked if path == "/zip" and "Range" not in headers]
            self.assertEqual(len(whole), 1, "it went on where it stopped")
            self.press("later")
            self.assertEqual(self.bar(), "")
            self.window.open_settings()
            self.assertTrue(self.window.settings_page.update_panel.buttons["restart"].isVisibleTo(self.window))

        self.run_program(act, check_updates=True)
        self.helper.assert_not_called()
        self.assertEqual(len(list(self.update.glob("*.zip"))), 1)

    def test_ignore_and_check_now(self) -> None:
        def act() -> None:
            w = self.window
            self.wait_for(self.bar)
            self.press("ignore")
            self.assertEqual(self.bar(), "")
            w.open_settings()
            self.click(w.settings_page.check_now)
            panel = w.settings_page.update_panel
            self.wait_for(lambda: len(self.site.asked) == 2 and "available" in panel.words.text())
            self.assertEqual(panel.buttons["update"].text(), f"Update to {self.VERSION}")
            self.back()
            self.assertEqual(self.bar(), "")

        saved = self.run_program(act, check_updates=True)
        self.assertEqual(saved.ignored_update, self.VERSION)

        def next_day() -> None:
            self.wait_for(lambda: len(self.site.asked) == 3)
            self.pause(0.2)
            self.assertEqual(self.bar(), "")

        self.run_program(next_day, check_updates=True, ignored_update=self.VERSION)

    def test_problems_are_quiet_until_the_person_asks(self) -> None:
        def act() -> None:
            w, words = self.window, self.window.settings_page.update_panel.words
            self.wait_for(lambda: self.site.asked)
            self.pause(0.2)
            self.assertEqual(self.bar(), "")
            w.open_settings()
            self.click(w.settings_page.check_now)
            self.wait_for(lambda: words.text() == updater.NO_ANSWER)
            self.site.status, self.site.releases = 200, []
            self.click(w.settings_page.check_now)
            self.wait_for(lambda: words.text() == "You have the newest version.")

        self.site.status = 500
        with self.assertLogs("voicecaptions.updater", "WARNING"):
            self.run_program(act, check_updates=True)

    def test_off_asks_nothing(self) -> None:
        self.run_program(lambda: self.pause(0.2))
        self.assertEqual(self.site.asked, [])
        self.assertFalse(self.update.exists())

    def test_the_old_version_tells_that_it_is_back(self) -> None:
        self.update.mkdir()
        helper._leave_note(self.update, self.VERSION, "", "test")

        def act() -> None:
            self.wait_for(self.bar)
            self.assertEqual(self.bar(), helper.FAILED + " You can try again in Settings: press Check now.")
            self.press("close")
            self.assertEqual(self.bar(), "")

        with self.assertLogs("voicecaptions.updater", "WARNING"):
            self.run_program(act)

    def test_an_update_that_cannot_start_is_told(self) -> None:
        def act() -> None:
            self.wait_for(self.bar)
            self.press("update")
            self.wait_for(lambda: "is ready" in self.bar())
            self.press("restart")

        self.helper.return_value = False
        with self.assertLogs("voicecaptions.updater", "WARNING"):
            self.run_program(act, check_updates=True)
        self.message.warning.assert_called_once_with(None, "Voice Captions", app.NOT_UPDATED)
        self.assertFalse((self.update / helper.JOB).exists())

    def test_a_new_version_that_is_closed_quickly_works_too(self) -> None:
        self.update.mkdir()
        helper.save(self.update / helper.JOB, json.dumps({"state": "trying", "version": __version__}))
        self.run_program(lambda: self.pause(0.05))   # long before STARTED_AFTER
        self.assertEqual(helper._marked(helper.folder(self.root)), "started")


if __name__ == "__main__":
    unittest.main()
