"""Two caption languages and three reply languages: in the settings, in the controller, and in the whole program.

What the translator, VRChat and XSOverlay do with one text is tested in the files of these parts, the window in test_ui.
"""

from __future__ import annotations

import json
import random
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "libs"), str(ROOT), str(ROOT / "tests")]

import numpy as np  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

import test_app  # noqa: E402
import test_replies  # noqa: E402
from voicecaptions import app, speech, vrchat  # noqa: E402
from voicecaptions.events import Caption, Reply, SoundEvent  # noqa: E402
from voicecaptions.settings import Settings  # noqa: E402

LIMITS = dict(app.SECOND_SECONDS)


class SettingsTest(unittest.TestCase):
    def load(self, **data) -> Settings:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            return Settings.load(path)

    def test_the_file_of_1_3_0_means_the_same(self) -> None:
        s = self.load(caption_language="fr", reply_translate=True, reply_language="ru", reply_second=True,
                      reply_second_language="en")
        self.assertEqual((s.caption_languages(), s.reply_languages()), (["fr"], ["ru", "en"]))
        s = Settings()
        self.assertEqual((s.caption_languages(), s.reply_languages(), s.needs_translator()), (["en"], [], False))

    def test_which_languages_count(self) -> None:
        s = self.load(caption_language="fr", caption_second=True, caption_second_language="xx", reply_translate=True,
                      reply_language="ru", reply_second=False, reply_third=True, reply_third_language="ko")
        self.assertEqual(s.caption_languages(), ["fr", "en"])  # a wrong code becomes the default
        self.assertEqual(s.reply_languages(), ["ru"])          # the third one only counts together with the second
        s.reply_second = True
        self.assertEqual(s.reply_languages(), ["ru", "en", "ko"])
        s.reply_third_language = "ru"
        self.assertEqual(s.reply_languages(), ["ru", "en"])    # never the same twice
        s.reply_third_language = ""
        self.assertEqual(s.reply_languages(), ["ru", "en"])
        s.vrchat = False
        self.assertEqual(s.reply_languages(), [])
        s = Settings(caption_second=True, caption_second_language="ko")
        self.assertEqual((s.caption_languages(), s.needs_translator()), (["en", "ko"], True))
        s.caption_second_language = "en"
        self.assertEqual((s.caption_languages(), s.needs_translator()), (["en"], False))
        s = self.load(caption_language="xx", reply_language="xx", reply_second_language="xx", reply_third_language="xx")
        self.assertEqual((s.caption_language, s.reply_language, s.reply_second_language, s.reply_third_language),
                         ("en", "", "en", ""))


class TwoLanguagesCase(test_app.TranslatedCase):
    """French above, Korean under it. Both also go to VRChat and XSOverlay. Nothing is late by itself."""

    def setUp(self) -> None:
        super().setUp()
        self.wait(vrchat=60, xsoverlay=60)
        self.change(reply_translate=False, vrchat_captions=True, xs_captions=True, caption_language="fr",
                    caption_second=True, caption_second_language="ko")
        self.xsoverlay = self.controller._xsoverlay = mock.Mock()
        self.controller._check_vrchat = mock.Mock()

    def wait(self, **seconds: float) -> None:
        """How long the outputs wait for the second language."""
        patch = mock.patch.dict(app.SECOND_SECONDS, seconds)
        patch.start()
        self.addCleanup(patch.stop)

    def push(self, id: int = 1, text: str = "Hello!", final: bool = True) -> None:
        self.controller._on_caption(Caption(id, text, "German", final, 100.0 + id, 1.0, 0.5))

    def times_of_second(self, *seconds: float) -> None:
        """Lines whose second language came this long after the first one."""
        for number, wait in enumerate(seconds):
            self.push(900 + number)
            self.translator.answer("Salut !")
            time.sleep(wait)
            self.translator.answer("안녕!")

    @property
    def shown(self) -> list[tuple[str, str, bool]]:
        """What the window got: the first language, what stands under it, and whether the line is finished."""
        captions = [call.args[0] for call in self.bridge.caption.emit.call_args_list]
        for caption in captions:
            self.assertFalse(caption.second and caption.second_note)
        return [(caption.text, caption.second or caption.second_note, caption.final) for caption in captions]

    @property
    def public(self) -> list[tuple[str, ...]]:
        return [call.args for call in self.chatbox.caption.call_args_list]

    @property
    def popups(self) -> list[tuple[str, ...]]:
        return [call.args[1:] for call in self.xsoverlay.caption.call_args_list]


class CaptionsTest(TwoLanguagesCase):
    def test_one_line_from_start_to_end(self) -> None:
        self.push(final=False)
        self.push()
        self.assertEqual(self.translator.requests(), [("Hello!", "fr", "caption"), ("Hello!", "ko", "caption+")])
        self.translator.answer("Salut !")
        self.assertEqual((self.public, self.popups), ([], []))   # the others get both at once
        self.translator.answer("안녕!")
        self.assertEqual(self.shown, [("Hello!", "…", False)] * 2 + [("Salut !", "…", True), ("Salut !", "안녕!", True)])
        self.assertEqual((self.public, self.popups), ([("Salut !", "안녕!")],) * 2)
        self.assertEqual(self.xsoverlay.caption.call_args.args[0], "German")
        self.controller._check_vrchat.assert_called_once()

    def test_english_as_second_needs_one_request(self) -> None:
        self.change(caption_second_language="en")
        self.push()
        self.assertEqual(self.translator.requests(), [("Hello!", "fr", "caption")])
        self.translator.answer("Salut !")
        self.assertEqual(self.shown, [("Hello!", "…", False), ("Salut !", "Hello!", True)])
        self.assertEqual((self.public, self.popups), ([("Salut !", "Hello!")],) * 2)
        self.push(2)
        self.translator.answer(None)   # English is there anyway: once, and it is one of the chosen languages
        self.assertEqual(self.shown[-1], ("Hello!", "", True))
        self.assertEqual((self.public[-1], self.popups[-1]), (("Hello!",),) * 2)

    def test_english_as_first_is_there_at_once(self) -> None:
        self.change(caption_language="en")
        self.push()
        self.assertEqual(self.shown, [("Hello!", "…", True)])
        self.assertEqual(self.bridge.caption.emit.call_args.args[0].delay, 0.5)
        self.assertEqual(self.translator.requests(), [("Hello!", "ko", "caption+")])
        self.translator.answer("안녕!")
        self.assertEqual(self.shown[1:], [("Hello!", "안녕!", True)])
        self.assertEqual(self.bridge.caption.emit.call_args.args[0].delay, 0.5)
        self.assertEqual((self.public, self.popups), ([("Hello!", "안녕!")],) * 2)

    def test_the_delay_ends_with_the_first_language(self) -> None:
        now = [1000.0]
        with mock.patch.object(app, "time", mock.Mock(wraps=time, monotonic=lambda: now[0])):
            self.push()
            for wait, answer in ((0.8, "Salut !"), (0.4, "안녕!")):
                now[0] += wait
                self.translator.answer(answer)
        self.assertEqual([round(call.args[0].delay, 2) for call in self.bridge.caption.emit.call_args_list], [0.5, 1.3, 1.3])
        self.assertEqual([round(seconds, 2) for seconds in self.controller._second_took], [0.4])
        self.assertEqual(self.xsoverlay.caption.call_args.args[0], "German")
        self.controller._on_caption(Caption(2, "Hi", "", True, 200.0, 1.0, 0.5))
        self.translator.answer("Salut !", "안녕!")
        self.assertEqual(self.xsoverlay.caption.call_args.args[0], "Someone")

    def test_the_same_strong_words_are_sent_once(self) -> None:
        self.push(text="Oh shit!")
        self.translator.answer(*["Merde !  [Oh shit!]"] * 2)
        self.assertEqual(self.public, [("Merde ! [shit]",)])

    def test_the_second_language_still_comes_when_the_first_did_not_work(self) -> None:
        self.times_of_second(0)
        self.chatbox.caption.reset_mock()
        self.controller._second_took.extend([9.0] * 5)   # so slow that nobody waits for it
        self.push()
        self.translator.answer(None)
        self.assertEqual(self.public, [])
        self.translator.answer("안녕!")
        self.assertEqual(self.public, [("안녕!",)])

    def test_vrchat_gets_only_the_first_language_together_with_live_words(self) -> None:
        s = Settings()
        self.assertEqual((s.vrchat_second, s.vrchat_live, s.chats_both()), (False, False, True))
        self.change(live_translate=True, vrchat_live=True)
        self.push()
        self.translator.answer("Salut !")
        self.assertEqual((self.public, self.popups), ([("Salut !",)], []))   # it does not wait, XSOverlay does
        self.translator.answer("안녕!")
        self.assertEqual((self.public, self.popups), ([("Salut !",)], [("Salut !", "안녕!")]))
        self.push(2)
        self.translator.answer(None, "안녕!")
        self.assertEqual(len(self.public), 1, "not the second one in place of the first")
        self.change(caption_language="en")
        self.push(3)
        self.assertEqual(self.public[1:], [("Hello!",)])
        self.assertEqual(self.controller._spoken["vrchat"], [])
        self.translator.answer("안녕!")
        for choice in (dict(vrchat_second=True), dict(vrchat_second=False, vrchat_live=False)):
            self.change(**choice)
            self.push(4)
            self.translator.answer("안녕!")
            self.assertEqual(self.public[-1], ("Hello!", "안녕!"), choice)

    def test_the_choice_changes_while_a_line_waits(self) -> None:
        self.push()
        self.translator.answer("Salut !")
        self.assertEqual(self.public, [])
        self.change(live_translate=True, vrchat_live=True)
        self.chatbox.forget_second.assert_called_once()
        self.chatbox.forget_captions.assert_not_called()
        self.translator.answer("안녕!")
        self.assertEqual((self.public, self.popups), ([("Salut !",)], [("Salut !", "안녕!")]))   # it is not lost
        self.assertEqual(self.shown[-1], ("Salut !", "안녕!", True))
        for number, choice in enumerate((dict(vrchat_second=True), dict(vrchat_second=False), dict(live=False),
                                         dict(live=True), dict(vrchat_live=False)), 2):
            self.push(number)
            self.change(**choice)
            self.translator.answer("Salut !")
            self.translator.answer("안녕!")
            self.assertEqual((self.public[-1][0], len(self.public), len(self.popups)), ("Salut !", number, number), choice)
            if not self.controller.settings.chats_both():
                self.assertEqual(self.public[-1], ("Salut !",))

    def test_a_sound_does_not_overtake_the_words(self) -> None:
        self.change(vrchat_sounds=True, xs_sounds=True)
        self.xsoverlay = self.controller._xsoverlay = mock.Mock()
        self.push()
        self.translator.answer("Salut !")
        self.controller._on_sound(SoundEvent("laugh", "Laugh", "😂", 1.0, time.time()))
        self.assertEqual(self.public, [("Salut !",), ("😂 Laugh",)])
        self.assertEqual([call[0] for call in self.xsoverlay.method_calls], ["caption", "notify"])
        self.translator.answer("안녕!")
        self.assertEqual(self.shown[-1], ("Salut !", "안녕!", True))   # the window still gets both
        self.assertEqual(len(self.public), 2)

    def test_what_does_not_work(self) -> None:
        self.push()
        self.translator.answer("Salut !", None)
        self.assertEqual(self.shown[-1], ("Salut !", "Korean: not translated", True))
        self.assertEqual((self.public, self.popups), ([("Salut !",)],) * 2)
        self.push(2)
        self.translator.answer(None, "안녕!")
        self.assertEqual(self.shown[-1], ("Hello!", "안녕!", True))
        self.assertEqual((self.public[-1], self.popups[-1]), (("안녕!",), ("Hello!", "안녕!")))
        self.push(3)
        self.translator.answer(None, None)
        self.assertEqual(self.shown[-1], ("Hello!", "Korean: not translated", True))
        self.assertEqual(len(self.public), 2, "nobody else gets English because of an error")
        self.assertEqual(self.popups[-1], ("Hello!",))

    def test_the_same_words_are_there_once(self) -> None:
        self.push(1, "VRChat")
        self.translator.answer("VRChat", "vrchat")
        self.assertEqual(self.shown[-1], ("VRChat", "", True))
        self.assertEqual((self.public, self.popups), ([("VRChat",)],) * 2)
        self.push(2, "lol")   # the first one did not work, but the second one was chosen too
        self.translator.answer(None, "lol")
        self.assertEqual((self.public[-1], self.popups[-1]), (("lol",),) * 2)

    def test_the_private_notes_stay_with_the_first_language(self) -> None:
        self.push(1, f"Come here {app.MISSED}")
        self.translator.answer("Viens ici", "이리 와")
        self.assertEqual(self.shown[-1], (f"Viens ici {app.MISSED}", "이리 와", True))
        self.assertEqual((self.public, self.popups), ([("Viens ici", "이리 와")],) * 2)
        self.push(2, "Hm", False)
        self.push(2, "")   # it was not speech
        self.assertEqual(self.shown[-1], ("", "", True))
        self.push(3, app.UNCLEAR)
        self.assertEqual(self.shown[-1], (app.UNCLEAR, "", True))
        self.assertEqual((self.translator.asked, len(self.public)), ([], 1))

    def test_strong_words_show_the_english_line_once(self) -> None:
        source = "What the fuck was that"
        self.push(1, source)
        self.translator.answer(f"C'était quoi ?  [{source}]", f"뭐였어?  [{source}]")
        self.assertEqual(self.shown[-1], (f"C'était quoi ?  [{source}]", "뭐였어?", True))
        self.assertEqual(self.public, [("C'était quoi ? [fuck]", "뭐였어?")])
        self.change(caption_second_language="en")   # English has its own place then
        self.push(2, source)
        self.translator.answer(f"C'était quoi ?  [{source}]")
        both = "C'était quoi ?", source
        self.assertEqual((self.shown[-1], self.popups[-1]), ((*both, True), both))
        self.assertEqual(self.public[-1], ("C'était quoi ? [fuck]", source))
        self.change(caption_language="en", caption_second_language="ko")
        self.push(3, source)
        self.translator.answer(f"뭐였어?  [{source}]")
        self.assertEqual(self.shown[-1], (source, "뭐였어?", True))


class WaitingTest(TwoLanguagesCase):
    """VRChat and XSOverlay cannot change a text later."""

    def test_each_output_has_its_own_limit(self) -> None:
        self.assertEqual((LIMITS, app.SECOND_IS_SLOW, app.REPLY_SECONDS), (dict(vrchat=2.0, xsoverlay=0.5), 1.0, 7.0))
        self.wait(vrchat=0.8, xsoverlay=0.05)
        self.push()
        time.sleep(0.1)
        self.assertEqual((self.public, self.popups), ([], []), "the time begins with the first language")
        self.translator.answer("Salut !")
        self.wait_for(lambda: self.popups)
        self.assertEqual((self.public, self.popups), ([], [("Salut !",)]))
        self.translator.answer("안녕!")
        self.assertEqual(self.public, [("Salut !", "안녕!")])
        self.push(2)
        begin = time.monotonic()
        self.translator.answer("Salut !")
        self.wait_for(lambda: len(self.public) == 2)
        self.assertGreater(time.monotonic() - begin, 0.7)
        self.assertEqual(self.public[1], ("Salut !",))
        self.translator.answer("안녕!")
        self.assertEqual(self.shown[-1], ("Salut !", "안녕!", True), "the window still gets it")
        time.sleep(0.1)
        self.assertEqual((len(self.public), len(self.popups)), (2, 2), "never twice")

    def test_a_line_never_leaves_before_an_older_one(self) -> None:
        self.wait(vrchat=0.05, xsoverlay=0.05)
        self.push(1)
        self.push(2, "Bye!")
        french, korean, french2, korean2 = (done for _, _, done, _ in self.translator.asked)
        french2("Au revoir !")
        korean2("안녕히!")
        time.sleep(0.1)
        self.assertEqual((self.public, self.popups), ([], []))
        self.assertEqual(self.shown[-1], ("Au revoir !", "안녕히!", True), "the window does not wait")
        french("Salut !")
        self.wait_for(lambda: len(self.public) == len(self.popups) == 2)
        self.assertEqual((self.public, self.popups), ([("Salut !",), ("Au revoir !", "안녕히!")],) * 2)
        korean("안녕!")
        self.assertEqual(self.shown[-1], ("Salut !", "안녕!", True))
        self.assertEqual(len(self.public), 2)

    def test_nobody_waits_for_slow_answers_until_they_are_fast_again(self) -> None:
        with mock.patch.object(app, "SECOND_IS_SLOW", 0.2):
            self.times_of_second(0, 0, 0, 0.3, 0.3)   # the middle one is still fast
            self.assertEqual(set(self.public), {("Salut !", "안녕!")})
            self.times_of_second(0.3)
            self.push(1)
            self.translator.answer("Un")
            self.assertEqual((self.public[-1], self.popups[-1]), (("Un",),) * 2)
            self.assertEqual(self.shown[-1], ("Un", "…", True), "the window goes on")
            self.translator.answer("하나")   # fast, and so are the next ones
            self.assertEqual(self.shown[-1], ("Un", "하나", True))
            self.times_of_second(0, 0)
            self.assertEqual(self.public[-1], ("Salut !",))
            self.push(2)
            self.translator.answer("Deux")
            self.assertEqual(self.public[-1], ("Salut !",), "it waits again")
            self.translator.answer("둘")
            self.assertEqual((self.public[-1], self.popups[-1]), (("Deux", "둘"),) * 2)

    def test_lines_that_wait_leave_when_the_answers_turn_out_slow(self) -> None:
        with mock.patch.object(app, "SECOND_IS_SLOW", 0.2):
            for number in (1, 2, 3):
                self.push(number)
            requests, self.translator.asked = self.translator.asked, []
            for number in (0, 2, 4):
                requests[number][2](f"ligne {number}")
            self.assertEqual(self.public, [])
            time.sleep(0.3)
            requests[1][2]("줄")
            self.assertEqual((self.public, self.popups), ([("ligne 0", "줄"), ("ligne 2",), ("ligne 4",)],) * 2)

    def test_an_answer_that_nobody_was_asked_for_does_not_count_as_fast(self) -> None:
        with mock.patch.object(app, "SECOND_IS_SLOW", 0.2):
            self.times_of_second(0.3, 0.3, 0.3)
            self.translator.accepts = False
            for number in range(5):
                self.push(number)
            self.translator.accepts = True
            self.push(9)
            self.translator.answer("Neuf")
            self.assertEqual(self.public[-1], ("Neuf",))

    def test_one_language_waits_for_nothing(self) -> None:
        """As in 1.3.0: also not for an older line."""
        self.change(caption_second=False)
        self.push(1)
        self.translator.accepts = False
        self.push(2, "Bye!")
        self.assertEqual((self.public, self.popups), ([], [("Bye!",)]))
        self.translator.answer("Salut !")
        self.assertEqual((self.public, self.popups), ([("Salut !",)], [("Bye!",), ("Salut !",)]))
        self.assertEqual(self.shown, [("Hello!", "", False), ("Bye!", "", False), ("Bye!", "", True),
                                      ("Salut !", "", True)])


class NotReadyTest(TwoLanguagesCase):
    """"…" and waiting are only for words that can still come."""

    def test_without_a_ready_translator(self) -> None:
        self.translator.ready = self.translator.accepts = False   # it starts, or its files are missing
        self.push(1, final=False)
        self.push(1)
        self.assertEqual(self.shown, [("Hello!", "", False)] * 2 + [("Hello!", "", True)])
        self.assertEqual((self.public, self.popups), ([], [("Hello!",)]))
        self.controller._translator = None   # it could not start
        self.push(2, final=False)
        self.push(2)
        self.assertEqual(self.shown[3:], [("Hello!", "", False), ("Hello!", "", True)])
        self.change(caption_language="en")
        self.push(3)
        self.assertEqual(self.shown[-1], ("Hello!", "", True))
        self.assertEqual((self.public[-1], self.popups[-1]), (("Hello!",),) * 2)
        self.change(caption_language="fr", caption_second_language="en")
        self.push(4)
        self.assertEqual(self.shown[-1], ("Hello!", "", True))

    def test_the_translator_stops_while_lines_wait(self) -> None:
        self.push(1)
        self.translator.answer("Salut !")
        self.push(2, "Bye!")
        self.assertEqual(self.public, [])
        self.controller._stop_part("_translator")   # it starts again, or it is not needed any more
        self.assertEqual((self.public, self.popups), ([("Salut !",)], [("Salut !",), ("Bye!",)]))
        self.assertEqual(self.shown[-2:], [("Salut !", "", True), ("Bye!", "", True)])

    def test_the_server_of_the_translator_dies_while_lines_wait(self) -> None:
        self.push(1)
        self.translator.answer("Salut !")
        self.push(2, "Bye!", final=False)
        self.assertEqual(self.shown[-1], ("Bye!", "…", False))
        self.translator.stop()   # the same translator starts a new server, so it can come back
        self.controller._show_live()   # comes with its new state, see _start_translator
        self.assertEqual(self.shown[-2:], [("Salut !", "", True), ("Bye!", "", False)])
        self.assertEqual((self.public, self.popups), ([("Salut !",)],) * 2)
        self.translator.ready = self.translator.accepts = True
        self.controller._show_live()
        self.assertEqual(self.shown[-1], ("Bye!", "…", False))
        self.push(2, "Bye!")
        self.controller._show_live()   # the line is finished: no old words come back
        self.assertEqual(self.shown[-1], ("Bye!", "…", False))
        self.translator.answer("Au revoir !", "안녕히!")
        self.assertEqual(self.shown[-1], ("Au revoir !", "안녕히!", True))
        count = len(self.shown)
        self.translator.ready = False
        self.controller._show_live()
        self.assertEqual(len(self.shown), count, "nobody talks now")

    def test_the_state_of_the_translator_reaches_the_live_words(self) -> None:
        with mock.patch.object(app, "Translator") as worker:
            self.controller._start_translator()
            tell = worker.call_args.args[1]
            worker.return_value.ready = False
            self.push(1, final=False)
            self.assertEqual(self.shown, [("Hello!", "", False)])
            worker.return_value.ready = True
            tell("ready", "The translator is ready.")
            self.assertEqual(self.shown[1:], [("Hello!", "…", False)])
            tell("ready", "The translator is ready.")
            self.assertEqual(len(self.shown), 2, "only when something changed")
            worker.return_value.ready = False
            tell("waiting", "Restarting the translator.")
            self.assertEqual(self.shown[2:], [("Hello!", "", False)])


class ChangesTest(TwoLanguagesCase):
    """The person changes something while a line waits."""

    def test_the_second_language_is_turned_off(self) -> None:
        self.push(1)
        self.translator.answer("Salut !")
        self.push(2, "Bye!")
        self.push(3, "Wait", final=False)
        self.change(caption_second=False)
        self.assertEqual(self.shown[-3:], [("Wait", "", False), ("Salut !", "", True), ("Bye!", "", False)])
        self.translator.answer("안녕!")   # nobody wants it any more
        self.assertEqual(self.shown[-1], ("Bye!", "", False))
        self.translator.answer("Au revoir !", "안녕히!")   # French is still wanted
        self.assertEqual(self.shown[-1], ("Au revoir !", "", True))
        self.assertEqual((self.public, self.popups), ([], []), "a delayed translation does not outlive the change")
        self.chatbox.forget_captions.assert_called_once()
        self.xsoverlay.forget_captions.assert_called_once()
        self.assertEqual(self.controller._asked, [])

    def test_another_second_language(self) -> None:
        self.push(1)
        self.translator.answer("Salut !")
        self.change(caption_second_language="de")
        self.assertEqual(self.shown[-1], ("Salut !", "", True))   # not "Korean: not translated"
        self.translator.answer("안녕!")
        self.assertEqual(self.shown[-1], ("Salut !", "", True))
        self.push(2)
        self.translator.answer("Salut !", "Hallo!")
        self.assertEqual(self.shown[-1], ("Salut !", "Hallo!", True))
        self.assertEqual((self.public, self.popups), ([("Salut !", "Hallo!")],) * 2)

    def test_another_first_language(self) -> None:
        self.push(1)
        self.change(caption_language="de")
        self.assertEqual(self.shown[-1], ("Hello!", "…", True))   # Korean is still on its way
        self.translator.answer("Salut !")
        self.assertEqual(self.shown[-1], ("Hello!", "…", True))
        self.translator.answer("안녕!")
        self.assertEqual(self.shown[-1], ("Hello!", "안녕!", True))
        self.assertEqual((self.public, self.popups), ([], []))

    def test_off_and_on_again_before_the_answer(self) -> None:
        self.push(1)
        self.translator.answer("Salut !")
        self.change(caption_second=False)
        self.assertEqual(self.shown[-1], ("Salut !", "", True))
        self.change(caption_second=True)
        self.translator.answer("안녕!")
        self.assertEqual(self.shown[-1], ("Salut !", "안녕!", True))
        self.assertEqual((self.public, self.popups), ([], []))

    def test_sharing_is_turned_off_while_a_line_waits(self) -> None:
        self.wait(vrchat=0.05, xsoverlay=0.05)
        for name in ("vrchat_captions", "xs_captions", "vrchat"):
            with self.subTest(name):
                self.push(1)
                self.translator.answer("Salut !")
                for value in (False, True):   # permission does not come back for old words
                    self.change(**{name: value})
                self.controller._chatbox, self.controller._xsoverlay = self.chatbox, self.xsoverlay
                time.sleep(0.1)
                self.translator.answer("안녕!")
                self.assertEqual((self.public, self.popups), ([], []))
                self.assertEqual(self.shown[-1], ("Salut !", "안녕!", True), "the person can read it")

    def test_only_the_outputs_that_are_on(self) -> None:
        self.change(vrchat_captions=False)
        self.push(1)
        self.translator.answer("Salut !", "안녕!")
        self.change(vrchat_captions=True, xs_captions=False)
        self.push(2)
        self.translator.answer("Salut !", "안녕!")
        self.assertEqual((self.public, self.popups), ([("Salut !", "안녕!")],) * 2)
        self.change(vrchat_captions=False)
        timers = threading.active_count()
        self.push(3)
        self.translator.answer("Salut !")
        self.assertEqual(threading.active_count(), timers, "nobody waits")

    def test_the_program_is_closed_while_a_line_waits(self) -> None:
        self.wait(vrchat=0.3, xsoverlay=0.3)
        self.push(1)
        self.translator.answer("Salut !")
        self.push(2)
        line = self.controller._asked[0]
        count = len(self.shown)
        self.controller.stop()
        for timer in line.timers:
            timer.join(0.05)
            self.assertFalse(timer.is_alive())
        time.sleep(0.35)
        self.assertEqual((self.public, self.popups, len(self.shown)), ([], [], count))
        self.assertEqual(self.translator.asked, [])
        self.push(3)   # the last words of the speech AI come after that
        self.assertFalse(any(self.controller._spoken.values()))


class TimesTest(TwoLanguagesCase):
    """The numbers for a problem report."""

    @property
    def told(self) -> list[str]:
        calls = [call.args for call in self.bridge.status.emit.call_args_list if call.args[0] == "times"]
        self.assertTrue(all(state == "ok" for _, state, _ in calls))
        return [text for *_, text in calls]

    def test_the_text(self) -> None:
        with mock.patch.object(app, "TIMES_EVERY", 0):
            self.controller._took("speech", 0.42)
            self.controller._took("translation", 0.11)
            self.assertEqual(self.told, ["Usual times: speech 0.42 s.",
                                         "Usual times: speech 0.42 s, translation 0.11 s."])
            self.controller._took("speech", 0.424)
            self.assertEqual(len(self.told), 2, "nothing changed")
            for seconds in (9.0,) * 60 + (0.5,) * 26:   # only the last 50 count, and the slowest of them do not
                self.controller._took("speech", seconds)
            self.assertIn("speech 0.50 s", self.told[-1])

    def test_the_lines_without_a_second_language(self) -> None:
        self.change(reply_translate=True)   # the translator stays when the second language is off
        with mock.patch.object(app, "TIMES_EVERY", 0):
            self.push(1)
            self.translator.answer("Salut !", "안녕!")
            self.push(2)
            self.translator.answer("Salut !", None)
            self.push(3)
            self.translator.answer(None, "안녕!")   # the second one is there
            self.assertEqual(self.told[-1], "Second language missing in 1 of 3 lines.")
            self.push(4)
            self.change(caption_second_language="en")
            self.translator.answer("Salut !", "안녕!")   # nobody wanted Korean any more, so this one does not count
            self.assertEqual(self.told[-1], "Second language missing in 1 of 3 lines.")
            self.push(5)
            self.translator.answer("Salut !")
            self.assertEqual(self.told[-1], "Second language missing in 1 of 4 lines.")
            self.change(caption_second=False)
            self.push(6)
            self.translator.answer("Salut !")
            self.assertEqual(self.told[-1], "Second language missing in 1 of 4 lines.")
            self.controller._took("speech", 0.42)
        self.assertEqual(self.told[-1], "Usual times: speech 0.42 s. Second language missing in 1 of 4 lines.")

    def test_not_too_often_and_never_words(self) -> None:
        words = (r"Usual times: speech [0-9.]+ s(, translation [0-9.]+ s)?\."
                 r"( Second language missing in [0-9]+ of [0-9]+ lines\.)?")
        with mock.patch.object(app, "TIMES_EVERY", 0.1):
            begin = time.monotonic()
            for number in range(40):
                self.controller._took("speech", number)
                self.controller._took("translation", number / 7)
                self.push(number, f"Secret {number}")
                self.translator.answer("Geheim", None)
                time.sleep(0.005)
            most = (time.monotonic() - begin) / 0.1 + 2
            self.assertLessEqual(len(self.told), most)
            newest = "Usual times: speech 19.50 s, translation 2.79 s. Second language missing in 40 of 40 lines."
            self.wait_for(lambda: self.told[-1] == newest)   # the last news comes too, a little later
            count = len(self.told)
            time.sleep(0.15)
            self.assertEqual(len(self.told), count, "nothing changed")
        for text in self.told:
            self.assertRegex(text, f"^{words}$")
        self.assertEqual(app.TIMES_EVERY, 10)

    def test_nothing_after_the_end(self) -> None:
        with mock.patch.object(app, "TIMES_EVERY", 0.3):
            self.controller._took("speech", 1)
            self.controller._took("speech", 2)
            self.controller.stop()
            time.sleep(0.35)
            self.controller._took("speech", 3)
        self.assertEqual(len(self.told), 1)

    def test_a_new_ai_has_new_times(self) -> None:
        with mock.patch.multiple(app, TIMES_EVERY=0, SpeechEngine=mock.Mock(), SpeechPipeline=mock.Mock(),
                                 Translator=mock.Mock()):
            self.controller._start_speech()
            self.controller._engine.took(9)
            self.controller._start_translator()
            self.controller._translator.took(8)
            self.controller._second_took.extend([9.0] * 5)
            self.assertEqual(self.told[-1], "Usual times: speech 9.00 s, translation 8.00 s.")
            self.controller._start_speech()
            self.controller._engine.took(0.5)
            self.controller._start_translator()
            self.controller._translator.took(0.1)
            self.assertFalse(self.controller._second_took, "a new translator is not slow yet")
            self.assertEqual(self.told[-1], "Usual times: speech 0.50 s, translation 0.10 s.")

    def test_the_speech_ai_tells_the_time_of_each_answer(self) -> None:
        engine, took = speech.SpeechEngine(ROOT, "best", lambda *_: None), []
        engine.took = took.append
        engine._ready.set()
        with mock.patch.object(engine, "_post", side_effect=lambda *_, **__: time.sleep(0.05) or {"segments": []}):
            self.assertIsNotNone(engine.translate(np.zeros(16000, np.float32)))
        self.assertTrue(0.04 < took[0] < 1, took)
        with self.assertLogs("voicecaptions.speech", "WARNING"):
            for problem in (mock.Mock(return_value={"error": "no"}), mock.Mock(side_effect=OSError)):
                with mock.patch.object(engine, "_post", problem):
                    self.assertIsNone(engine.translate(np.zeros(16000, np.float32)))
        self.assertEqual(len(took), 1, "only answers count")


class RaceTest(TwoLanguagesCase):
    """Many lines, answers from several threads, and changes at any moment."""

    class Busy:
        """Answers from four threads, after a moment, sometimes with nothing."""

        ready = True

        def __init__(self) -> None:
            self.random = random.Random(14)

        def submit(self, text, language, done, kind="caption", extra=False) -> bool:
            if self.random.random() < 0.05:
                return False
            answer = f"{language} {text}" if self.random.random() < 0.85 else None
            timer = threading.Timer(self.random.random() * 0.015, done, (answer,))
            timer.daemon = True
            timer.start()
            return True

        def stop(self) -> None:
            pass

    def setUp(self) -> None:
        super().setUp()
        self.translator = self.controller._translator = self.Busy()
        self.wait(vrchat=0.012, xsoverlay=0.004)

    def lines(self) -> dict[int, Caption]:
        """The last state of each line in the window."""
        return {call.args[0].id: call.args[0] for call in self.bridge.caption.emit.call_args_list}

    def test_everything_stays_in_order(self) -> None:
        count = 200
        for number in range(count):
            self.push(number, f"line {number}")
            time.sleep(0.002)
        self.wait_for(lambda: not self.controller._asked and len(self.popups) == count)
        self.wait_for(lambda: not any(self.controller._spoken.values()))
        self.assertEqual([int(words[0].split()[-1]) for words in self.popups], list(range(count)))
        numbers = [int(words[0].split()[-1]) for words in self.public]
        self.assertEqual(numbers, sorted(set(numbers)))
        for words in self.public:
            for text in words:
                self.assertRegex(text, "^(fr|ko) line", "only the chosen languages are public")
        lines = self.lines()
        self.assertEqual(len(lines), count)
        for line in lines.values():
            self.assertTrue(line.final and (line.second or line.second_note == "Korean: not translated"), line)
        self.assertGreater(sum(len(words) == 2 for words in self.popups), 0)
        self.assertGreater(sum(len(words) == 1 for words in self.popups), 0)
        self.assertIn(f"of {count} lines.", self.controller._times_text())

    def talk(self) -> threading.Event:
        """Somebody talks all the time, until this event is set."""
        end = threading.Event()

        def run() -> None:
            number = 0
            while not end.is_set():
                number += 1
                self.push(number, f"line {number}")
                time.sleep(0.001)

        speaker = threading.Thread(target=run, daemon=True)
        speaker.start()
        self.addCleanup(lambda: end.set() or speaker.join(5))
        return end

    def test_nothing_leaves_after_the_end(self) -> None:
        self.talk()
        self.wait_for(lambda: len(self.public) > 5 and len(self.popups) > 5)
        self.controller.stop()
        count = len(self.public), len(self.popups)
        time.sleep(0.1)
        self.assertEqual((len(self.public), len(self.popups)), count)

    def test_off_means_off_at_any_moment(self) -> None:
        allowed, wrong = True, []
        self.chatbox.caption.side_effect = lambda *words: allowed or wrong.append(words)
        end = self.talk()
        for _ in range(20):
            time.sleep(0.06)
            self.settings.vrchat_captions = False
            self.controller.apply(self.settings)
            allowed = False   # from here on nothing may leave
            time.sleep(0.01)
            self.settings.caption_second = not self.settings.caption_second
            allowed = True
            self.settings.vrchat_captions = True
            self.controller.apply(self.settings)
        end.set()
        self.assertEqual(wrong, [])
        self.assertGreater(len(self.public), 20)
        self.wait_for(lambda: not self.controller._asked and not any(self.controller._spoken.values()))
        self.settle()
        for line in self.lines().values():
            self.assertNotEqual(line.second_note, "…")

    def settle(self) -> None:
        time.sleep(0.05)
        self.controller._jobs.submit(lambda: None).result(5)


class ThreeRepliesTest(test_app.TranslatedCase):
    def setUp(self) -> None:
        super().setUp()
        self.change(reply_second=True, reply_third=True, reply_third_language="ko")

    def test_all_three(self) -> None:
        self.controller.say(1, "Hello my friend")
        self.assertEqual(self.translator.requests(), [
            ("Hello my friend", "ru", "reply"), ("Hello my friend", "en", "reply"), ("Hello my friend", "ko", "reply+")])
        self.translator.answer("Привет, мой друг", "Hello, my friend!")
        self.assertEqual(self.sent, [])
        self.translator.answer("안녕, 친구야")
        self.assertEqual(self.sent, [["Привет, мой друг\n(Hello my friend)\n(안녕, 친구야)"]])
        self.assertEqual(self.news[-1], Reply(1, "Hello my friend", "Привет, мой друг", "Russian",
                                              more=("Hello my friend", "안녕, 친구야")))
        self.assertEqual(self.translator.requests(), [("Привет, мой друг", "en", "check")])

    def test_what_does_not_work(self) -> None:
        for answers, sent, more, extra in (
            (("Привет", "Hello", None), "Привет\n(Hello)", ("Hello",), dict(language="Russian", missing=("Korean",))),
            ((None, "Hello", "안녕"), "Hello\n(안녕)", ("안녕",), dict(failed=True)),
            ((None, None, "안녕"), "Hello\n(안녕)", ("안녕",), dict(failed=True, missing=("English",))),
            ((None, None, None), "Hello", (), dict(failed=True, missing=("English", "Korean"))),
            (("lol", "LOL", "lol"), "lol", (), dict(language="Russian")),
        ):
            with self.subTest(answers):
                self.translator.asked.clear()
                self.controller.say(1, "Hello")
                self.translator.answer(*answers)
                self.assertEqual(self.sent[-1], [sent])
                self.assertEqual(self.news[-1], Reply(1, "Hello", sent.split("\n")[0], more=more, **extra))

    def test_the_time_limit(self) -> None:
        with mock.patch.object(app, "REPLY_SECONDS", 0.2):
            self.controller.say(1, "Hello my friend")
            self.translator.answer("Привет, мой друг")
            self.translator.asked.pop(0)
            self.translator.answer("안녕, 친구야")   # English is slow
            self.wait_for(lambda: self.news[-1].sent)   # the window hears it after VRChat
        self.assertEqual(self.sent, [["Привет, мой друг\n(안녕, 친구야)"]])
        self.assertEqual(self.news[-1].missing, ("English",))

    def test_a_long_one_begins_new_messages(self) -> None:
        self.controller.say(1, "A long story")
        russian, english = "долгая история " * 7, "a very long story " * 4
        self.translator.answer(russian, english, "긴 이야기")
        self.assertEqual(self.sent, [[russian.strip(), f"({english.strip()})\n(긴 이야기)"]])
        self.assertEqual(self.news[-1].parts, 2)

    def test_the_program_is_closed_while_one_is_missing(self) -> None:
        self.controller.say(1, "Hello my friend")
        self.translator.answer("Привет, мой друг")
        self.controller.stop()
        self.assertEqual(self.sent, [["Привет, мой друг"]])


class ProgramTest(test_replies.ProgramCase):
    """The whole program, with a pretend server of the translator and a pretend VRChat."""

    TWO = dict(vrchat_captions=True, caption_language="ru", caption_second=True, caption_second_language="de")

    def setUp(self) -> None:
        super().setUp()
        self.enterContext(mock.patch.multiple(vrchat, CAPTION_GAP=0.05, OWN_WORDS=0.05))

    def translator_ready(self) -> None:
        self.wait_for(lambda: self.window._translation[0] == "ready")

    def push(self, id: int, text: str, final: bool = True) -> None:
        self.controller._on_caption(Caption(id, text, "French", final, 10.0 * id, 1.0, 0.5))

    def notes(self) -> list[tuple[str, list[str]]]:
        """Each line in the window: the first language, and what stands under it."""
        test_replies.application.processEvents()
        return [(line.text, [note for note, _ in line.notes]) for line in self.window.view._lines]

    def test_two_languages_reach_the_window_and_the_chatbox(self) -> None:
        def act() -> None:
            self.translator_ready()
            for number, text in enumerate(("Where are you?", "I am late", "Where are you?"), 1):
                self.push(number, text)
            both = ("Где ты?", ["Wo bist du?"])
            self.wait_for(lambda: self.notes() == [both, ("Я опаздываю", ["German: not translated"]), both])
            self.wait_for(lambda: "\n".join(self.vrchat.texts).count("Где ты?") == 2)
            self.wait_for(lambda: self.window.settings_page.times.endswith("missing in 1 of 3 lines."))

        with mock.patch.object(app, "TIMES_EVERY", 0.05), mock.patch.object(
                test_replies.ui.CaptionWindow, "set_status", autospec=True,
                side_effect=test_replies.ui.CaptionWindow.set_status) as status:
            self.run_program(act, **self.TWO)
        self.assertEqual("\n".join(self.vrchat.texts), "Где ты?\n(Wo bist du?)\nЯ опаздываю\nГде ты?\n(Wo bist du?)")
        times = [call.args[3] for call in status.call_args_list if call.args[1] == "times"]
        self.assertRegex(times[-1], r"^Usual times: translation \d+\.\d\d s\. "
                                    r"Second language missing in \d of \d lines\.$")

    def test_the_server_dies_while_a_line_waits(self) -> None:
        def act() -> None:
            self.translator_ready()
            test_replies.Llama.held = {"Where are you?"}
            self.push(1, "Where are you?")
            self.push(2, "I am", False)
            self.wait_for(lambda: self.notes() == [("Where are you?", ["…"]), ("I am", ["…"])])
            test_replies.Llama.made[0].kill()
            self.wait_for(lambda: self.notes() == [("Where are you?", []), ("I am", [])])
            self.assertEqual(self.vrchat.texts, [])
            test_replies.Llama.held = set()
            self.translator_ready()
            self.wait_for(lambda: self.notes()[1] == ("I am", ["…"]))
            self.push(2, "Where are you?")
            self.wait_for(lambda: self.notes()[1] == ("Где ты?", ["Wo bist du?"]))
            self.wait_for(lambda: self.vrchat.texts)

        with self.assertLogs("voicecaptions.translation", "WARNING") as logs:
            self.run_program(act, **self.TWO)
        self.assertEqual(self.vrchat.texts, ["Где ты?\n(Wo bist du?)"])
        self.assertNotIn("Where", " ".join(logs.output))

    def test_the_program_is_closed_while_a_line_waits(self) -> None:
        def act() -> None:
            self.translator_ready()
            test_replies.Llama.held = {"Where are you?"}
            self.push(1, "Where are you?")
            self.wait_for(lambda: ("Where are you?", "Russian") in test_replies.Llama.made[0].asked)

        begin = time.monotonic()
        self.run_program(act, **self.TWO)
        self.assertLess(time.monotonic() - begin, 7)
        self.assertEqual(self.vrchat.texts, [])

    def test_three_languages_reach_the_chatbox(self) -> None:
        def act() -> None:
            self.translator_ready()
            QTest.keyClicks(self.window.reply.edit, "Where are you?")
            QTest.keyClick(self.window.reply.edit, Qt.Key.Key_Return)
            self.wait_for(lambda: self.vrchat.texts and len(self.lines()[0]) == 5)
            self.assertEqual(self.lines(), [("You", "Где ты?", "Where are you?", "Wo bist du?",
                                             "It means: Where are you now?")])

        self.run_program(act, reply_translate=True, reply_language="ru", reply_second=True, reply_third=True,
                         reply_third_language="de")
        self.assertEqual(self.vrchat.texts, ["Где ты?\n(Where are you?)\n(Wo bist du?)"])


if __name__ == "__main__":
    unittest.main()
