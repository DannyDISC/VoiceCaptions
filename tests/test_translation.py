"""Offline tests with fabricated text, mock outputs and no audio or windows."""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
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


class SlowCardTests(unittest.TestCase):
    def test_a_slow_answer_is_not_a_failure(self):
        engine = translation.Translator(ROOT, "fr", mock.Mock())
        with mock.patch.object(engine, "_request", return_value=reply("Bonjour")) as request:
            self.assertEqual(engine._translate("Hello"), "Bonjour")
        self.assertGreaterEqual(request.call_args.args[2], 8)
        self.assertGreaterEqual(translation._WAIT_SECONDS, 4)

    def test_the_log_names_the_problem_but_no_words(self):
        engine = translation.Translator(ROOT, "fr", mock.Mock())
        with mock.patch.object(translation.files, "prepare", return_value=True), \
                mock.patch.object(engine, "_serve", side_effect=TimeoutError("private words")), \
                mock.patch.object(engine._stop, "wait"), self.assertLogs("voicecaptions.translation") as logs:
            engine._run(False)
        self.assertEqual(len(logs.output), 3)
        self.assertIn("TimeoutError", logs.output[0])
        self.assertNotIn("private", " ".join(logs.output))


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

    def test_english_and_unknown_never_start_a_worker(self):
        for code in ("en", "", "auto", "--help"):
            engine = translation.Translator(ROOT, code, mock.Mock())
            engine.start()
            self.assertIsNone(engine._thread)
            self.assertFalse(engine.submit("Hi!", mock.Mock()))
            engine.stop()

    def test_only_a_user_message_no_system_no_history(self):
        t = translation.Translator(ROOT, "ko", mock.Mock())
        with mock.patch.object(t, "_request", return_value=reply("좋은 아침!")) as call:
            self.assertEqual(t._translate("Good morning!"), "좋은 아침!")
            path, body, _ = call.call_args.args
            self.assertEqual(path, "/v1/chat/completions")
            self.assertEqual(len(body["messages"]), 1)
            message = body["messages"][0]
            self.assertEqual(message["role"], "user")
            self.assertIn("into Korean", message["content"])
            self.assertTrue(message["content"].endswith("\n\nGood morning!"))
            self.assertEqual(body["temperature"], 0)
            self.assertFalse(body["cache_prompt"])

    def test_invalid_output_uses_original(self):
        for bad in ("", "  ", None, "...", "in English", "Please go!", "길" * 180, "반복 " * 7,
                    "아니요 <|end|>", "좋아 [X1]", "문제\ufffd"):
            with self.subTest(bad=bad):
                self.assertIsNone(translation._restore("Please go!", "Please go!", [], "ko", reply(bad)))
        self.assertIsNone(translation._restore("Hello", "Hello", [], "ko", reply("안녕", "length")))
        self.assertIsNone(translation._restore("hello", "hello", [], "fr", reply("Hello")))

    def test_codes_and_tags_survive(self):
        source = "MossByte7 said zero four seven two."
        text, tags = translation._protect(source)
        self.assertEqual((text, tags), ("[X1] said 0472.", ["MossByte7"]))
        def interpret(value):
            return translation._restore(source, text, tags, "ko", reply(value))
        self.assertEqual(interpret("[X1]이 0472라고 했어요."), "MossByte7이 0472라고 했어요.")
        for bad in ("[X1]이 00472라고 했어요.", "0472입니다.", "[X1]이 [X1] 0472라고 했어요."):
            self.assertIsNone(interpret(bad))

    def test_strong_words_are_never_removed_from_the_line(self):
        src = "That was fucking hilarious."
        out = translation._restore(src, src, [], "ko", reply("진짜 웃기더라."))
        self.assertIn(src, out)

    def test_limit_pending_work(self):
        t = translation.Translator(ROOT, "ko", mock.Mock())
        t._ready = True
        for text in ("", "X" * 1500, "Use [X1]"):
            self.assertFalse(t.submit(text, mock.Mock()))
        for _ in range(4):
            self.assertTrue(t.submit("Hello", mock.Mock()))
        self.assertFalse(t.submit("More", mock.Mock()))
        t.stop()

    def test_failure_flushes_the_queue_with_english(self):
        t = translation.Translator(ROOT, "ko", mock.Mock())
        done = mock.Mock()
        def fail():
            t._ready = True
            self.assertTrue(t.submit("Hello", done))
            t._stop.set()
            raise ConnectionError
        with mock.patch.object(t, "_serve", side_effect=fail), mock.patch.object(translation.files, "prepare",
                                                                                 return_value=True):
            t._run(False)
        done.assert_called_once_with(None)
        self.assertFalse(t._ready)


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.s = Settings(language="de", caption_language="ko", vrchat_captions=True, xs_captions=True)
        self.b = mock.Mock()
        self.c = app.Controller(ROOT, self.s, self.b)
        self.addCleanup(self.c.stop)
        self.c._check_vrchat = mock.Mock()
        self.t = mock.Mock(language="ko")
        self.t.submit.return_value = True
        self.c._translator = self.t
        self.chat = self.c._chatbox = mock.Mock()
        self.xs = self.c._xsoverlay = mock.Mock()

    def push(self, text="Hello!", final=True):
        self.c._on_caption(Caption(42, text, "German", final, time.time(), 2, 0.5))

    def finish(self, text):
        self.t.submit.call_args.args[1](text)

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

