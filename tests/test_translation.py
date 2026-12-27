"""Offline tests with fabricated text, mock outputs and no audio or windows."""
from __future__ import annotations

import inspect
import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "libs"), str(ROOT)]

from voicecaptions import app, translation
from voicecaptions.events import Caption
from voicecaptions.languages import CAPTION_LANGUAGES
from voicecaptions.settings import Settings


def reply(content, reason="stop"):
    return {"choices": [{"finish_reason": reason, "message": {"content": content}}]}


def judge(source, answer, code="fr", kind="reply"):
    """What the program makes of this answer from the model."""
    prepared, tags = translation._protect(source, kind)
    return translation._restore(source, prepared, tags, code, reply(answer), kind)


class FakeServer:
    """Stands in for the process of llama-server.exe. A small web server inside this test, no program."""

    made = []

    def __init__(self, args, env=None, **_):
        self.code, self.healthy, self.asked = None, True, []
        self.args, self.key = args, env["LLAMA_API_KEY"]
        self.made.append(self)
        process = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def answer(self, data):
                right = self.headers.get("Authorization") == "Bearer " + process.key
                self.send_response(200 if right and data else 500)
                self.end_headers()
                self.wfile.write(json.dumps(data).encode())

            def do_GET(self):
                self.answer({"status": "ok"} if process.healthy else None)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                text = body["messages"][0]["content"].split("\n\n", 1)[1]
                process.asked.append(text)
                if text == "crash":
                    process.code = 1
                    return  # the connection closes without an answer
                if text.startswith("slow"):
                    process.healthy = process.healthy and text != "slow and dead"
                    time.sleep(0.5)
                self.answer(None if text == "broken" else reply(text + " oui"))

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, *_):
                pass  # the program did not wait for a slow answer

        self.server = Server(("127.0.0.1", int(args[args.index("--port") + 1])), Handler)
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def poll(self):
        return self.code

    def kill(self):
        self.code = 1

    def wait(self, timeout=None):
        self.server.shutdown()
        self.server.server_close()
        return self.code


class LanguageTests(unittest.TestCase):
    def test_choices_and_older_settings(self):
        self.assertEqual(len(CAPTION_LANGUAGES), 102)
        self.assertEqual(CAPTION_LANGUAGES["ko"], "Korean")
        self.assertEqual(CAPTION_LANGUAGES["fr"], "French")
        self.assertNotIn("auto", CAPTION_LANGUAGES)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "settings.json")
            for code in (None, [], "auto", "unknown"):
                path.write_text(json.dumps(dict(language="de", caption_language=code)))
                self.assertEqual(Settings.load(path), Settings(language="de"))
            path.write_text('{"language":"ko"}')
            self.assertEqual(Settings.load(path), Settings(language="ko"))
            saved = Settings(language="de", caption_language="ko")
            saved.save(path)
            self.assertEqual(Settings.load(path), saved)

    def test_only_a_user_message_no_system_no_history(self):
        t = translation.Translator(ROOT, mock.Mock())
        with mock.patch.object(t, "_request", return_value=reply("좋은 아침!")) as call:
            self.assertEqual(t._translate("Good morning!", "ko"), "좋은 아침!")
            path, body, _ = call.call_args.args
            self.assertEqual(path, "/v1/chat/completions")
            self.assertEqual(len(body["messages"]), 1)
            message = body["messages"][0]
            self.assertEqual(message["role"], "user")
            self.assertIn("into Korean", message["content"])
            self.assertTrue(message["content"].endswith("\n\nGood morning!"))
            self.assertEqual(body["temperature"], 0)
            self.assertFalse(body["cache_prompt"])

    def test_two_languages_need_the_chinese_prompt(self):
        t = translation.Translator(ROOT, mock.Mock())
        for code, name in (("zh-TR", "繁体中文"), ("kk", "哈萨克语")):
            with mock.patch.object(t, "_request", return_value=reply("x")) as call:
                t._translate("Good morning!", code)
            prompt = call.call_args.args[1]["messages"][0]["content"]
            self.assertIn(name, prompt)
            self.assertTrue(prompt.endswith("\n\nGood morning!"))

    def test_a_slow_answer_is_not_a_failure(self):
        engine = translation.Translator(ROOT, mock.Mock())
        with mock.patch.object(engine, "_request", return_value=reply("Bonjour")) as request:
            self.assertEqual(engine._translate("Hello", "fr"), "Bonjour")
        self.assertGreaterEqual(request.call_args.args[2], 8)
        self.assertGreaterEqual(translation._LANES["caption"].wait, 4)

    def test_three_failures_and_no_words_in_the_log(self):
        news = []
        engine = translation.Translator(ROOT, lambda *event: news.append(event))
        with mock.patch.object(translation.files, "prepare", return_value=True), \
                mock.patch.object(engine, "_serve", side_effect=TimeoutError("private words")), \
                mock.patch.object(engine._stop, "wait"), self.assertLogs("voicecaptions.translation") as logs:
            engine._run(False)
        self.assertEqual(len(logs.output), 3)
        self.assertIn("TimeoutError", logs.output[0])
        self.assertNotIn("private", " ".join(logs.output))
        self.assertEqual(news[-1][0], "error")
        for _, message in news:  # replies can be the only user, so no message may speak of captions
            self.assertNotRegex(message, "(?i)caption|english")


class ServerTests(unittest.TestCase):
    """The real worker with a server that this test controls."""

    def setUp(self):
        FakeServer.made = []
        self.news = []
        for target, name, value in (
            (translation.subprocess, "Popen", FakeServer), (translation, "_TiedProcesses", mock.Mock()),
            (translation.files, "prepare", mock.Mock(return_value=True)), (translation, "_ANSWER_SECONDS", 0.25),
            (translation.Translator, "_device", mock.Mock(return_value="Vulkan0")),
        ):
            self.enterContext(mock.patch.object(target, name, value))
        self.t = translation.Translator(ROOT, lambda *event: self.news.append(event))
        wait = self.t._stop.wait
        self.enterContext(mock.patch.object(self.t._stop, "wait", lambda seconds=None: wait(min(seconds, 0.05))))
        self.addCleanup(self.t.stop)
        self.t.start()
        self.wait_for(lambda: self.t.ready)

    def wait_for(self, check, seconds=8):
        end = time.monotonic() + seconds
        while not check():
            self.assertLess(time.monotonic(), end, "too late")
            time.sleep(0.01)

    def ask(self, text, kind="reply", language="fr"):
        done = mock.Mock()
        self.assertTrue(self.t.submit(text, language, done, kind))
        return done

    def answer(self, text, **more):
        done = self.ask(text, **more)
        self.wait_for(lambda: done.called)
        done.assert_called_once()
        return done.call_args.args[0]

    def test_one_server_for_every_language(self):
        for language in ("fr", "en", "es", "sr"):
            self.assertEqual(self.answer("Hello", language=language), "Hello oui")
        self.assertEqual(len(FakeServer.made), 1)
        self.assertEqual(self.news, [("waiting", "Starting the translator."), ("ready", "The translator is ready.")])

    def test_the_server_is_private(self):
        args = FakeServer.made[0].args
        for part in ("--offline", "--log-disable", "--no-ui", "--no-agent", "--no-slots", "--no-cache-prompt"):
            self.assertIn(part, args)
        self.assertEqual(args[args.index("--host") + 1], "127.0.0.1")
        self.assertGreaterEqual(len(self.t._key), 32)
        self.assertNotIn(self.t._key, args)
        self.t._key = "wrong"
        with self.assertRaises(ValueError):
            self.t._request("/v1/models")

    def test_replies_go_first_then_captions_then_checks(self):
        with self.assertLogs("voicecaptions.translation"):  # about the slow one
            self.ask("slow", "caption")
            self.wait_for(lambda: "slow" in FakeServer.made[0].asked)
            done = [self.ask(text, text.split()[0]) for text in (
                "check a", "caption a", "reply a", "check b", "caption b", "reply b")]
            self.wait_for(lambda: all(each.called for each in done))
        self.assertEqual(FakeServer.made[0].asked[2:],
                         ["reply a", "reply b", "caption a", "caption b", "check a", "check b"])

    def test_the_time_of_each_answer_is_told(self):
        """For a problem report. A request without an answer says nothing about the usual time."""
        took = []
        self.t.took = took.append
        with self.assertLogs("voicecaptions.translation"):
            for text in ("Hello", "broken", "slow", "Hello"):
                self.answer(text)
            self.assertIsNone(self.answer("I am very late", language="ko"))   # not Korean, but it took its time
        self.wait_for(lambda: len(took) == 3)
        self.assertTrue(all(0 < seconds < 0.25 for seconds in took), took)
        self.t.took = mock.Mock(side_effect=RuntimeError)   # the window is closed
        self.answer("Hello")
        self.assertEqual(self.answer("Hello"), "Hello oui")

    def test_one_slow_or_broken_request_keeps_the_server(self):
        with self.assertLogs("voicecaptions.translation") as logs:
            for text in ("slow", "broken", "Hello", "slow", "slow"):
                self.assertEqual(self.answer(text), "Hello oui" if text == "Hello" else None)
        self.assertEqual(self.answer("Hello"), "Hello oui")
        self.assertEqual(len(FakeServer.made), 1)
        self.assertIn("TimeoutError", logs.output[0])
        self.assertNotIn("slow", " ".join(logs.output))

    def replaced_after(self, *texts):
        """A new server starts, and all requests that waited for the old one get their one callback."""
        with self.assertLogs("voicecaptions.translation"):
            waiting = [self.ask(text) for text in texts] + [self.ask("later", kind) for kind in ("caption", "check")]
            self.wait_for(lambda: len(FakeServer.made) == 2 and self.t.ready)
        for done in waiting:
            done.assert_called_once_with(None)
        self.assertEqual([state for state, _ in self.news], ["waiting", "ready", "waiting", "waiting", "ready"])
        self.assertEqual(self.answer("Hello"), "Hello oui")

    def test_a_dead_server_is_replaced(self):
        self.replaced_after("slow and dead")

    def test_a_crash(self):
        self.replaced_after("crash")

    def test_a_hanging_server_that_says_it_is_well_is_replaced(self):
        self.replaced_after(*["slow"] * translation._BAD_IN_A_ROW)

    def test_stop_answers_everything_once(self):
        waiting = [self.ask("slow"), self.ask("a"), self.ask("b", "caption"), self.ask("c", "check")]
        self.wait_for(lambda: "slow" in FakeServer.made[0].asked)
        self.t.stop()
        for done in waiting:
            done.assert_called_once_with(None)
        self.assertFalse(self.t.ready)
        late = mock.Mock()
        for text in ("Hello", "123"):
            self.assertFalse(self.t.submit(text, "fr", late, "reply"))
        late.assert_not_called()

    def test_old_requests_get_no_answer(self):
        lanes = {kind: rule._replace(wait=0.1) for kind, rule in translation._LANES.items()}
        with mock.patch.dict(translation._LANES, lanes), self.assertLogs("voicecaptions.translation"):
            waiting = [self.ask("slow"), self.ask("a"), self.ask("b", "caption"), self.ask("c", "check")]
            self.wait_for(lambda: waiting[-1].called)
        for done in waiting:
            done.assert_called_once_with(None)
        self.assertNotIn("a", FakeServer.made[0].asked)
        self.assertEqual(len(FakeServer.made), 1)

    def test_a_second_language_may_wait_longer(self):
        lanes = {"caption": translation._LANES["caption"]._replace(wait=0.1), "caption+": translation._LANES["caption+"]}
        with mock.patch.dict(translation._LANES, lanes), self.assertLogs("voicecaptions.translation"):
            slow, first, second = self.ask("slow"), self.ask("b", "caption"), mock.Mock()
            self.assertTrue(self.t.submit("b", "ko", second, "caption", True))
            self.wait_for(lambda: second.called)
        first.assert_called_once_with(None)
        self.assertIn("b", FakeServer.made[0].asked)

    def test_an_error_in_a_callback_does_not_stop_the_worker(self):
        self.t.submit("Hello", "fr", mock.Mock(side_effect=RuntimeError), "reply")
        self.assertEqual(self.answer("Hello"), "Hello oui")

    def test_a_callback_can_ask_again(self):
        second = mock.Mock()
        self.t.submit("Hello", "fr", lambda text: self.t.submit(text, "en", second, "check"), "reply")
        self.wait_for(lambda: second.called)
        second.assert_called_once_with("Hello oui oui")


class LaneTests(unittest.TestCase):
    def setUp(self):
        self.t = translation.Translator(ROOT, mock.Mock())
        self.t._ready = True

    def test_what_is_not_accepted(self):
        done = mock.Mock()
        for text in ("", "  ", "X" * 1500, "Use [X1]"):
            self.assertFalse(self.t.submit(text, "ko", done))
        for code in ("", "auto", "--help", "xx"):
            self.assertFalse(self.t.submit("Hi!", code, done))
        self.assertFalse(self.t.submit("Hi!", "ko", done, "other"))
        self.t._ready = False
        self.assertFalse(self.t.submit("Hi!", "ko", done))
        done.assert_not_called()

    def test_limits(self):
        waiting = mock.Mock()
        for kind, size, extra in (("reply", 8, False), ("reply", 8, True), ("caption", 4, False)):
            for _ in range(size):
                self.assertTrue(self.t.submit("Hello", "en", waiting, kind, extra))
            self.assertFalse(self.t.submit("More", "en", waiting, kind, extra))
        waiting.assert_not_called()
        checks = [mock.Mock() for _ in range(3)]
        for done in checks:
            self.assertTrue(self.t.submit("Hello", "en", done, "check"))
        checks[0].assert_called_once_with(None)  # the oldest makes room
        checks[1].assert_not_called()
        self.t.stop()
        self.assertEqual(waiting.call_count, 20)
        for done in checks:
            done.assert_called_once_with(None)

    def test_live_words_wait_for_all_others_and_only_the_newest_stay(self):
        old, new = mock.Mock(), mock.Mock()
        self.assertTrue(self.t.submit("I am", "ko", old, "live"))
        self.assertTrue(self.t.submit("I am here", "ko", new, "live"))
        old.assert_called_once_with(None)
        for kind in ("check", "caption", "reply"):
            self.assertTrue(self.t.submit("Hello", "ko", mock.Mock(), kind))
        self.assertEqual([(r.kind, r.text) for r in iter(self.t._next, None)],
                         [("reply", "Hello"), ("caption", "Hello"), ("check", "Hello"), ("live", "I am here")])

    def test_late_live_words_do_not_restart_the_translator(self):
        process, done, self.t._translate = mock.Mock(), mock.Mock(), mock.Mock(side_effect=TimeoutError)
        process.poll.return_value = None
        for number in range(6):
            self.t.submit(f"word {number}", "ko", done, "live")
            process.poll.side_effect = [None, 1]
            self.t._work(process)
        self.assertEqual(done.call_args_list, [mock.call(None)] * 6)
        self.assertGreater(self.t.live_seconds, 1.5)
        self.assertEqual(self.t._translate.call_args.args[2:], ("caption", 2.0))   # as for a finished line, but shorter

    def test_the_first_language_of_every_line_goes_first(self):
        gone = []
        for number in range(6):   # nothing is refused: the oldest second languages make room
            self.assertTrue(self.t.submit(f"line {number}", "ko", lambda text, n=number: gone.append((n, text)),
                                          "caption", True))
        self.assertEqual(gone, [(0, None), (1, None)])
        for kind, language, extra in (("check", "en", False), ("caption", "fr", False), ("reply", "ko", True),
                                      ("reply", "ru", False), ("reply", "en", False)):
            self.assertTrue(self.t.submit("Hello", language, mock.Mock(), kind, extra))
        self.assertFalse(self.t.submit("Hello", "ko", mock.Mock(), "check", True))
        order = [(request.kind, request.language) for request in iter(self.t._next, None)]
        self.assertEqual(order, [("reply", "ru"), ("reply", "en"), ("reply", "ko"), ("caption", "fr"),
                                 *[("caption", "ko")] * 4, ("check", "en")])

    def test_a_lane_can_keep_only_the_newest(self):
        with mock.patch.dict(translation._LANES, live=translation._Lane(1, 2.0, True)):
            t = translation.Translator(ROOT, mock.Mock())
            t._ready = True
            old, new = mock.Mock(), mock.Mock()
            t.submit("I was", "ko", old, "live")
            t.submit("I was thinking", "ko", new, "live")
            old.assert_called_once_with(None)
            self.assertEqual(t._next().text, "I was thinking")

    def test_nothing_to_translate(self):
        self.t._ready = False  # it needs no server
        for text in ("👍😂", "123", "?!", ":D", "xD 😂", "0472\n10"):
            for kind in ("reply", "check"):
                done = mock.Mock()
                self.assertTrue(self.t.submit(text, "ko", done, kind))
                done.assert_called_once_with(text)
        for text in ("lol", "Да", "ㅋㅋ", "x"):
            self.assertFalse(self.t.submit(text, "ko", mock.Mock(), "reply"))

    def test_callbacks_come_without_the_lock(self):
        free = []

        def take():
            if self.t._wake.acquire(timeout=1):
                self.t._wake.release()
                free.append(True)

        def done(_):
            thread = threading.Thread(target=take)  # in this thread the lock would let us in again
            thread.start()
            thread.join()

        self.t.submit("👍", "ko", done, "reply")
        for _ in range(3):
            self.t.submit("Hello", "ko", done, "check")
        self.t.stop()
        self.assertEqual(free, [True] * 4)


class RuleTests(unittest.TestCase):
    def test_numbers_can_look_different(self):
        for source, answer, code in (
            ("There are 1000 people here", "Hay 1.000 personas aquí", "es"),
            ("There are 1000 people here", "Il y a 1\u202f000 personnes ici", "fr"),
            ("There are 1000 people here", "Il y a 1\u00a0000 personnes ici", "fr"),
            ("There are 1000 people here", "Hier sind 1'000 Leute", "de"),
            ("There are 1000 people here", "هناك ١٬٠٠٠ شخص هنا", "ar"),
            ("Il y a 1 000 personnes ici.", "Здесь 1000 человек.", "ru"),
            ("هناك ١٠٠٠ شخص هنا", "There are 1,000 people here.", "en"),
            ("20000 people watched it", "20 000 personnes l'ont regardé", "fr"),
            ("20000 people watched it", "2万人がそれを見た", "ja"),
            ("여기 2만 명이 있어", "There are 20,000 people here.", "en"),
            ("It has 2 million views", "2백만 조회수를 기록했습니다", "ko"),
            ("It has 2 million views", "Il a 2 millions de vues", "fr"),
            ("It has 1.5 million views", "視聴回数が150万回", "ja"),
            ("It costs $3.50 today", "Cela coûte 3,50$ aujourd'hui", "fr"),
            ("There are 2 of us in room 5 100 times", "100 fois nous sommes 2 dans la salle 5", "fr"),
            ("wait for 5 minutes ok", "подожди пять минут, ок", "ru"),
            ("There are about twenty people in there.", "中にはおよそ20人いる。", "ja"),
            ("Meet me at 5 pm", "Retrouvons-nous à 17h", "fr"),
            ("Let's meet at 5:30 PM", "Встретимся в 17:30", "ru"),
            ("On se voit à 17h30 ?", "Are we meeting at 5:30 p.m.?", "en"),
            ("I will be there at 5pm", "Я буду там в 17:00", "ru"),
            ("The show is at 08:00 today", "La serata è alle 8 oggi", "it"),
            ("from 5 am to 5 pm", "de 5h à 17h", "fr"),
            ("It is 12 am here", "Il est 0h00 ici", "fr"),
            ("Let's meet at half past 5", "On se retrouve à 17h30", "fr"),
            ("17時に会おう", "Let's meet at 5:00 pm.", "en"),
            ("13時に始まる", "It starts at 1 pm", "en"),
            ("I sleep 3 hours a day", "1日3時間寝る", "ja"),
            ("I have one cat and 2 dogs", "猫が1匹、犬が2匹います", "ja"),
            ("there are 3 of us, one is deaf", "私たちは3人で、1人は耳が聞こえない", "ja"),
            ("I've been here twice in 2025", "2025年にここには2回来た", "ja"),
            ("I need a dozen eggs, not 6", "卵12個が必要だ、6個じゃない", "ja"),
            ("My birthday is 07/08/2003", "제 생일은 2003년 7월 8일입니다", "ko"),
            ("je suis né le 07.08.2003", "저는 2003년 8월 7일에 태어났습니다", "ko"),
            ("It is from 2003-08-07", "2003年8月7日のものです", "ja"),
        ):
            with self.subTest(source=source, answer=answer):
                self.assertEqual(judge(source, answer, code), " ".join(answer.split()))

    def test_wrong_numbers(self):
        for source, answer in (
            ("The code is 0472", "Le code est 00472"), ("The code is 0472", "Le code est 472"),
            ("The code is 0472", "Voici le code"), ("My friend code is 48213", "Mon code ami est 4821"),
            ("My friend code is 48213", "Voici mon code ami"), ("I'll be back in 10 minutes", "Je reviens dans 100 minutes"),
            ("I have 5 cats", "J'ai 17 chats"), ("I have 5 cats", "J'ai 5 chats et 7 chiens"),
            ("zero four seven two is it", "c'est 0473"), ("I have 2 cats at home", "猫が2万匹います"),
        ):
            with self.subTest(source=source, answer=answer):
                self.assertIsNone(judge(source, answer, "ja" if "猫" in answer else "fr"))

    def test_wrong_times(self):
        for source, answer in (
            ("13時に始まる", "Starting at 1:13"), ("14時でいい？", "Is 2:14 okay?"),   # real answers of the model
            ("17시에 봐", "See at 5:17"), ("17時に会おう", "Let's meet at 5:17."),
            ("Meet me at 5 am", "Rendez-vous à 17h"), ("午前5時に会おう", "See you at 17:00"),
            ("I slept 2h", "J'ai dormi 14h"), ("2時間寝た", "I slept for 14 hours"), ("Meet me at 17:00", "It is at 5 am"),
        ):
            with self.subTest(source=source, answer=answer):
                self.assertIsNone(judge(source, answer))

    def test_very_long_numbers_are_quick(self):
        started = time.monotonic()
        source = "Count " + "1 2 " * 290
        self.assertIsNotNone(judge(source, "Compte " + "1 2 " * 290))
        self.assertIsNone(judge(source, "Compte " + "1 2 " * 290 + "99"))
        judge("9" * 1200, "9" * 4000 + "万" * 9)
        self.assertLess(time.monotonic() - started, 2)

    def test_the_same_text(self):
        for text in ("ok", "VRChat", "lol", "Hello Alex Smith"):
            for kind in ("caption", "reply", "check"):
                self.assertEqual(judge(text, text, "fr", kind), text)
        long = "See you all in the next world"
        self.assertIsNone(judge(long, long.lower(), "fr", "caption"))
        for kind in ("reply", "check"):
            self.assertEqual(judge(long, long, "en", kind), long)

    def test_every_language_needs_its_letters(self):
        words = {"CYRILLIC": "Привет", "ARABIC": "مرحبا", "HEBREW": "שלום", "GREEK": "Γεια", "ARMENIAN": "Ողջույն",
                 "GEORGIAN": "გამარჯობა", "ETHIOPIC": "ሰላም", "DEVANAGARI": "नमस्ते", "BENGALI": "হ্যালো",
                 "GURMUKHI": "ਸਤ", "GUJARATI": "નમસ્તે", "ORIYA": "ନମସ୍କାର", "TAMIL": "வணக்கம்", "TELUGU": "హలో",
                 "KANNADA": "ನಮಸ್ಕಾರ", "MALAYALAM": "ഹലോ", "SINHALA": "ආයුබෝවන්", "THAI": "สวัสดี", "LAO": "ສະບາຍດີ",
                 "KHMER": "សួស្តី", "MYANMAR": "မင်္ဂလာပါ", "TIBETAN": "བཀྲ་ཤིས", "HANGUL": "안녕",
                 "HIRAGANA": "こんにちは", "KATAKANA": "ハロー", "CJK": "你好", "LATIN": "Bonjour"}
        source = "Good morning my friends"
        self.assertLessEqual(set(translation._SCRIPTS), set(CAPTION_LANGUAGES))
        for code in CAPTION_LANGUAGES:
            needed = translation._SCRIPTS.get(code, ["LATIN"])
            self.assertLessEqual(set(needed), set(words))
            for script, word in words.items():
                self.assertEqual(judge(source, word + " VRChat", code) is not None,
                                 script in needed or not needed
                                 or script != "LATIN" and needed == ["LATIN"], (code, script))
        for code in ("sr", "az", "uz", "tk", "ku", "mn"):
            self.assertIsNotNone(judge(source, "Dobro jutro", code))
        self.assertIsNone(judge("Привет всем моим друзьям", "Привет всем моим друзьям", "en"))
        self.assertIsNone(judge("今日はとても疲れています", "今日はとても疲れています", "ru"))

    def test_short_words_may_stay_in_latin_letters(self):
        for text in ("lol", "VRChat", "gg MossByte7", "GG wp"):
            self.assertEqual(judge(text, translation._protect(text)[0], "ru"), text)
        self.assertIsNone(judge("Please go!", "in English", "ru"))

    def test_loops(self):
        self.assertIsNone(judge("Please go!", "반복 " * 7, "ko"))
        self.assertIsNone(judge("That was so funny", "ha" * 6, "fr"))
        self.assertEqual(judge("ha" * 7, "ха" * 7, "ru"), "ха" * 7)

    def test_strong_words_only_get_brackets_in_captions(self):
        source = "That was fucking hilarious."
        self.assertEqual(judge(source, "진짜 웃기더라.", "ko", "caption"), "진짜 웃기더라.  [" + source + "]")
        for kind in ("reply", "check"):
            self.assertEqual(judge(source, "진짜 웃기더라.", "ko", kind), "진짜 웃기더라.")

    def test_the_english_line_beside_strong_words_can_be_taken_off(self):
        source = "What the fuck was that"
        softened = judge(source, "C'était quoi", kind="caption")
        self.assertEqual(softened, f"C'était quoi  [{source}]")
        self.assertEqual(translation.without_source(source, softened), "C'était quoi")
        self.assertEqual(translation.public_translation(source, softened), "C'était quoi [fuck]")
        for source, words in (("Hello", "Salut  [Hello]"), (source, "C'était quoi"), (source, "")):
            self.assertEqual(translation.without_source(source, words), words)

    def test_lines(self):
        source = "Hi everyone!\nI can't hear."
        answer = "Bonjour à tous\u00a0!\n  Je n'entends  pas. "
        for kind in ("reply", "check"):
            self.assertEqual(judge(source, answer, "fr", kind), "Bonjour à tous !\nJe n'entends pas.")
        self.assertEqual(judge(source, answer, "fr", "caption"), "Bonjour à tous ! Je n'entends pas.")
        self.assertEqual(judge("Hi everyone! I can't hear.", answer), "Bonjour à tous ! Je n'entends pas.")

    def test_names_codes_and_slang(self):
        for text, prepared, tags in (
            ("MossByte7 said zero four seven two.", "[X1] said 0472.", ["MossByte7"]),
            ("wanna play L8R m8?", "wanna play later mate?", []),
            ("gr8, I saw some1 2day b4 u", "great, I saw someone today before u", []),
            ("1st place at 5pm in 10min, à 17h30", "1st place at 5pm in 10min, à 17h30", []),
            ("m8x is not m8", "[X1] is not mate", ["m8x"]),
            ("MossByte7이 말했어 Fox_2さん", "[X1]이 말했어 [X2]さん", ["MossByte7", "Fox_2"]),
            ("é7a 10k", "é7a [X1]", ["10k"]),
        ):
            self.assertEqual(translation._protect(text, "reply"), (prepared, tags))
        for each in "l8r gr8 m8 b4 w8 2nite 2day any1 some1 every1 str8 h8 2moro".split():
            self.assertNotRegex(translation._protect(each, "reply")[0], r"\d")

    def test_places_and_praise_are_not_slang(self):
        for text, prepared, name in (("We are in room B4.", "We are in room [X1].", "B4"),
                                     ("Take the M8 to Glasgow.", "Take the [X1] to Glasgow.", "M8"),
                                     ("meet me at b4, level", "meet me at [X1], level", "b4"),
                                     ("you are no1!", "you are [X1]!", "no1")):   # not "you are no one"
            for kind in ("caption", "reply", "check"):
                self.assertEqual(translation._protect(text, kind), (prepared, [name]))
        for kind in ("caption", "check"):   # nobody speaks or translates into this slang
            self.assertEqual(translation._protect("b4 u go", kind), ("[X1] u go", ["b4"]))
        engine = translation.Translator(ROOT, mock.Mock())
        for kind, asked in (("caption", "come [X1] 5"), ("reply", "come before 5")):
            with mock.patch.object(engine, "_request", return_value=reply("Viens")) as request:
                engine._translate("come b4 5", "fr", kind)
            self.assertTrue(request.call_args.args[1]["messages"][0]["content"].endswith("\n\n" + asked))

    def test_whether_it_was_already_that_language(self):
        same = translation.same_language
        for typed, answer in (("lol", "LOL"), ("Night_Fox2!", "Night_Fox2!"), ("hi Night_Fox2", "Hi, Night_Fox2!"),
                              ("ich bin taub, aber ich kann lesen was du sagst",
                               "Ich bin taub, aber ich kann lesen, was du sagst.")):
            self.assertTrue(same(typed, answer), typed)
            self.assertTrue(same(typed, answer, True), typed)
        for typed, answer in (("nein, Night_Fox2", "no, Night_Fox2"), ("ok MossByte7, komm", "ok MossByte7, come"),
                              ("hallo MossByte7 und Night_Fox2", "hello MossByte7 and Night_Fox2"),
                              ("hola MossByte7, soy KillerWolf99", "ciao MossByte7, sono KillerWolf99"),
                              ("hola MossByte7, soy KillerWolf99", "olá MossByte7, sou KillerWolf99"),
                              ("welcome to VRChat, MossByte7", "welkom bij VRChat, MossByte7"), ("moment", "momento"),
                              ("ja, Christopherson", "yes, Christopherson")):
            self.assertFalse(same(typed, answer), typed)
            self.assertFalse(same(typed, answer, True), typed)

    def test_names_come_back_once(self):
        source = "MossByte7 said zero four seven two."
        self.assertEqual(judge(source, "[X1]이 0472라고 했어요.", "ko"), "MossByte7이 0472라고 했어요.")
        for bad in ("[X1]이 00472라고 했어요.", "0472입니다.", "[X1]이 [X1] 0472라고 했어요.", "[X2]이 0472라고"):
            self.assertIsNone(judge(source, bad, "ko"))
        self.assertEqual(judge("Ann1 likes Bob2 a lot", "[X2]를 [X1]이 좋아해", "ko"), "Bob2를 Ann1이 좋아해")

    def test_answers_that_are_not_a_translation(self):
        for bad in ("", "  ", None, "...", "길" * 180, "아니요 <|end|>", "좋아 [X1]", "문제\ufffd",
                    "Here is the translation: 가세요"):
            with self.subTest(bad=bad):
                self.assertIsNone(judge("Please go!", bad, "ko"))
        self.assertIsNone(translation._restore("Hello", "Hello", [], "ko", reply("안녕", "length")))
        self.assertIsNotNone(judge("今日はとても疲れています。でもみんなと一緒に遊びたいです。",
                                   "I am very tired today, but I would still love to play together with all of you "
                                   "because it is always so much fun to be here.", "en"))


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.s = Settings(language="de", caption_language="ko", vrchat_captions=True, xs_captions=True)
        self.b = mock.Mock()
        self.c = app.Controller(ROOT, self.s, self.b)
        self.addCleanup(self.c.stop)
        self.c._check_vrchat = mock.Mock()
        self.t = mock.Mock(ready=True)
        self.t.submit.return_value = True
        self.c._translator = self.t
        self.chat = self.c._chatbox = mock.Mock()
        self.xs = self.c._xsoverlay = mock.Mock()

    def push(self, text="Hello!", final=True):
        self.c._on_caption(Caption(42, text, "German", final, time.time(), 2, 0.5))

    def finish(self, text):
        call = inspect.signature(translation.Translator.submit).bind(
            self.t, *self.t.submit.call_args.args, **self.t.submit.call_args.kwargs)
        self.assertEqual(call.arguments["language"], "ko")
        self.assertEqual(call.arguments.get("kind", "caption"), "caption")
        call.arguments["done"](text)

    @property
    def shown(self):
        return self.b.caption.emit.call_args.args[0]

    def test_live_english_then_one_final_in_the_chosen_language(self):
        self.push("Hell", False)
        self.t.submit.assert_not_called()
        self.assertEqual(self.shown.text, "Hell")
        self.push()
        self.chat.caption.assert_not_called()
        self.xs.caption.assert_not_called()
        self.assertFalse(self.shown.final)
        self.finish("안녕!")
        self.assertEqual((self.shown.id, self.shown.language, self.shown.final, self.shown.text),
                         (42, "German", True, "안녕!"))
        self.chat.caption.assert_called_once_with("안녕!")
        self.xs.caption.assert_called_once_with("German", "안녕!")

    def test_local_notes_are_not_translated_or_shared(self):
        for note in ("", app.UNCLEAR, app.MISSED):
            self.push(note)
        self.t.submit.assert_not_called()
        self.chat.caption.assert_not_called()
        self.xs.caption.assert_not_called()
        self.push("Hello! " + app.MISSED)
        self.assertEqual(self.t.submit.call_args.args[0], "Hello!")
        self.finish("안녕!")
        self.assertEqual(self.shown.text, "안녕! " + app.MISSED)
        self.chat.caption.assert_called_once_with("안녕!")

    def test_english_visible_when_busy_or_bad_translation(self):
        self.push()
        self.finish(None)
        self.assertEqual(self.shown.text, "Hello!")
        self.assertTrue(self.shown.final)
        self.t.submit.return_value = False
        self.push("Try again.")
        self.assertEqual(self.shown.text, "Try again.")
        self.assertTrue(self.shown.final)
        self.chat.caption.assert_not_called()
        self.xs.caption.assert_called_with("German", "Try again.")

    def test_switch_off_then_back_on_does_not_share_an_old_line(self):
        self.push()
        for value in (False, True):
            self.s.vrchat_captions = self.s.xs_captions = value
            with mock.patch.object(self.c, "_run"):
                self.c.apply(self.s)
        self.finish("안녕!")
        self.assertEqual(self.shown.text, "안녕!")
        self.chat.caption.assert_not_called()
        self.xs.caption.assert_not_called()

    def test_change_target_while_waiting(self):
        self.push()
        self.s.caption_language = "fr"
        with mock.patch.object(self.c, "_run"):
            self.c.apply(self.s)
        self.finish("안녕!")
        self.assertEqual(self.shown.text, "Hello!")
        self.chat.caption.assert_not_called()
        self.xs.caption.assert_not_called()

    def test_source_change_forgets_queued_words(self):
        self.push()
        self.s.source = "app:Other.exe"
        with mock.patch.object(self.c, "_run"):
            self.c.apply(self.s)
        self.finish("안녕!")
        self.chat.forget_captions.assert_called_once()
        self.xs.forget_captions.assert_called_once()
        self.chat.caption.assert_not_called()
        self.xs.caption.assert_not_called()

    def test_separate_local_and_public_copies(self):
        source = "That was fucking hilarious."
        self.push(source)
        self.finish("진짜 웃기더라.  [" + source + "]")
        self.assertIn(source, self.shown.text)
        self.chat.caption.assert_called_once_with("진짜 웃기더라. [fucking]")

    def test_english_stops_the_worker(self):
        self.s.caption_language = "en"
        self.c.apply(self.s)
        self.c._jobs.submit(lambda: None).result(5)
        self.t.stop.assert_called_once()
        self.assertIsNone(self.c._translator)
        self.push()
        self.t.submit.assert_not_called()
        self.chat.caption.assert_called_once_with("Hello!")

    def test_no_live_when_disabled(self):
        self.s.live = False
        self.c.apply(self.s)
        self.push()
        self.b.caption.emit.assert_not_called()
        self.finish("안녕하세요!")
        self.b.caption.emit.assert_called_once()

    def test_repair_is_explicit(self):
        with mock.patch.object(app, "Translator") as worker:
            self.c._start_translator()
            worker.return_value.start.assert_called_once_with(False)
            self.c.repair_translation()
            self.c._jobs.submit(lambda: None).result(5)
            self.assertEqual(worker.return_value.start.call_args.args, (True,))


if __name__ == "__main__":
    unittest.main()

