"""The problem logs: what is sent, how it is locked, and who can delete and read it. Only servers on this PC are used."""

from __future__ import annotations

import ast
import base64
import hashlib
import http.server
import io
import json
import logging

import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "libs"), str(ROOT), str(ROOT / "tests"), str(ROOT / "tools")]

import read_logs  # noqa: E402
import test_ui  # noqa: E402
from test_ui import pump  # noqa: E402
from voicecaptions import app, locked, problem_log  # noqa: E402
from voicecaptions.events import LogNews  # noqa: E402
from voicecaptions.problem_log import CLOSED, CRASHED, KNOWN, LEFT_OUT, ProblemLog, clean  # noqa: E402
from voicecaptions.settings import Settings  # noqa: E402

PUBLIC, PRIVATE = locked.make_keys()
SECRET = "Robin said hello"   # must never leave


class LockTest(unittest.TestCase):
    def test_only_the_private_key_opens_it(self) -> None:
        box = locked.lock(PUBLIC, b"some words " * 900, "a/0")
        self.assertEqual(locked.unlock(PRIVATE, box, "a/0"), b"some words " * 900)
        self.assertNotIn(b"words", box)
        self.assertNotEqual(box, locked.lock(PUBLIC, b"some words " * 900, "a/0"))
        for key, wrong, name in ((locked.make_keys()[1], box, "a/0"), (PRIVATE, box, "a/1"), (PUBLIC, box, "a/0"),
                                 (PRIVATE, box[:-1] + bytes([box[-1] ^ 1]), "a/0"), (PRIVATE, box[:416], "a/0"),
                                 (PRIVATE, b"", "a/0"), (PRIVATE, b"VCL1" + bytes(900), "a/0"), (PRIVATE, box[1:], "a/0")):
            with self.assertRaises(ValueError):
                locked.unlock(key, wrong, name)

    def test_a_text_without_end(self) -> None:
        self.assertEqual(len(locked.unlock(PRIVATE, locked.lock(PUBLIC, b"x" * locked.LIMIT, "a"), "a")), locked.LIMIT)
        with self.assertRaises(ValueError):
            locked.unlock(PRIVATE, locked.lock(PUBLIC, b"x" * (locked.LIMIT + 1), "a"), "a")
        with mock.patch.object(zlib, "compress", lambda data, _: data), self.assertRaises(ValueError):
            locked.unlock(PRIVATE, locked.lock(PUBLIC, b"not packed", "a"), "a")


def record(module: str, words, *values, error: BaseException | None = None) -> logging.LogRecord:
    info = (type(error), error, error.__traceback__) if error else None
    return logging.LogRecord(f"voicecaptions.{module}", logging.WARNING, "x.py", 1, words, values, info)


class CleanTest(unittest.TestCase):
    def test_every_message_of_the_program(self) -> None:
        """The words of a message are always in the code, never put together with something else."""
        found: dict[str, set[str]] = {}
        for file in (ROOT / "voicecaptions").glob("*.py"):
            for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and isinstance(node.func.value, ast.Name) and node.func.value.id == "log"
                        and node.func.attr != "debug"):
                    if node.func.attr in ("info", "warning", "error", "exception", "critical"):
                        self.assertIsInstance(node.args[0], ast.Constant, f"{file.name}:{node.lineno}")
                        found.setdefault(file.stem, set()).add(node.args[0].value)
        for module, messages in KNOWN.items():
            self.assertLessEqual(set(messages), found[module])

    def test_other_words_are_left_out(self) -> None:
        self.assertEqual(clean(record("audio", "Lost %s: %s", SECRET, OSError(5, SECRET))),
                         f"WARNING audio: Lost {LEFT_OUT}: OSError 5")
        self.assertEqual(clean(record("new", "%s took %.1f s, %d times", SECRET, 1.26, 3)),
                         f"WARNING new: {LEFT_OUT} took 1.3 s, 3 times")
        for words, values in (("%d", (SECRET,)), (SECRET.encode(), ()), ("%(a)s", ({"a": SECRET},)), ("%r", (Path(SECRET),)),
                              ("%s %s", (SECRET,)), ("%s", ([SECRET],))):
            self.assertNotIn("Robin", clean(record("new", words, *values)))

    def test_known_words_have_no_folder(self) -> None:
        for place in (r"C:\Users\Robin Name\x.txt", r"\\server\Robin\x", "C:/Users/Robin", r"%USERPROFILE%\Robin",
                      "/home/Robin", "robin@example.org", r"c:\\Users\\Robin", r"C:\Users\Dan O'Robin\x", r'"C:\a" Robin',
                      r"C:\Users\max@home Robin\ggml.bin"):
            self.assertNotIn("anny", clean(record("speech", "%s", f"bad file {place}")), place)
        started = "Voice Captions 1.11.0-dev | Windows build 26300 | Graphics card: AMD, 20 GB, driver 32.0.32031.5009"
        self.assertEqual(clean(record("app", "started: %s", started)), f"WARNING app: started: {started}")
        with mock.patch.object(problem_log.Path, "home", lambda: Path("C:/Users/Muster")):
            self.assertEqual(problem_log._tidy("error: MUSTER is not here"), "error: (name) is not here")

    def test_the_last_words_of_the_speech_server(self) -> None:
        words = "the speech server %s (exit code %s, graphics memory in use: %.1f GB): %s"
        text = clean(record("speech", words, "ended", 3221226505, 1.24, rf"{SECRET} | ggml_vulkan: device lost C:\Users\Robin | {SECRET}"))
        self.assertEqual(text, "WARNING speech: the speech server ended (exit code 3221226505, graphics memory in use: "
                               "1.2 GB): ggml_vulkan: device lost (folder)")

    def test_an_error_has_places_but_no_words(self) -> None:
        def deep() -> None:
            try:
                open("Z:/no/Robin.txt")
            except OSError as error:
                raise ValueError(SECRET) from error
        try:
            deep()
        except ValueError as error:
            text = clean(record("app", "a worker stopped", error=error))
        self.assertRegex(text, r"a worker stopped \[ValueError at test_problem_log\.py:\d+ test_an_error.* > "
                               r"test_problem_log\.py:\d+ deep \| after FileNotFoundError \d+ at test_problem_log\.py:\d+ deep\]$")
        self.assertNotIn("anny", text)
        self.assertNotIn("\n", text)

    def test_what_is_on(self) -> None:
        text = app.choices(Settings(caption_language="ko", reply_translate=True, reply_language="ja", mic="mic:Robin",
                                    phrases=[SECRET], vrchat_host="10.1.1.1"))
        self.assertIn("translator", text)
        for private in ("ko", "ja", "Korean", "anny", "10."):
            self.assertNotIn(private, text.replace("know", ""))


class Server(http.server.BaseHTTPRequestHandler):
    """Takes everything. `answers`: what it says in place of 201."""

    def do_PUT(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.asked.append((self.command, self.path))
        self.server.saw.append(dict(self.headers))
        code = self.server.answers.pop(0) if self.server.answers else 201
        if code == 201:
            _, id, number = self.path.rsplit("/", 2)
            self.server.logs.setdefault(id, {})[int(number)] = body
            self.server.checks[id] = self.headers["X-Log-Check"]
        self._say(code)

    def do_DELETE(self) -> None:
        self.server.asked.append((self.command, self.path))
        id = self.path.rpartition("/")[2]
        good = hashlib.sha256(self.headers["X-Log-Code"].encode()).hexdigest() == self.server.checks.get(id)
        code = self.server.answers.pop(0) if self.server.answers else 200 if good else 403
        if code == 200:
            self.server.logs.pop(id, None)
        self._say(code)

    def _say(self, code: int) -> None:
        self.send_response(code)
        if code == 302:
            self.send_header("Location", "/elsewhere")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *_) -> None:
        pass


class LogCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root, self.news, self.made = Path(folder.name), [], []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
        self.server.asked, self.server.saw, self.server.logs, self.server.checks, self.server.answers = [], [], {}, {}, []
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.address = f"http://127.0.0.1:{self.server.server_port}/logs"
        self.logger = logging.getLogger("voicecaptions.speech")
        parent = logging.getLogger("voicecaptions")
        self.addCleanup(parent.setLevel, parent.level)
        parent.setLevel(logging.INFO)
        for name, value in (("FIRST", 0.01), ("AGAIN", 0.05)):
            patch = mock.patch.object(problem_log, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(lambda: [self.end(one) for one in self.made])

    def begin(self, on: bool = True, key: str = base64.b64encode(PUBLIC).decode()) -> ProblemLog:
        one = ProblemLog(self.root, self.news.append, self.address, key)
        logging.getLogger("voicecaptions").addHandler(one)
        self.made.append(one)
        one.start(on)
        return one

    def end(self, one: ProblemLog, crash: bool = False) -> None:
        logging.getLogger("voicecaptions").removeHandler(one)
        if crash:
            one._closing = True
            one._wake.set()
        else:
            one.stop()
        if one._thread:
            one._thread.join(5)
            self.assertFalse(one._thread.is_alive())

    def wait_for(self, good) -> None:
        until = time.monotonic() + 8
        while not good():
            self.assertLess(time.monotonic(), until, "too slow")
            time.sleep(0.01)

    def texts(self) -> list[str]:
        """What the owner of the private key can read, one text for each start."""
        return ["".join(locked.unlock(PRIVATE, box, f"{id}/{number}").decode() for number, box in sorted(list(parts.items())))
                for id, parts in list(self.server.logs.items())]

    def files(self) -> list[str]:
        return sorted(path.name for path in (self.root / problem_log.FOLDER).glob("*"))


class SendTest(LogCase):
    def test_nothing_happens_before_the_person_says_yes(self) -> None:
        one = self.begin(on=False)
        self.logger.warning("one request takes %.1f s", 2.0)
        time.sleep(0.2)
        self.end(one)
        self.assertEqual((self.server.asked, self.files()), ([], []))
        one.look()
        self.assertEqual((self.news[0].state, self.news[0].sent), ("Off. Nothing is sent.", 0))

    def test_a_version_without_a_key(self) -> None:
        one = self.begin(key="")
        with mock.patch.object(problem_log, "PUBLIC_KEY", ""):
            one = ProblemLog(self.root, self.news.append, self.address)
        one.start(True)
        one.set_on(True)
        one.delete()
        one.stop()
        self.assertFalse(any(news.possible for news in self.news[-1:]) or one._thread)

    def test_what_the_person_sees_is_what_is_sent(self) -> None:
        one = self.begin(on=False)
        self.logger.warning("one request takes %.1f s", 2.0)
        one.set_on(True)                       # also what was before
        self.wait_for(lambda: self.texts())
        self.logger.error("Lost %s", SECRET)
        self.wait_for(lambda: "Lost" in self.texts()[0])
        self.assertEqual(self.texts()[0], one.text() + "\n")
        first, _, rest = self.texts()[0].partition("\n")
        self.assertRegex(first, r"^Voice Captions [\w.-]+, 20\d\d-\d\d-\d\d$")
        self.assertRegex(rest, r"^\+0\.\d WARNING speech: one request takes 2\.0 s\n")
        self.assertNotIn(SECRET, rest)
        self.wait_for(lambda: "Last part sent at" in self.news[-1].state)
        self.assertEqual(self.news[-1].sent, 1)
        sent = json.dumps(self.server.saw)
        self.assertNotIn(self.made[0]._starts[0].code, sent)       # only its SHA-256
        self.assertIn('"User-Agent": "VoiceCaptions"', sent)
        for name in self.files():                                  # readable on this PC
            self.assertNotIn(b"VCL1", (self.root / problem_log.FOLDER / name).read_bytes())

    def test_each_start_has_its_own_number_and_the_next_one_sends_the_rest(self) -> None:
        one = self.begin()
        self.wait_for(lambda: self.texts())
        self.server.answers = [500] * 1000
        self.logger.warning("the last words")
        self.end(one)
        self.server.answers.clear()
        two = self.begin()
        self.wait_for(lambda: len(self.server.logs) == 2 and self.texts()[0].endswith(CLOSED + "\n"))
        self.assertIn("the last words", self.texts()[0])
        self.assertNotIn(CRASHED, self.texts()[0])
        self.wait_for(lambda: self.files() == sorted([f"{two._now.id}.txt", "sent.json"]))

    def test_after_a_crash(self) -> None:
        one = self.begin()
        self.logger.warning("before the crash")
        self.end(one, crash=True)
        self.begin()
        self.wait_for(lambda: self.texts() and CRASHED in self.texts()[0])
        self.assertIn("before the crash", self.texts()[0])

    def test_turned_off_drops_what_waits(self) -> None:
        self.server.answers = [500] * 1000
        one = self.begin()
        self.wait_for(lambda: "did not take it now" in self.news[-1].state)
        one.set_on(False)
        self.server.answers.clear()
        asked = len(self.server.asked)
        time.sleep(0.2)
        self.assertLessEqual(len(self.server.asked), asked + 1)    # one can be on its way
        self.assertEqual(self.files(), ["sent.json"])
        self.assertFalse(one._now)
        one.set_on(True)                                           # and on again: a new number
        self.wait_for(lambda: one._starts[-1].parts)
        self.assertEqual(len(one._starts), 2)

    def test_a_later_yes_is_only_for_what_comes_after_it(self) -> None:
        one = self.begin()
        self.logger.info("graphics cards: %s; used: %s", "AMD X", "AMD X")
        self.logger.info("a message was spoken; VRChat: level %s, muted %s", 0.31, True)   # not a problem: never sent
        self.logger.warning("before it")
        self.wait_for(lambda: self.texts() and "before it" in self.texts()[0])
        self.server.answers = [500] * 1000
        self.logger.warning("not sent yet")
        with one._path(one._now).open("rb"):                       # Windows cannot delete it now
            one.set_on(False)
            self.logger.warning("while it was off")
            self.server.answers.clear()
            one.set_on(True)
            self.logger.warning("after it")
            self.wait_for(lambda: len(self.server.logs) == 2 and "after it" in self.texts()[1])
        for words in ("before it", "not sent yet", "while it was off", "spoken"):
            self.assertNotIn(words, self.texts()[1])
        self.assertIn("graphics cards: AMD X; used: AMD X", self.texts()[1])
        self.assertNotIn("not sent yet", self.texts()[0])
        self.assertNotIn("spoken", self.texts()[0])
        self.wait_for(lambda: self.files() == sorted([f"{one._now.id}.txt", "sent.json"]))

    def test_a_file_that_is_in_use_never_stops_the_program(self) -> None:
        self.server.answers = [500] * 1000
        one = self.begin()
        self.wait_for(lambda: one._starts[0].tried)
        path = one._path(one._starts[0])
        with path.open("rb"):
            one.set_on(False)
            self.assertEqual(self.news[-1].state, "Off. Nothing is sent.")
            self.end(one)
            self.end(self.begin(on=False))
            self.assertTrue(path.exists())
        self.end(self.begin(on=False))
        self.assertFalse(path.exists())

    def test_a_server_that_refuses_for_some_time(self) -> None:
        self.server.answers = [403, 404, 429, 503]
        one = self.begin()
        self.logger.warning("before it")
        self.wait_for(lambda: "did not take it now" in self.news[-1].state)
        self.wait_for(lambda: self.texts() and "before it" in self.texts()[0])   # nothing is lost
        self.assertTrue(self.texts()[0].startswith("Voice Captions"))
        self.assertEqual(one._starts[0].tried > 0, True)

    def test_a_crash_after_steamvr_was_closed(self) -> None:
        one = self.begin()
        self.logger.warning("SteamVR was closed")
        self.end(one, crash=True)
        self.begin()
        self.wait_for(lambda: self.texts() and CRASHED in self.texts()[0])

    def test_delete(self) -> None:
        self.end(self.begin())
        one = self.begin()
        self.wait_for(lambda: one._starts[-1].parts and len(self.server.logs) >= 1)
        count = len([start for start in one._starts if start.tried])
        one.delete()
        self.assertTrue(self.news[-1].deleting or not self.news[-1].sent)
        self.wait_for(lambda: self.news[-1].state == "Your logs are deleted. Nothing is sent.")
        self.assertEqual((self.server.logs, self.news[-1].sent, one._on), ({}, 0, False))
        self.assertEqual(sum(method == "DELETE" for method, _ in self.server.asked), count)
        self.assertEqual(self.files(), ["sent.json"])

    def test_delete_without_internet(self) -> None:
        one = self.begin()
        self.wait_for(lambda: one._starts[0].parts)
        self.server.answers = [503]
        one.delete()
        self.wait_for(lambda: "are not deleted yet" in self.news[-1].state)
        self.wait_for(lambda: not self.server.logs and self.news[-1].sent == 0)   # it tries again by itself

    def test_on_again_while_the_old_logs_are_not_deleted(self) -> None:
        one = self.begin()
        self.wait_for(lambda: one._starts[0].parts)
        ask = ProblemLog._ask
        with mock.patch.object(ProblemLog, "_ask", lambda self, method, *more: 503 if method == "DELETE" else ask(self, method, *more)):
            one.delete()
            one.set_on(True)
            self.wait_for(lambda: self.news[-1].state.startswith("On. Last part")
                          and self.news[-1].state.endswith("Your old logs are not deleted yet. The program tries again later."))
        self.wait_for(lambda: len(self.server.logs) == 1 and not any(start.delete for start in one._starts))
        one.look()
        self.assertNotIn("old logs", self.news[-1].state)

    def test_the_pc_never_forgets_a_log_before_the_server(self) -> None:
        day, moved, real = 24 * 3600, [0], time.time
        with mock.patch.object(problem_log.time, "time", lambda: real() + moved[0]):
            self.server.answers = [503]
            one = self.begin()
            self.wait_for(lambda: one._starts[0].tried and not self.server.answers)
            self.server.answers = [503] * 1000
            self.end(one)
            moved[0] = 20 * day                                    # only now the server takes it, for 30 days
            self.server.answers.clear()
            one = self.begin()
            self.wait_for(lambda: len(self.server.logs) == 2 and one._now.parts)
            self.end(one)
            moved[0] = 32 * day
            one = self.begin(on=False)
            self.assertEqual(self.news[-1].sent, 2)
            one.delete()
            self.wait_for(lambda: self.news[-1].state == "Your logs are deleted. Nothing is sent.")
            self.assertEqual(self.server.logs, {})

    def test_the_wish_to_delete_is_not_lost(self) -> None:
        self.end(self.begin())
        one = self.begin()
        self.wait_for(lambda: len(self.server.logs) == 2 and one._now.parts)
        self.server.answers = [500] * 1000
        one.delete()
        self.end(one)
        self.server.answers.clear()
        self.begin(on=False)                                       # nobody presses the button again
        self.assertTrue(any(news.state == "Deleting your logs." for news in self.news[-3:]))
        self.wait_for(lambda: not self.server.logs and self.news[-1].sent == 0)

    def test_a_server_that_never_takes_it(self) -> None:
        one = self.begin()
        self.wait_for(lambda: one._starts[0].parts)
        self.server.answers = [413, 302, 400]
        for _ in range(3):
            self.logger.warning("more")
            time.sleep(0.1)
        self.end(one)
        self.assertLess(len(self.server.asked), 12)                # not again and again
        self.assertFalse(any("elsewhere" in path for _, path in self.server.asked))

    def test_it_stays_small(self) -> None:
        one = self.begin()
        for number in range(200):
            self.logger.warning("the same %d", number)
        self.assertEqual(one.text().count("the same"), problem_log.SAME)
        self.assertIn("(it is not written again)", one.text())
        with mock.patch.object(problem_log, "SAME", 10 ** 9):
            for number in range(problem_log.LINES + 500):
                self.logger.warning("%s" + "long words " * 30, SECRET)
        self.wait_for(lambda: one._starts[0].sent == one._path(one._starts[0]).stat().st_size)
        self.assertLessEqual(len(one.text().splitlines()), problem_log.LINES + 1)
        for box in self.server.logs[one._starts[0].id].values():
            self.assertLess(len(box), 64 * 1024)
        self.end(one)
        self.assertTrue(one.text().endswith(CLOSED))

    def test_old_and_broken_files(self) -> None:
        folder = self.root / problem_log.FOLDER
        folder.mkdir()
        def item(n: int, begun: float, **more) -> dict:
            return {"id": f"{n:032x}", "code": f"{n:064x}", "begun": begun, "sent": 0, "parts": 1, "tried": begun, "delete": False} | more
        now = time.time()
        (folder / "sent.json").write_text(json.dumps(
            [item(1, now - problem_log.KEEP - 5), item(2, now + 9e6), item(3, now - 60),
             item(4, now - problem_log.KEEP - 5, tried=now - 9e5)]), encoding="utf-8")   # the server has 4 for some days more
        (folder / f"{5:032x}.txt").write_text("nothing knows this text any more")
        (folder / "mine.txt").write_text("not from this program")
        one = self.begin()
        self.assertEqual([int(start.id, 16) for start in one._starts[:-1]], [2, 3, 4])
        self.assertFalse((folder / f"{5:032x}.txt").exists())
        self.assertTrue((folder / "mine.txt").exists())
        self.end(one)
        for text in ("", "[]", "{}", "[5]", '[{"id": "../../x"}]', json.dumps([item(4, "x")]),
                     json.dumps([item(4, now, id="../settings")]), json.dumps([item(4, now, sent="0")])):
            (folder / "sent.json").write_text(text, encoding="utf-8")
            one = self.begin()
            self.assertEqual(len(one._starts), 1, text)
            self.end(one)
        (folder / "sent.json").unlink()
        shutil.rmtree(folder)
        folder.write_text("a file where the folder should be")   # nothing can be saved: the program still runs
        one = self.begin()
        self.logger.warning("x")
        self.end(one)

    def test_it_never_waits_for_the_server(self) -> None:
        with mock.patch.object(ProblemLog, "_ask", lambda *_: time.sleep(0.5) or 0):
            one = self.begin()
            time.sleep(0.05)
            begin = time.monotonic()
            self.logger.warning("x")
            one.set_on(False)
            one.look()
            one.stop()
            self.assertLess(time.monotonic() - begin, 0.3)
            one._thread.join(5)


@unittest.skipUnless(shutil.which("node"), "needs Node.js")
class WholeWayTest(LogCase):
    """The program, the real server code, and the tool of the developer."""

    def test_from_a_problem_to_the_list(self) -> None:
        keys = self.root / "keys"
        public = read_logs.make(keys)
        node = subprocess.Popen([shutil.which("node"), str(ROOT / "log-server" / "local.mjs"), read_logs.read_check(keys)],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=0x08000000)
        self.addCleanup(node.stdout.close)
        self.addCleanup(node.wait)
        self.addCleanup(node.kill)
        self.address = f"http://127.0.0.1:{int(node.stdout.readline())}/voicecaption/v1/logs"
        for number in range(3):
            one = self.begin(key=public)
            self.logger.warning("one request takes %.1f s", 2.0 + number)
            self.logger.info("graphics cards: %s; used: %s", "AMD X, NVIDIA Y", "AMD X")
            self.wait_for(lambda: one._now.parts and one._now.sent == one._path(one._now).stat().st_size)
            self.end(one, crash=number == 0)
        one = self.begin(key=public)
        self.wait_for(lambda: len(self.files()) == 2 and one._now.parts)
        reader = read_logs.Reader(keys, self.address)
        logs = {id: reader.log(id) for id in reader.ids()}
        text = read_logs.summary(logs.items())
        self.assertIn("4 starts of the program in the last 30 days. 1 did not end normally.", text)
        self.assertRegex(text, r"\n3 starts: WARNING speech: one request takes [234]\.0 s\n")
        self.assertIn("Graphics cards: AMD X (3)", text)
        read_logs.main(["backup", str(keys), str(self.root)])      # a new PC: the old logs can be read with the copy
        read_logs.restore(self.root / "voice-captions-private-key.bin", self.root / "new")
        with self.assertRaises(SystemExit):
            read_logs.restore(ROOT / "README.md", self.root / "other")
        new = read_logs.Reader(self.root / "new", self.address)
        self.assertNotEqual(new._password, reader._password)
        new._password = reader._password
        self.assertEqual(dict(new.logs(read_logs.Counter())), logs)
        reader.delete(min(logs))
        self.assertEqual(len(reader.ids()), 3)
        with self.assertRaises(read_logs.urllib.error.HTTPError) as wrong:
            reader._password = "wrong"
            reader.ids()
        self.assertEqual(wrong.exception.code, 401)
        wrong.exception.close()
        one.delete()
        self.wait_for(lambda: self.news[-1].state.startswith("Your logs are deleted"))
        self.assertLessEqual(len(new.ids()), 0)


class ToolTest(unittest.TestCase):
    def test_the_keys(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name, "keys")
            public = base64.b64decode(read_logs.make(folder))
            private = read_logs._open(folder, read_logs.PRIVATE)
            self.assertEqual(locked.unlock(private, locked.lock(public, b"x", "a"), "a"), b"x")
            self.assertNotIn(private[-100:], (folder / read_logs.PRIVATE).read_bytes())   # Windows has locked the file
            with self.assertRaises(SystemExit):
                read_logs.make(folder)
            Path(name, ".git").mkdir()
            with self.assertRaises(SystemExit):
                read_logs.make(Path(name, "other"))
            self.assertRegex(read_logs.read_check(folder), r"^[0-9a-f]{64}$")

    def test_strange_logs(self) -> None:
        text = read_logs.summary({"a": [], "b": ["\x1b[2J ERROR"], "c": ["Voice Captions 1.0; rm -rf, x", "+1.0 ERROR x: 5 of 7"],
                                  "d": ["Voice Captions 1.11.0-dev, 2027-01-01", "+2.5 ERROR x: 6 of 9", "+3 ERROR x: 1 of 2"]}.items())
        self.assertIn("2 starts: ERROR x: 5 of 7", text)
        self.assertIn("unknown version (3), 1.11.0-dev (1)", text)
        self.assertIn("No problems.", read_logs.summary([]))

    def test_very_long_logs_and_a_server_with_errors(self) -> None:
        public, private = PUBLIC, PRIVATE
        reader = read_logs.Reader.__new__(read_logs.Reader)
        reader._private = private
        def package(id: str, number: int, text: str) -> bytes:
            box = locked.lock(public, text.encode(), f"{id}/{number}")
            return read_logs.struct.pack(">HI", number, len(box)) + box
        with self.assertRaises(ValueError):                        # a stranger can lock a text that is too big
            locked.unlock(private, locked.lock(public, b"\n" * (locked.LIMIT + 1), "a/0"), "a/0")
        for text in (b"x" * locked.LIMIT, bytes(n * 7919 % 251 for n in range(locked.LIMIT)), b"line\n" * (locked.LIMIT // 5)):
            self.assertEqual(locked.unlock(private, locked.lock(public, text, "a/0"), "a/0"), text)   # as big as allowed
        long = "".join(f"{n}\n" for n in range(6000))
        answers = {"": [{"id": f"{n:032x}", "name": f"log:{n}"} for n in range(3)], "?after=log:2": [],
                   f"/{0:032x}": b"".join(package(f"{0:032x}", n, long) for n in range(3))}
        def get(path: str, method: str = "GET") -> bytes:
            if path not in answers:
                raise read_logs.urllib.error.HTTPError("", 404 if path.endswith("1") else 429, "", None, None)
            return answers[path] if type(answers[path]) is bytes else json.dumps(answers[path]).encode()
        reader._get, failed = get, read_logs.Counter()
        logs = dict(reader.logs(failed))
        self.assertEqual([len(lines) for lines in logs.values()], [read_logs.LINES + 1])
        self.assertIn("left out", logs[f"{0:032x}"][-1])
        self.assertEqual(failed, {"error 429": 1})                 # 404: it was deleted a moment ago
        answers[""] = [{"id": f"{n:032x}", "name": "log:2"} for n in range(20)]
        errors = [OSError(), read_logs.http.client.IncompleteRead(b""), None, *[TimeoutError()] * 9]
        def bad(path: str, method: str = "GET") -> bytes:
            if not path.startswith("/"):
                return get(path)
            if error := errors.pop(0):
                raise error
            return answers[f"/{0:032x}"]
        reader._get, failed = bad, read_logs.Counter()
        self.assertEqual(len(list(reader.logs(failed))), 1)        # one short problem does not lose the others
        self.assertEqual((failed["TimeoutError"], len(errors)), (5, 4))   # but it does not try for ever

    def test_the_reading_tool_waits_when_the_server_is_busy(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        keys = Path(folder.name, "keys")
        read_logs.make(keys)
        busy = lambda: urllib.error.HTTPError("", 429, "", {}, io.BytesIO())
        for answers, waits in (([busy(), busy(), io.BytesIO(b"[]")], [6, 11]), ([busy() for _ in range(4)], [6, 11, 11])):
            with mock.patch("urllib.request.urlopen", side_effect=answers), mock.patch("time.sleep") as sleep:
                if len(answers) == 3:
                    self.assertEqual(read_logs.Reader(keys).ids(), [])
                else:
                    with self.assertRaises(urllib.error.HTTPError):
                        read_logs.Reader(keys).ids()
                self.assertEqual([one.args[0] for one in sleep.call_args_list], waits)

    def test_nothing_secret_is_in_the_program(self) -> None:
        self.assertTrue(problem_log.ADDRESS.startswith("https://"))
        if problem_log.PUBLIC_KEY:
            self.assertTrue(base64.b64decode(problem_log.PUBLIC_KEY).startswith(b"RSA1"))   # the public kind
        config = (ROOT / "log-server" / "cloudflare.config.ts").read_text(encoding="utf-8")
        self.assertIn("observability: { logs: { enabled: false, invocationLogs: false }, traces: { enabled: false } }", config)
        self.assertIn("READ_CHECK: bindings.secret()", config)     # only its name, never the value
        self.assertNotRegex(config, r"[0-9a-f]{32}")               # no account ID, no check


class PageTest(test_ui.WindowCase):
    def test_it_is_only_there_when_the_version_can_send(self) -> None:
        w = self.make()
        w.open_settings()
        pump()
        self.assertFalse(w.settings_page.logs_card.isVisible())
        w.show_problem_log(LogNews(True, "Off. Nothing is sent."))
        pump()
        self.assertTrue(w.settings_page.logs_card.isVisible())
        self.assertEqual(w.settings_page.logs.note, "Off")

    def test_yes_and_no(self) -> None:
        for width in (400, 900):
            w = self.make(width, 500)
            asked = []
            w.look_logs.connect(lambda: asked.append("look"))
            w.delete_logs.connect(lambda: asked.append("delete"))
            w.show_problem_log(LogNews(True, "Off. Nothing is sent."))
            w.open_settings()
            self.click(w.settings_page.logs)
            page = w.log_page
            self.assertIs(w.pages.currentWidget(), page)
            self.assertEqual((asked, page.on.isChecked(), page.remove.isEnabled(), page.text.isVisible()),
                             (["look"], False, False, False))
            self.assertLessEqual(page.content.width(), page.area.viewport().width())
            self.click(page.on)
            self.assertTrue(w.settings.send_logs and w.changes[-1].send_logs)
            self.assertEqual(w.settings_page.logs.note, "On")
            w.show_problem_log(LogNews(True, "On.", 2, "\n".join(f"line {n} " + "x" * 90 for n in range(300))))
            self.click(page.show_text)
            self.assertIn("line 299", page.text.text())
            self.assertNotIn("line 99 ", page.text.text())
            self.assertLessEqual(page.content.width(), page.area.viewport().width())
            self.click(page.remove)
            self.assertEqual((asked[-1], w.settings.send_logs, page.on.isChecked()), ("delete", False, False))
            w.show_problem_log(LogNews(True, "Deleting your logs.", 2, deleting=True))
            self.assertTrue(page.on.isEnabled())                   # "off" and "on" are always possible
            self.assertFalse(page.remove.isEnabled())
            page.back.emit()
            self.assertIs(w.pages.currentWidget(), w.settings_page)

    def test_the_page_says_the_important_things(self) -> None:
        w = self.make()
        words = " ".join(label.text() for label in w.log_page.findChildren(ui_label()))
        for needed in ("off until you turn it on", "Claude, an AI", "Cloudflare", "30 days", "DannyDISC", "internet address",
                       "Captions, your typed words", "delete your logs"):
            self.assertIn(needed, words)


def ui_label():
    from PySide6.QtWidgets import QLabel
    return QLabel


if __name__ == "__main__":
    unittest.main()
