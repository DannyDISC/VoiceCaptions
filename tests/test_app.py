"""How the parts work together, with stand-ins for the sound, the AI and the network."""

from __future__ import annotations

import hashlib
import logging
import socket
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "libs"), str(ROOT)]

import numpy as np  # noqa: E402
from PySide6.QtCore import QObject, Signal  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
import shiboken6  # noqa: E402

from voicecaptions import __version__, app, vrchat  # noqa: E402
from voicecaptions.events import BLOCK, Caption, Reply, SoundEvent  # noqa: E402
from voicecaptions.settings import Settings  # noqa: E402
from voicecaptions.updater import UpdateStatus  # noqa: E402


class Recorder:
    """Stands in for one part and writes down what happens to it."""

    def __init__(self, name: str, journal: list, fail: bool = False) -> None:
        self.name, self.journal, self.fail, self.made = name, journal, fail, []

    def __call__(self, *arguments):
        if self.fail:
            raise OSError("broken file")
        self.journal.append((self.name, "new"))
        part = mock.Mock()
        part.arguments = arguments
        part.close.return_value = []
        part.stop.side_effect = lambda: self.journal.append((self.name, "stop"))
        self.made.append(part)
        return part


class ControllerTest(unittest.TestCase):
    PARTS = {"AudioCapture": "audio", "SpeechEngine": "engine", "SpeechPipeline": "pipeline",
             "SoundDetector": "sounds", "VRChatChatbox": "chatbox", "XSOverlayNotifier": "xsoverlay"}

    def setUp(self) -> None:
        self.journal: list = []
        self.parts = {}
        for class_name, name in self.PARTS.items():
            self.parts[name] = Recorder(name, self.journal)
            patch = mock.patch.object(app, class_name, self.parts[name])
            patch.start()
            self.addCleanup(patch.stop)
        self.settings = Settings()
        self.bridge = mock.Mock()
        self.controller = app.Controller(ROOT, self.settings, self.bridge)
        self.addCleanup(lambda: self.controller._closing or self.controller.stop())

    def settle(self) -> None:
        self.controller._jobs.submit(lambda: None).result(5)

    def change(self, **values) -> list:
        self.settle()
        self.journal.clear()
        for name, value in values.items():
            setattr(self.settings, name, value)
        self.controller.apply(self.settings)
        self.settle()
        return list(self.journal)

    def test_starts_everything_and_stops_sound_first(self) -> None:
        self.controller.start()
        self.settle()
        self.assertEqual({name for name, _ in self.journal}, set(self.PARTS.values()))
        self.journal.clear()
        self.controller.stop()
        self.assertEqual([name for name, what in self.journal if what == "stop"],
                         ["audio", "pipeline", "engine", "sounds", "chatbox", "xsoverlay"])

    def test_a_change_restarts_only_its_own_part(self) -> None:
        self.controller.start()
        self.assertEqual(self.change(xs_sounds=False), [])   # it still says when captions stop
        self.assertEqual(self.change(xs_trouble=False), [("xsoverlay", "stop")])
        self.assertEqual(self.change(xs_captions=True), [("xsoverlay", "new")])
        self.assertEqual(self.change(source="app:VRChat.exe"), [("audio", "stop"), ("audio", "new")])
        self.assertEqual(self.change(font_size=40, on_top=False), [])
        self.assertEqual(self.change(vrchat_captions=True), [])
        self.assertEqual(self.change(model="fast"),
                         [("pipeline", "stop"), ("engine", "stop"), ("engine", "new"), ("pipeline", "new")])
        self.assertEqual(self.change(language="de", live=False), [])
        self.assertEqual(self.parts["pipeline"].made[-1].language, "de")
        self.assertIs(self.parts["pipeline"].made[-1].live, False)
        self.assertTrue(self.parts["pipeline"].made[-1].retry_unclear)
        self.assertEqual(self.change(retry_unclear=False), [])
        self.assertFalse(self.parts["pipeline"].made[-1].retry_unclear)
        self.assertEqual(self.change(sounds_off=["burp"]), [])
        self.assertEqual(self.parts["sounds"].made[-1].disabled, {"burp"})
        self.assertEqual(self.change(vrchat=False), [("chatbox", "stop")])

    def test_a_part_that_cannot_start_is_shown_and_the_rest_works(self) -> None:
        self.parts["sounds"].fail = True
        with self.assertLogs("voicecaptions", "ERROR"):
            self.controller.start()
            self.settle()
        part, state, message = self.bridge.status.emit.call_args.args
        self.assertEqual((part, state), ("sounds", "error"))
        self.assertIn("Sound labels", message)
        self.assertEqual(len(self.parts["audio"].made), 1)

    def caption(self, text: str, final: bool = True) -> None:
        self.controller._on_caption(Caption(1, text, "German", final, time.time(), 1.0, 0.5))

    def test_other_peoples_words_leave_only_when_allowed(self) -> None:
        self.controller.start()
        self.settle()
        chatbox = self.parts["chatbox"].made[0]
        self.caption("Hello")
        self.controller._on_sound(SoundEvent("burp", "Burp", "🤢", 1.0, time.time()))
        chatbox.caption.assert_not_called()
        self.change(vrchat_captions=True, vrchat_sounds=True)
        self.caption("Hel", final=False)
        self.caption("")
        self.caption(app.UNCLEAR)
        self.caption(app.MISSED)
        chatbox.caption.assert_not_called()
        self.caption("What the fuck is this shit?")
        self.caption(f"Come here {app.MISSED}")
        self.controller._on_sound(SoundEvent("burp", "Burp", "🤢", 1.0, time.time()))
        self.assertEqual([call.args[0] for call in chatbox.caption.call_args_list],
                         ["What the fuck is this shit?", "Come here", "🤢 Burp"])

    def test_switching_off_also_stops_waiting_words(self) -> None:
        self.controller.start()
        self.change(vrchat_captions=True, vrchat_sounds=True)
        chatbox = self.parts["chatbox"].made[0]
        self.assertEqual(self.change(font_size=30), [])
        chatbox.forget_captions.assert_not_called()
        self.assertEqual(self.change(vrchat_captions=False), [])
        chatbox.forget_captions.assert_called_once()

    def test_captions_that_vrchat_does_not_get_are_reported_once(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as game:
            game.bind(("127.0.0.1", 0))
            port = game.getsockname()[1]
        self.controller.start()
        self.change(vrchat_port=port, vrchat_captions=True, vrchat_sounds=True)
        for _ in range(3):
            self.caption("Hello")
            self.controller._on_sound(SoundEvent("burp", "Burp", "🤢", 1.0, time.time()))
        notices = [call.args for call in self.bridge.status.emit.call_args_list if call.args[0] == "notice"]
        self.assertEqual(notices, [("notice", "error", app.WORDS_NOT_SENT)])

    def test_the_ai_never_runs_without_the_part_that_uses_it(self) -> None:
        self.parts["pipeline"].fail = True
        with self.assertLogs("voicecaptions", "ERROR"):
            self.controller.start()
            self.settle()
        self.parts["engine"].made[0].start.assert_not_called()   # its "ok" would hide the error
        self.assertIn(("speech", "error"), [call.args[:2] for call in self.bridge.status.emit.call_args_list])

    def test_pop_ups_for_words(self) -> None:
        self.controller.start()
        self.change(xs_captions=True)
        self.caption("Hello")
        self.parts["xsoverlay"].made[-1].caption.assert_called_once_with("German", "Hello")

    def test_pause_gives_silence_and_an_empty_meter(self) -> None:
        self.controller.start()
        self.settle()
        pipeline, detector = self.parts["pipeline"].made[0], self.parts["sounds"].made[0]
        loud = np.full(BLOCK, 0.5, np.float32)
        self.controller._on_block(loud)
        self.assertGreater(self.bridge.level.emit.call_args.args[0], 0.9)
        self.controller.set_paused(True)
        self.controller._level_time = 0.0
        self.controller._level_peak = 0.0
        self.controller._on_block(loud)
        self.assertEqual(self.bridge.level.emit.call_args.args[0], 0.0)
        for part in (pipeline, detector):
            self.assertEqual(float(part.feed.call_args.args[0].max()), 0.0)

    def test_a_typed_message_that_nobody_gets_is_reported(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as game:
            game.bind(("127.0.0.1", 0))
            port = game.getsockname()[1]
            self.settings.vrchat_port = port
            self.controller.apply(self.settings)
            self.settle()
            self.controller.say(1, "hi")
            self.assertEqual(self.bridge.status.emit.call_args.args, ("notice", "ok", ""))
        self.controller.say(2, "hi")
        self.assertEqual(self.bridge.status.emit.call_args.args, ("notice", "error", app.NOT_SENT))
        self.assertEqual(self.parts["chatbox"].made[-1].say.call_count, 2)
        self.assertEqual([call.args[0] for call in self.bridge.reply.emit.call_args_list],
                         [Reply(1, "hi", "hi"), Reply(2, "hi", "hi", delivered=False)])

    def test_words_that_are_typed_while_vrchat_is_connected_wait(self) -> None:
        go, busy = threading.Event(), threading.Event()
        made = self.parts["chatbox"]

        def slow(*arguments):
            busy.set()
            go.wait(5)
            return made(*arguments)

        with mock.patch.object(app, "VRChatChatbox", slow), mock.patch.object(app, "is_listening", return_value=True):
            self.controller.start()
            self.assertTrue(busy.wait(5))
            self.controller.say(1, "one")
            self.controller.say(2, "two")
            self.bridge.reply.emit.assert_not_called()
            go.set()
            self.settle()
            chatbox = made.made[-1]
            self.assertEqual([call.args[0] for call in chatbox.say.call_args_list], [["one"], ["two"]])
            self.assertEqual([call.args[0] for call in self.bridge.reply.emit.call_args_list],
                             [Reply(1, "one", "one"), Reply(2, "two", "two")])
            # Off and on again: nothing may go to the old connection, which is about to end.
            go.clear()
            for on in (False, True):
                self.settings.vrchat = on
                self.controller.apply(self.settings)
            chatbox.close.assert_called_once_with()
            self.controller.say(3, "three")
            self.assertEqual(chatbox.say.call_count, 2)
            go.set()
            self.settle()
            self.assertEqual(chatbox.say.call_count, 2)
            made.made[-1].say.assert_called_once_with(["three"])

    def test_words_are_called_not_sent_when_vrchat_cannot_be_connected(self) -> None:
        self.parts["chatbox"].fail = True
        with self.assertLogs("voicecaptions", "ERROR"):
            self.controller.start()
            self.controller.say(1, "early")
            self.settle()
            self.controller.say(2, "late")
        self.assertEqual([call.args[0] for call in self.bridge.reply.emit.call_args_list],
                         [Reply(1, "early", "early", delivered=False), Reply(2, "late", "late", delivered=False)])

    def test_the_translator_runs_only_while_captions_or_replies_need_it(self) -> None:
        with mock.patch.object(app, "Translator") as worker:
            made = worker.return_value
            self.controller.start()
            self.settle()
            self.change(reply_translate=True)   # no language yet
            worker.assert_not_called()
            self.change(reply_language="ru")
            worker.assert_called_once_with(ROOT, mock.ANY, False, "vulkan")
            made.start.assert_called_once_with(False)
            tell = worker.call_args.args[1]
            tell("ready", "The translator is ready.")
            status = self.bridge.status.emit
            self.assertEqual(status.call_args.args, ("translation", "ready", "The translator is ready."))
            for change in (dict(reply_language="fr"), dict(caption_language="ko"), dict(caption_language="de"),
                           dict(reply_translate=False), dict(reply_translate=True), dict(caption_language="en")):
                status.reset_mock()
                self.change(**change)
                # Not started again. The window forgot the state when the language changed, so it comes again.
                self.assertEqual(status.call_args.args, ("translation", "ready", "The translator is ready."), change)
            self.change(reply_second=True, reply_second_language="es", font_size=30)
            worker.assert_called_once()
            made.stop.assert_not_called()

            self.change(safe_graphics=True)
            made.stop.assert_called_once()
            self.assertEqual(worker.call_args.args, (ROOT, mock.ANY, True, "vulkan"))
            tell("error", "old news")
            self.assertNotIn("old news", str(status.call_args_list))
            self.controller.repair_translation()
            self.settle()
            self.assertEqual(made.start.call_args.args, (True,))

            self.change(vrchat=False)
            self.assertEqual(made.stop.call_count, 3)
            self.assertIsNone(self.controller._translator)
            self.assertIn(mock.call("translation", "off", ""), status.call_args_list)
            count = worker.call_count
            self.controller.repair_translation()
            self.settle()
            self.assertEqual(worker.call_count, count)

    def test_a_translator_that_cannot_start_is_shown_without_naming_a_language(self) -> None:
        self.settings.vrchat = True
        with mock.patch.object(app, "Translator", side_effect=OSError):
            self.change(reply_translate=True, reply_language="ru")
        part, state, message = self.bridge.status.emit.call_args.args
        self.assertEqual((part, state), ("translation", "error"))
        self.assertNotIn("English", message)


class FakeTranslator:
    """Keeps every request until the test answers it."""

    def __init__(self) -> None:
        self.ready = self.accepts = True
        self.asked = []

    def submit(self, text, language, done, kind="caption", extra=False) -> bool:
        if self.accepts:
            self.asked.append((text, language, done, kind + "+" * extra))
        return self.accepts

    def requests(self) -> list:
        return [(text, language, kind) for text, language, _, kind in self.asked]

    def answer(self, *texts) -> None:
        for text in texts:
            self.asked.pop(0)[2](text)

    def stop(self) -> None:
        self.ready = self.accepts = False
        self.answer(*[None] * len(self.asked))


class TranslatedCase(unittest.TestCase):
    """The controller with a translator that answers when the test says so. Nothing real is started."""

    def setUp(self) -> None:
        self.settings = Settings(reply_translate=True, reply_language="ru")
        self.bridge = mock.Mock()
        self.controller = app.Controller(ROOT, self.settings, self.bridge)
        self.addCleanup(lambda: self.controller._closing or self.controller.stop())
        self.translator = self.controller._translator = FakeTranslator()
        self.chatbox = self.controller._chatbox = mock.Mock()
        self.chatbox.close.return_value = []
        self.jobs = []
        for target, name, value in ((app, "is_listening", lambda host, port: True),
                                    (self.controller, "_run", self.jobs.append)):   # nothing really starts here
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def change(self, **values) -> None:
        for name, value in values.items():
            setattr(self.settings, name, value)
        self.controller.apply(self.settings)
        self.controller._jobs.submit(lambda: None).result(5)

    @property
    def news(self) -> list[Reply]:
        return [call.args[0] for call in self.bridge.reply.emit.call_args_list]

    @property
    def sent(self) -> list[list[str]]:
        return [call.args[0] for call in self.chatbox.say.call_args_list]

    def wait_for(self, what) -> None:
        end = time.monotonic() + 5
        while not what() and time.monotonic() < end:
            time.sleep(0.005)
        self.assertTrue(what())


class RepliesTest(TranslatedCase):
    def test_without_translation_words_leave_at_once_as_they_are(self) -> None:
        self.change(reply_translate=False)
        long = "word " * 40 + "end"
        self.controller.say(1, "Hello  there")
        self.controller.say(2, long)
        self.assertEqual(self.translator.asked, [])
        self.assertEqual(self.news, [Reply(1, "Hello  there", "Hello  there"), Reply(2, long, long, parts=2)])
        self.assertEqual(self.sent[0], ["Hello there"])
        self.assertEqual(" ".join(self.sent[1]), long)
        self.change(reply_translate=True, reply_language="")   # not chosen yet counts as off
        self.controller.say(3, "Hi")
        self.assertEqual(self.news[-1], Reply(3, "Hi", "Hi"))

    def test_waiting_then_sent_then_the_meaning(self) -> None:
        self.controller.say(7, "How are you?")
        self.assertEqual(self.news, [Reply(7, "How are you?")])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.translator.requests(), [("How are you?", "ru", "reply")])
        self.translator.answer("Как дела?")
        self.assertEqual(self.sent, [["Как дела?"]])
        done = Reply(7, "How are you?", "Как дела?", "Russian")
        self.assertEqual(self.news[1:], [done])
        self.assertEqual(self.translator.requests(), [("Как дела?", "en", "check")])
        self.translator.answer("How are things?")
        self.assertEqual(self.news[2:], [replace(done, meaning="How are things?")])
        self.assertEqual(len(self.sent), 1)

    def test_no_news_when_there_is_no_meaning(self) -> None:
        self.controller.say(1, "Hello")
        self.translator.answer("Привет", None)
        self.assertEqual(len(self.news), 2)
        self.change(caption_language="ru")   # the person reads Russian, there is nothing to translate back
        self.controller.say(2, "Hello")
        self.translator.answer("Привет")
        self.assertEqual(self.translator.asked, [])
        self.assertEqual(len(self.news), 4)

    def test_a_second_language_in_brackets(self) -> None:
        self.change(reply_second=True, reply_second_language="de")
        self.controller.say(1, "How are you?")
        self.assertEqual(self.translator.requests(), [("How are you?", "ru", "reply"), ("How are you?", "de", "reply")])
        self.translator.answer("Как дела?")
        self.assertEqual(self.sent, [])
        self.translator.answer("Wie geht es dir?")
        self.assertEqual(self.sent, [["Как дела?\n(Wie geht es dir?)"]])
        self.assertEqual(self.news[-1], Reply(1, "How are you?", "Как дела?", "Russian", more=("Wie geht es dir?",)))
        self.assertEqual(self.translator.requests(), [("Как дела?", "en", "check")])   # without the brackets
        self.translator.answer(None)

        long = "очень " * 30
        self.controller.say(2, "Very long")
        self.translator.answer(long, "Das dauert")
        self.assertEqual(self.sent[-1][-1], "(Das dauert)")
        self.assertEqual(" ".join(self.sent[-1][:-1]), long.strip())
        self.assertEqual(self.news[-1], Reply(2, "Very long", "\n".join(self.sent[-1][:-1]), "Russian",
                                              more=("Das dauert",), parts=3))
        self.translator.answer(None)
        self.change(reply_second=False)
        self.controller.say(3, "Very long")
        self.translator.answer(long)
        self.assertEqual((self.news[-1].parts, self.news[-1].sent), (2, "\n".join(self.sent[-1])))

    def test_the_second_language_keeps_the_persons_own_spelling(self) -> None:
        self.change(reply_second=True, reply_second_language="en")
        self.controller.say(1, "u wanna play with us later")
        self.translator.answer("Хочешь поиграть с нами позже?", "Do you want to play with us later?")
        self.assertEqual(self.sent, [["Хочешь поиграть с нами позже?\n(u wanna play with us later)"]])
        # Two languages can look alike. Then it must not be the person's own language in the brackets.
        for typed, english in (("Sehr lang", "Very long"), ("ik ben hier in de wereld", "I am here in the world")):
            self.controller._handed.clear()
            self.translator.asked.clear()
            self.controller.say(2, typed)
            self.translator.answer("Ответ", english)
            self.assertEqual(self.sent[-1], [f"Ответ\n({english})"])

    def test_the_same_words_are_not_shown_twice(self) -> None:
        self.change(reply_second=True)
        self.controller.say(1, "lol")
        self.translator.answer("lol", "LOL")
        self.assertEqual(self.sent, [["lol"]])
        self.assertEqual(self.news[-1], Reply(1, "lol", "lol"))
        self.change(reply_second_language="ru")   # the same language twice is one language
        self.controller.say(2, "Hello")
        self.assertEqual(self.translator.requests(), [("Hello", "ru", "reply")])

    def test_words_that_are_already_in_that_language_stay_as_typed(self) -> None:
        typed = "привет как у вас дела сегодня"
        self.controller.say(1, typed)
        self.translator.answer("Привет, как у вас дела сегодня?")
        self.assertEqual((self.sent, self.news[-1]), ([[typed]], Reply(1, typed, typed)))
        self.assertEqual(self.translator.asked, [])   # no meaning needed
        self.change(reply_second=True)
        self.controller.say(2, typed)
        self.translator.answer("Привет, как у вас дела сегодня?", "Hi, how are you today?")
        self.assertEqual(self.sent[-1], [typed + "\n(Hi, how are you today?)"])
        self.assertEqual(self.news[-1], Reply(2, typed, typed, more=("Hi, how are you today?",)))
        self.controller.say(3, "нет, Night_Fox2")   # a name is the same in every language
        self.translator.answer("ні, Night_Fox2", "no, Night_Fox2")
        self.assertEqual(self.sent[-1], ["ні, Night_Fox2\n(no, Night_Fox2)"])

    def test_the_own_words_are_sent_when_there_is_no_translation(self) -> None:
        own = dict(typed="Hello", sent="Hello", failed=True)
        self.controller.say(1, "Hello")
        self.translator.answer(None)   # one language: nothing else to wait for
        self.assertEqual(self.news[-1], Reply(1, **own))
        self.change(reply_second=True, reply_second_language="de")
        own["missing"] = ("German",)
        self.controller.say(2, "Hello")
        self.translator.answer(None)
        self.assertEqual(len(self.news), 3, "the second language can still work")
        self.translator.answer(None)
        self.translator.accepts = False
        self.controller.say(3, "Hello")
        self.controller._translator = None
        self.controller.say(4, "Hello")
        self.assertEqual(self.news[2:], [news for id in (2, 3, 4) for news in (Reply(id, "Hello"), Reply(id, **own))])
        self.assertEqual(self.sent, [["Hello"]] * 4)
        self.assertEqual(self.translator.asked, [])   # there is no meaning of words that were not translated

    def test_the_own_words_take_the_place_of_a_first_language_that_fails(self) -> None:
        self.change(reply_second=True, reply_second_language="de")
        self.controller.say(1, "Good morning")
        self.translator.answer(None)
        self.assertEqual(self.sent, [])
        self.translator.answer("Guten Morgen")
        self.assertEqual(self.sent, [["Good morning\n(Guten Morgen)"]])
        self.assertEqual(self.news[-1], Reply(1, "Good morning", "Good morning", failed=True, more=("Guten Morgen",)))
        self.assertEqual(self.translator.asked, [])

    def test_without_the_second_language_when_only_that_one_fails(self) -> None:
        self.change(reply_second=True, reply_second_language="de")
        self.controller.say(1, "Hello")
        self.translator.answer("Привет", None)
        self.assertEqual(self.news[-1], Reply(1, "Hello", "Привет", "Russian", missing=("German",)))
        self.assertEqual(self.sent, [["Привет"]])

    def test_an_answer_that_comes_at_once_is_fine(self) -> None:
        def submit(text, language, done, kind="caption", extra=False):
            done(text)
            return True

        self.translator.submit = submit
        self.change(reply_second=True)
        self.controller.say(1, "😂")
        self.assertEqual(self.news, [Reply(1, "😂"), Reply(1, "😂", "😂")])

    def test_the_time_limit(self) -> None:
        self.change(reply_second=True, reply_second_language="de")
        with mock.patch.object(app, "REPLY_SECONDS", 0.1):
            self.controller.say(1, "Hello")
            self.wait_for(lambda: len(self.news) == 2)
            self.assertEqual(self.news[-1], Reply(1, "Hello", "Hello", failed=True, missing=("German",)))
            self.translator.answer("Привет", "Hallo")   # too late
            self.controller.say(2, "Thanks")
            self.translator.answer("Спасибо")   # one is there in time, the other is not
            self.wait_for(lambda: len(self.news) == 4)
            self.assertEqual(self.news[-1], Reply(2, "Thanks", "Спасибо", "Russian", missing=("German",)))
            self.translator.asked.clear()
            self.controller.say(3, "Good night")
            self.translator.asked[1][2]("Gute Nacht")   # and the other way round
            self.wait_for(lambda: len(self.news) == 6)
        self.assertEqual(self.news[-1], Reply(3, "Good night", "Good night", failed=True, more=("Gute Nacht",)))
        self.assertEqual(self.sent, [["Hello"], ["Спасибо"], ["Good night\n(Gute Nacht)"]])

    def test_replies_leave_in_the_order_in_which_they_were_typed(self) -> None:
        for number, text in enumerate(("one", "two", "three"), 1):
            self.controller.say(number, text)
        self.change(caption_language="de", reply_translate=False)   # these three are not lost
        self.controller.say(4, "four")
        self.assertEqual([(reply.sent, reply.waits) for reply in self.news], [("", False)] * 3 + [("", True)])
        requests, self.translator.asked = self.translator.asked, []
        requests[2][2]("три")
        requests[2][2]("drei")   # what is decided stays
        requests[1][2](None)
        self.assertEqual(self.sent, [])
        requests[0][2]("один")
        self.assertEqual(self.sent, [["один"], ["two"], ["три"], ["four"]])
        self.assertEqual([(reply.id, reply.failed) for reply in self.news[4:]],
                         [(1, False), (2, True), (3, False), (4, False)])

    def test_vrchat_off_drops_what_waits(self) -> None:
        self.controller.say(1, "Hello")
        self.controller.say(2, "Secret")
        self.change(vrchat=False)
        self.chatbox.close.assert_called_once_with()
        off = [Reply(1, "Hello", "Hello", delivered=False), Reply(2, "Secret", "Secret", delivered=False)]
        self.assertEqual(self.news[2:], off)
        self.translator.answer("Привет")
        self.controller.say(3, "Three")
        self.change(vrchat=True)
        self.translator.answer("Секрет")
        self.assertEqual(self.news[4:], [Reply(3, "Three", "Three", delivered=False)])
        self.chatbox.say.assert_not_called()
        self.controller._chatbox_jobs = 0   # connected again
        self.controller.say(4, "Four")
        self.translator.answer("Четыре")
        self.assertEqual(self.sent, [["Четыре"]])
        self.assertEqual([reply.id for reply in self.news[5:]], [4, 4])

    def test_vrchat_off_also_tells_what_the_chatbox_still_held(self) -> None:
        for number, text in enumerate(("one", "two", "three"), 1):
            self.controller.say(number, text)
        self.translator.answer("один", "два")   # both are called sent, but the second one waits for its turn
        self.assertEqual([reply.delivered for reply in self.news[3:]], [True, True])
        meanings = [done for _, _, done, kind in self.translator.asked if kind == "check"]
        self.chatbox.close.return_value = [1]
        self.change(vrchat=False)
        off = [Reply(2, "two", "two", delivered=False), Reply(3, "three", "three", delivered=False)]
        self.assertEqual(self.news[5:], off)
        meanings[1]("two")   # nobody got these words
        self.assertEqual(self.news[7:], [])
        meanings[0]("one")
        self.assertEqual(self.news[7:], [Reply(1, "one", "один", "Russian", meaning="one")])

    def test_vrchat_off_in_the_middle_of_a_long_reply(self) -> None:
        self.controller.say(1, "one")
        self.controller.say(2, "long")
        self.translator.answer("один", "очень " * 60)
        cut = self.news[-1]
        self.assertEqual((cut.id, cut.parts, cut.delivered), (2, 3, True))
        self.chatbox.close.return_value = [2]   # its first message is there already
        self.change(vrchat=False)
        self.assertEqual(self.news[4:], [replace(cut, delivered=False, unsent=2)])

    def test_vrchat_off_at_the_moment_of_the_news(self) -> None:
        arrived = []

        def emit(reply: Reply) -> None:
            if reply.language:   # the news that it was sent is on its way, and is overtaken
                self.chatbox.close.return_value = [1]
                self.change(vrchat=False)
            arrived.append(reply)

        self.bridge.reply.emit.side_effect = emit
        self.controller.say(1, "one")
        self.translator.answer("один")
        off = Reply(1, "one", "one", delivered=False)
        self.assertEqual(arrived, [Reply(1, "one"), off, Reply(1, "one", "один", "Russian"), off])

    def test_a_translator_that_starts_again_loses_nothing(self) -> None:
        self.controller.say(1, "Hello")
        self.controller._stop_part("_translator")
        self.assertEqual(self.news[-1], Reply(1, "Hello", "Hello", failed=True))

    def test_the_last_words_are_sent_when_the_program_closes(self) -> None:
        self.change(reply_second=True, reply_second_language="de")
        self.controller.say(1, "Hello")
        self.controller.say(2, "Bye")
        self.translator.answer("Привет")
        order = mock.Mock()
        order.attach_mock(self.chatbox, "chatbox")
        self.controller.stop()
        self.assertEqual([call[0] for call in order.mock_calls],
                         ["chatbox.say", "chatbox.say", "chatbox.forget_captions", "chatbox.stop"])
        self.assertEqual(self.sent, [["Привет"], ["Bye"]])
        self.assertEqual(self.translator.asked, [])   # nobody asks for a meaning any more
        self.assertEqual(len(self.news), 2)   # the window is closed, it hears nothing any more

    def test_answers_and_the_time_limit_at_the_same_moment(self) -> None:
        count, told, lock = 120, {}, threading.Lock()

        def tell(reply: Reply) -> None:
            with lock:
                told.setdefault(reply.id, []).append(reply)

        self.bridge.reply.emit.side_effect = tell
        self.change(caption_language="ru")   # without the way back
        slowest = 0.0
        with mock.patch.object(app, "REPLY_SECONDS", 0.03):
            for number in range(count):
                started = time.perf_counter()
                self.controller.say(number, f"word {number}")
                slowest = max(slowest, time.perf_counter() - started)
                done = self.translator.asked.pop()[2]
                # Two answers and the time limit come together, from three threads.
                for text in (f"слово {number}", f"другое {number}"):
                    timer = threading.Timer(0.03, done, (text,))
                    timer.daemon = True
                    timer.start()
            self.wait_for(lambda: self.chatbox.say.call_count == count and all(len(n) == 2 for n in told.values()))
            time.sleep(0.1)
        self.assertEqual([message[0].split()[1] for message in self.sent], [str(n) for n in range(count)])
        for number, news in told.items():
            self.assertEqual([bool(reply.sent) for reply in news], [False, True])
            self.assertEqual([news[1].sent], self.sent[number])
        self.assertLess(slowest, 0.5, "the window must not wait")

    def test_captions_ask_for_their_own_language(self) -> None:
        self.controller._check_vrchat = mock.Mock()
        self.change(vrchat_captions=True, caption_language="ko")

        def push() -> None:
            self.controller._on_caption(Caption(1, "Hello!", "German", True, time.time(), 1.0, 0.5))

        push()
        self.assertEqual(self.translator.requests(), [("Hello!", "ko", "caption")])
        self.translator.answer("안녕!")
        self.chatbox.caption.assert_called_once_with("안녕!")
        push()
        self.change(caption_language="fr")   # the Korean answer is old now
        self.translator.answer("안녕!")
        self.assertEqual(self.bridge.caption.emit.call_args.args[0].text, "Hello!")
        push()
        self.assertEqual(self.translator.requests(), [("Hello!", "fr", "caption")])
        self.translator.answer(None)
        self.chatbox.caption.assert_called_once()   # English is for the person only
        self.change(caption_language="en")   # the translator still runs for the replies
        push()
        self.assertEqual(self.translator.asked, [])
        self.assertEqual(self.chatbox.caption.call_count, 2)


class FakeWindow(QObject):
    """Has the signals of the real window. Nothing appears on the screen."""

    settings_changed = Signal(object)
    repair_requested = Signal()
    say = Signal(int, str)
    say_in = Signal(int, str, str)
    reply_in = Signal(str)
    delete_logs = Signal()
    look_logs = Signal()
    typing = Signal(bool)
    paused = Signal(bool)
    microphone = Signal(bool)
    vr_pin = Signal()
    vr_test = Signal()
    voice_look = Signal()
    ai_voice = Signal(str, str)
    find_voices = Signal()
    voice_test = Signal()
    open_link = Signal(str)
    closing = Signal()
    update_wanted = Signal()
    update_cancelled = Signal()
    update_check = Signal()
    restart_wanted = Signal()

    def __init__(self, settings: Settings, journal: mock.Mock) -> None:
        super().__init__()
        self.settings = settings
        for name in ("show_caption", "show_sound", "set_status", "set_level", "set_talking", "show",
                     "set_microphone", "set_own_level", "hear_own_words", "show_voice_state",
                     "show_voice_news", "show_ai_voice",
                     "show_found_voices", "show_problem_log"):
            setattr(self, name, mock.Mock())
        self.show_reply_news, self.show_update = journal.show_reply_news, journal.show_update

    def close(self) -> None:
        self.closing.emit()
        QApplication.quit()


class MainTest(unittest.TestCase):
    """The whole program with stand-ins for its parts: only the wiring is real."""

    def run_main(self, act, **settings) -> tuple[mock.Mock, Settings]:
        """Start the program and call act(window, journal, bridge) in it. Gives all calls and the saved settings."""
        journal, made, problems = mock.Mock(), {}, []
        journal.updater.launch.return_value = True

        def make_window(settings, *_):
            made["window"] = FakeWindow(settings, journal)
            return made["window"]

        def controller(root, settings, bridge):
            made["bridge"] = bridge
            return journal.controller

        def begin() -> None:
            try:
                act(made["window"], journal, made["bridge"])
            except Exception as error:   # Qt would only print it
                problems.append(error)
                made["window"].close()

        journal.controller.start.side_effect = lambda: app.QTimer.singleShot(0, begin)
        stop = app.QTimer(interval=10_000, singleShot=True)
        stop.timeout.connect(QApplication.quit)
        application = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            Settings(**settings).save(path)
            with (mock.patch.multiple(app, CaptionWindow=make_window, Controller=controller, set_up_log=mock.Mock(),
                                      mark_started=journal.mark_started, QMessageBox=journal.message,
                                      is_only_copy=lambda root: True, STARTED_AFTER=20, LOOK_AFTER=60),
                  mock.patch.object(app, "Updater", side_effect=lambda *a: journal.new_updater(*a) and journal.updater)):
                stop.start()
                self.assertEqual(app.main(Path(folder)), 0)
                self.assertTrue(stop.isActive(), "the program did not close")
                stop.stop()
            shiboken6.delete(made["window"])   # and its timers, as at the end of the real program
            self.assertEqual(problems, [])
            saved = Settings.load(path)
            journal.new_updater.assert_called_once_with(Path(folder), __version__, mock.ANY)
            if journal.mark_started.called:
                journal.mark_started.assert_called_once_with(Path(folder))
        del application
        return journal, saved

    @staticmethod
    def names(journal: mock.Mock) -> list[str]:
        return [call[0] for call in journal.mock_calls]

    def test_looks_once_a_day_and_loses_no_settings(self) -> None:
        early = []

        def act(window, journal, bridge) -> None:
            window.settings.font_size = 40   # changed by the person just before the look
            path = journal.new_updater.call_args.args[0] / "settings.json"
            app.QTimer.singleShot(200, lambda: (early.append(Settings.load(path)), window.close()))

        before = int(time.time())
        journal, saved = self.run_main(act, update_checked=before - 90_000)   # it marks once, not also when it closes
        journal.updater.check.assert_called_once_with()
        journal.mark_started.assert_called_once()
        self.assertEqual(early, [saved], "saved at once, not only at the end")
        self.assertGreaterEqual(saved.update_checked, before)
        self.assertEqual(saved.font_size, 40)
        self.assertEqual(self.names(journal)[-2:], ["controller.stop", "updater.stop"])
        journal.updater.launch.assert_not_called()

        for values in (dict(update_checked=before - 3600), dict(check_updates=False)):
            journal, saved = self.run_main(lambda window, *_: app.QTimer.singleShot(150, window.close), **values)
            journal.updater.check.assert_not_called()
            self.assertEqual(saved.update_checked, values.get("update_checked", 0))

    def test_the_problem_log(self) -> None:
        asked, texts, before = [], [], sys.excepthook

        def act(window, journal, bridge) -> None:
            def broken() -> None:
                raise ValueError("private words")

            def end() -> None:
                texts.append("\n".join(path.read_text("utf-8") for path in
                                       (journal.new_updater.call_args.args[0] / "problem-logs").glob("*.txt")))
                window.close()

            window.settings.send_logs = True
            window.settings_changed.emit(window.settings)
            app.QTimer.singleShot(20, broken)
            app.QTimer.singleShot(150, end)

        with (mock.patch.object(app.problem_log, "PUBLIC_KEY", "UlNBMQ=="), mock.patch("sys.stderr"),
              mock.patch.object(app.problem_log, "lock", return_value=b"box"),
              mock.patch.object(app.ProblemLog, "_ask", lambda self, *what: asked.append(what[:2]) or 0)):
            _, saved = self.run_main(act)
        self.assertTrue(saved.send_logs)
        self.assertRegex(texts[0], r"ERROR app: the window had a problem: ValueError at test_app\.py:\d+ broken\n")
        self.assertNotIn("private", texts[0])
        self.assertEqual({method for method, _ in asked}, {"PUT"})
        self.assertIs(sys.excepthook, before)
        self.assertFalse([one for one in logging.getLogger("voicecaptions").handlers if isinstance(one, app.ProblemLog)])

    def test_when_a_look_is_due(self) -> None:
        hour, now = 3600, 1_800_000_000
        for checked, due in ((0, True), (now - 21 * hour, True), (now - 19 * hour, False), (now, False),
                             (now + 60, True), (now + 90 * 24 * hour, True)):
            self.assertIs(app.update_check_due(Settings(update_checked=checked), now), due, checked)
            self.assertFalse(app.update_check_due(Settings(update_checked=checked, check_updates=False), now))

    def test_a_version_that_waits_is_found_again_at_the_next_start(self) -> None:
        for state, ignored, again in (("available", "", True), ("ready", "", True), ("available", "1.9.0", True),
                                      ("available", "2.0.0", False), ("none", "", False), ("error", "", False)):
            def act(window, journal, bridge) -> None:
                news = UpdateStatus(state, "2.0.0")
                journal.updater.check.side_effect = lambda: threading.Thread(target=bridge.update.emit, args=(news,)).start()
                app.QTimer.singleShot(200, window.close)

            before = int(time.time())
            journal, saved = self.run_main(act, ignored_update=ignored)
            journal.updater.check.assert_called_once_with()
            journal.show_update.assert_called_once()
            self.assertEqual(app.update_check_due(saved, time.time()), again, (state, ignored))
            self.assertTrue(again or saved.update_checked >= before)

    def test_the_buttons_and_the_news(self) -> None:
        news, reply = UpdateStatus("none"), Reply(1, "Hello")

        def act(window, journal, bridge) -> None:
            journal.new_updater.call_args.args[2](news)
            bridge.reply.emit(reply)
            for signal in (window.update_check, window.update_wanted, window.update_cancelled):
                signal.emit()
            window.say.emit(3, "Hi")
            window.close()

        journal, _ = self.run_main(act, check_updates=False)
        journal.show_update.assert_called_once_with(news)
        journal.show_reply_news.assert_called_once_with(reply)
        journal.updater.check.assert_called_once_with(asked=True)
        journal.updater.download.assert_called_once_with()
        journal.updater.cancel.assert_called_once_with()
        journal.controller.say.assert_called_once_with(3, "Hi")

    def test_restart_now_starts_the_update_as_the_very_last_thing(self) -> None:
        def act(window, journal, bridge) -> None:
            window.settings.font_size = 33
            window.restart_wanted.emit()

        journal, saved = self.run_main(act, check_updates=False)
        self.assertEqual(self.names(journal)[-2:], ["controller.stop", "updater.launch"])
        self.assertEqual(saved.font_size, 33)

        def broken(window, journal, bridge) -> None:
            journal.updater.launch.return_value = False
            window.restart_wanted.emit()

        journal, _ = self.run_main(broken, check_updates=False)
        journal.message.warning.assert_called_once_with(None, "Voice Captions", app.NOT_UPDATED)


class ListeningTest(unittest.TestCase):
    def test_sees_open_and_closed_ports(self) -> None:
        for address in ("127.0.0.1", "0.0.0.0"):
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as game:
                game.bind((address, 0))
                port = game.getsockname()[1]
                self.assertTrue(vrchat.is_listening("127.0.0.1", port))
            self.assertFalse(vrchat.is_listening("127.0.0.1", port))

    def test_another_pc_is_never_called_closed(self) -> None:
        self.assertTrue(vrchat.is_listening("192.168.1.20", 9))


class StartTest(unittest.TestCase):
    def test_only_a_second_copy_from_the_same_folder_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
            (Path(one) / "running.lock").write_text("left over", encoding="utf-8")
            self.assertTrue(app.is_only_copy(Path(one)))
            self.assertFalse(app.is_only_copy(Path(one.upper())))
            self.assertTrue(app.is_only_copy(Path(two)))

    def test_a_log_that_cannot_be_written_does_not_stop_the_program(self) -> None:
        logger, hook = app.logging.getLogger("voicecaptions"), threading.excepthook
        before = list(logger.handlers)
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "log.txt").mkdir()   # opening it fails, like a write-protected file
            try:
                app.set_up_log(Path(folder))
            finally:
                logger.handlers[:] = before
                threading.excepthook = hook

    def test_the_log_has_no_name_of_the_person(self) -> None:
        try:
            open(Path.home() / "no such folder" / "a.txt")
        except OSError as error:
            info = (type(error), error, error.__traceback__)
        record = app.logging.LogRecord("x", 40, "", 0, "cannot write %s", (str(Path.home()).upper(),), info)
        text = app._PrivateFormatter("%(message)s").format(record)
        self.assertIn("cannot write %USERPROFILE%\n", text)
        self.assertIn("'%USERPROFILE%\\\\no such folder", text)
        self.assertNotIn(Path.home().name.lower(), text.lower().replace(str(ROOT).lower(), ""))

    def test_missing_and_partly_copied_files_are_named(self) -> None:
        import run
        import setup
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            files = [(root / "models" / path.name, url, size and 10, digest) for path, url, size, digest in setup.FILES]
            digests = {"whisper-server.exe": hashlib.sha256(b"").hexdigest()}
            with (mock.patch.object(run, "ROOT", root), mock.patch.object(setup, "FILES", files),
                  mock.patch.object(setup, "ENGINE", root / "engine"), mock.patch.object(setup, "ENGINE_FILES", digests)):
                self.assertEqual(len(run.bad_files()), 6 + 1 + 4)
                for name in ("libs/installed.txt", "engine/bin/Release/whisper-server.exe",
                             *(f"engine/bin/Release/{name}" for name in setup.RUNTIME_FILES)):
                    (root / name).parent.mkdir(parents=True, exist_ok=True)
                    (root / name).touch()
                (root / "models").mkdir()
                for path, _, size, _ in files:
                    path.write_bytes(bytes(size or 0))
                self.assertEqual(run.bad_files(), [])
                best = root / "models" / setup.SMALL_MODEL
                best.unlink()
                self.assertEqual(run.bad_files(), [setup.SMALL_MODEL])
                (root / "models" / setup.FULL_MODEL).write_bytes(bytes(9))   # the big one of an older version: damaged
                with mock.patch.object(setup, "FULL_MODEL_SIZE", 10):
                    self.assertEqual(run.bad_files(), [setup.SMALL_MODEL])
                with mock.patch.object(setup, "FULL_MODEL_SIZE", 9):         # good: the engine makes the small one
                    self.assertEqual(run.bad_files(), [])
                best.write_bytes(bytes(9))
                self.assertEqual(run.bad_files(), [setup.SMALL_MODEL])
                (root / "engine/bin/Release/whisper-server.exe").write_bytes(b"damaged")
                (root / "engine/bin/Release/vcomp140.dll").unlink()
                self.assertEqual(run.bad_files()[1:], ["whisper-server.exe", "vcomp140.dll"])

    def test_incomplete_python_parts_are_noticed(self) -> None:
        import setup
        self.assertTrue(setup.packages_work())
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(setup, "LIBS", Path(folder)):
            (Path(folder) / "installed.txt").write_text("\n".join(setup.PACKAGES), encoding="utf-8")
            self.assertFalse(setup.packages_work())
            with (mock.patch.object(setup.subprocess, "run", return_value=mock.Mock(returncode=1)) as run,
                  mock.patch.object(setup.importlib.util, "find_spec") as find_pip):
                setup.install_packages()
                self.assertIn("pip", run.call_args.args[0])
                find_pip.return_value = None   # the Python that comes with the exe cannot install anything
                with self.assertRaisesRegex(SystemExit, "Unzip VoiceCaptions.zip again"):
                    setup.install_packages()


    def test_the_engine_is_taken_from_the_zip_only_when_needed(self) -> None:
        import setup
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "PySide6").mkdir()
            for name in setup.RUNTIME_FILES:
                (root / "PySide6" / name).touch()
            digests = {name: hashlib.sha256(name.encode()).hexdigest() for name in ("whisper-server.exe", "ggml.dll")}
            with zipfile.ZipFile(root / "whisper-bin-x64-vulkan.zip", "w") as archive:
                for name in (*digests, "SDL2.dll"):
                    archive.writestr(f"Release/{name}", name)
            with (mock.patch.object(setup, "ENGINE", root), mock.patch.object(setup, "LIBS", root),
                  mock.patch.object(setup, "ENGINE_FILES", digests)):
                self.assertEqual(len(setup.bad_engine_files()), 6)
                setup.prepare_engine()
                self.assertEqual(setup.bad_engine_files(), [])
                self.assertFalse((root / "bin/Release/SDL2.dll").exists())
                (root / "whisper-bin-x64-vulkan.zip").unlink()   # as in the release
                setup.prepare_engine()
                (root / "bin/Release/ggml.dll").write_bytes(b"damaged")
                self.assertEqual(setup.bad_engine_files(), ["ggml.dll"])
                with mock.patch.object(setup.zipfile, "ZipFile", side_effect=PermissionError):
                    with self.assertRaisesRegex(SystemExit, "Close Voice Captions first"):
                        setup.prepare_engine()


class OlderCpuTest(unittest.TestCase):
    def test_one_soft_warning_after_start_even_if_the_engine_restarts(self) -> None:
        bridge = mock.Mock()
        controller = app.Controller(ROOT, Settings(), bridge)
        self.addCleanup(controller.stop)
        engine = controller._engine = mock.Mock(safe=False, fast=True, experimental=False)
        controller._on_speech_status("ok", "Ready")
        engine.experimental = True
        controller._on_speech_status("waiting", "Loading")
        note = mock.call("notice", "warning", app.SpeechEngine.EXPERIMENTAL)
        self.assertNotIn(note, bridge.status.emit.call_args_list)
        for _ in range(2):
            controller._on_speech_status("ok", "Ready")
        self.assertEqual(bridge.status.emit.call_args_list.count(note), 1)


class SettingsTest(unittest.TestCase):
    def test_saves_loads_and_survives_damage(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            self.assertEqual(Settings.load(path), Settings())
            wanted = Settings(source="app:VRChat.exe", font_size=40, sounds_off=["dog"], geometry=[1, 2, 3, 4])
            wanted.save(path)
            self.assertEqual(Settings.load(path), wanted)
            path.write_text('{"font_size": 9999, "live": "yes", "geometry": [1], "sounds_off": [3],'
                            ' "vrchat_port": 0, "model": "x", "new": 1}', encoding="utf-8")
            self.assertEqual(Settings.load(path), Settings(font_size=72))
            for damaged in ("", "[1]", "{", "null"):
                path.write_text(damaged, encoding="utf-8")
                self.assertEqual(Settings.load(path), Settings())


if __name__ == "__main__":
    unittest.main()
