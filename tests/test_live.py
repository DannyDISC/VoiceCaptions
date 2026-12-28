"""Live translation: which words are shown, when it rests, and the warning in VR when captions stop."""

from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "libs"), str(ROOT), str(ROOT / "tests")]

import test_app  # noqa: E402
import test_more_languages  # noqa: E402
from voicecaptions import app, live, speech  # noqa: E402
from voicecaptions.events import Caption  # noqa: E402


def words(id: int, text: str, final: bool = False, delay: float = 0.5) -> Caption:
    return Caption(id, text, "German", final, 100.0 + id, 1.0, delay)


class SteadyTest(unittest.TestCase):
    def show(self, steady: live.Steady, *texts: str, step: float = 1.0) -> list[tuple[str, str]]:
        """What is shown after each answer: the sure words and the newest ones."""
        shown = []
        for number, text in enumerate(texts):
            steady.offer(text, number * step)
            place = len(steady.text) - steady.tail
            shown.append((steady.text[:place], steady.text[place:]))
        return shown

    def test_words_that_came_twice_are_sure(self) -> None:
        self.assertEqual(self.show(live.Steady(), "Je suis", "Je suis ici.", "Je suis ici avec toi"),
                         [("", "Je suis"), ("Je suis", " ici"), ("Je suis ici", " avec toi")])

    def test_one_strange_answer_is_ignored_but_not_two(self) -> None:
        steady = live.Steady()
        shown = self.show(steady, "Je suis ici", "Je suis ici", "Vous", "Je suis ici avec", "Tu es", "Tu es là")
        self.assertEqual([a + b for a, b in shown], ["Je suis ici", "Je suis ici", "Je suis ici", "Je suis ici avec",
                                                     "Je suis ici avec", "Tu es là"])
        self.assertEqual(shown[-1], ("Tu es", " là"))

    def test_languages_with_the_verb_at_the_end_change_less_often(self) -> None:
        texts = "나는 간다", "나는 집에 간다", "나는 큰 집에 간다", "나는 큰 집에 간다 지금"
        self.assertEqual([a + b for a, b in self.show(live.Steady(1.8), *texts)],
                         ["나는 간다", "나는 간다", texts[2], texts[3]])   # new words at the end come at once

    def test_units(self) -> None:
        self.assertEqual(live.units(" I am  here. "), ["I ", "am  ", "here."])
        self.assertEqual(live.units("私は 犬です"), ["私", "は ", "犬", "で", "す"])
        self.assertEqual("".join(live.units("ฉันอยู่ที่นี่")), "ฉันอยู่ที่นี่")
        self.assertFalse(any(live._is_accent(unit[0]) for unit in live.units("ฉันอยู่ที่นี่")))
        self.assertEqual(live.common(live.units("Hello, you"), live.units("hello you there")), 2)
        self.assertEqual(live.units("   "), [])

    def test_nothing_new(self) -> None:
        steady = live.Steady()
        self.assertFalse(steady.offer("  ", 0))
        self.assertTrue(steady.offer("Bonjour", 0))
        self.assertTrue(steady.offer("Bonjour", 1))    # now it is sure
        self.assertFalse(steady.offer("Bonjour", 2))


class LoadTest(unittest.TestCase):
    def test_pauses_get_longer_and_end(self) -> None:
        load, now = live.Load(), 0.0
        for pause in (20, 40, 80, 120, 120):
            self.assertTrue(load.answered(1.0, now))
            self.assertFalse(load.allows(now + pause - 1))
            now += pause
            self.assertTrue(load.allows(now) and load.paused)
        for _ in range(3):
            self.assertTrue(load.paused)
            self.assertFalse(load.answered(0.2, now))
        self.assertFalse(load.paused)
        for _ in range(60):
            load.answered(0.2, now)
        load.answered(1.0, now)
        self.assertTrue(load.allows(now + 20))


class LiveTranslationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.now = 0.0
        self.shown: list[Caption] = []
        self.told: list[bool] = []
        self.live = live.LiveTranslation(self.shown.append, self.told.append, clock=lambda: self.now)
        self.translator = test_app.FakeTranslator()
        self.translator.live_seconds = 0.2

    def hear(self, text: str, id: int = 1, after: float = 1.0, language: str = "fr", **more) -> None:
        self.now += after
        self.live.heard(words(id, text, **more), text, language, self.translator)

    @property
    def texts(self) -> list[str]:
        return [caption.text for caption in self.shown]

    def test_a_sentence(self) -> None:
        self.hear("I am")
        self.assertEqual((self.texts, self.translator.requests()), ([], [("I am", "fr", "live")]))
        self.translator.answer("Je suis")
        self.hear("I am here")
        self.translator.answer("Je suis ici")
        self.assertEqual(self.texts, ["Je suis", "Je suis ici"])
        self.assertEqual(self.shown[-1].tail, len(" ici"))
        self.assertEqual(self.live.end(words(1, ""), "I am here", "fr"), ("Je suis ici", True))
        self.assertEqual(self.live.end(words(1, ""), "I am here", "fr"), (None, False))

    def test_english_when_the_answer_does_not_come(self) -> None:
        self.hear("I am")
        self.hear("I am here")            # the first answer is still missing
        self.assertEqual(self.texts, ["I am here"])
        self.translator.answer(None)
        self.assertEqual(self.texts[-1], "I am here")
        self.translator.answer("Je suis ici")
        self.assertEqual(self.texts[-1], "Je suis ici")

    def test_the_line_never_stands_still(self) -> None:
        self.hear("I am")
        self.translator.answer("Je suis")
        self.translator.ready = False
        self.hear("I am here", after=1.0)
        self.assertEqual(self.texts, ["Je suis"])
        self.hear("I am here with", after=1.1)
        self.assertEqual(self.texts, ["Je suis", "I am here with"])
        self.hear("I am here with you", after=0.9)
        self.assertEqual(self.texts[-1], "I am here with you")
        self.translator.ready = True
        self.hear("I am here with you now")
        self.translator.answer("Je suis")  # the same words as before must come back too
        self.assertEqual(self.texts[-1], "Je suis")

    def test_words_that_are_held_back_bring_no_english(self) -> None:
        for text, answer in (("I am", "Je suis"), ("I am here", "Je suis ici"), ("I am here with", "Vous"),
                             ("I am here with you", "Je suis ici avec toi")):
            self.hear(text, after=1.5)
            self.translator.answer(answer)
        self.assertEqual(self.texts, ["Je suis", "Je suis ici", "Je suis ici avec toi"])

    def test_answers_of_an_older_sentence_are_ignored(self) -> None:
        self.hear("I am")
        self.hear("You are", id=2)
        shown = len(self.shown)
        self.translator.answer("Je suis")
        self.assertEqual(len(self.shown), shown)
        self.translator.answer("Tu es")
        self.assertEqual(self.texts[-1], "Tu es")
        self.live.forget()
        self.hear("You are here", id=2)
        self.live.end(words(2, ""), "x", "fr")
        self.translator.answer("Tu es ici")
        self.assertEqual(self.texts[-1], "Tu es")

    def test_when_nobody_is_asked(self) -> None:
        for reason in ({"language": "km"}, {"delay": 2.0}):
            self.hear("Hello", **reason)
        self.translator.ready = False
        self.hear("Hello")
        self.live.heard(words(3, "Hello"), "Hello", "fr", None)
        self.assertEqual((self.translator.requests(), self.texts), ([], ["Hello"] * 4))

    def test_the_translator_rests_between_two_requests(self) -> None:
        self.hear("I")
        self.translator.answer("Je")
        self.hear("I am", after=0.5)       # 4 times 0.2 s
        self.assertEqual(self.translator.requests(), [])
        self.hear("I am here", after=0.4)
        self.assertEqual(len(self.translator.requests()), 1)

    def test_a_busy_graphics_card(self) -> None:
        self.hear("I am")
        self.translator.live_seconds = 1.2
        self.translator.answer("Je suis")
        self.assertEqual(self.told, [True])
        for number in range(19):
            self.hear("I am here", after=1.0)
        self.assertEqual(self.translator.requests(), [])
        self.assertEqual(self.texts[-1], "I am here")
        for number in range(3):
            self.hear("I am here", after=2.0)
            self.translator.answer("Je suis ici")
        self.assertEqual(self.told, [True, False])

    def test_english_under_it_is_the_source_of_these_words(self) -> None:
        self.live.heard(words(1, "I am"), "I am", "fr", self.translator, True)
        self.now = 1
        self.live.heard(words(1, "I am here"), "I am here", "fr", self.translator, True)
        self.assertEqual(self.shown[-1].second, "")   # English is already the main text
        self.translator.answer("Je suis")
        self.assertEqual((self.shown[-1].text, self.shown[-1].second), ("Je suis", "I am"))

    def test_words_never_reach_the_log(self) -> None:
        self.hear("secret")
        self.assertNotIn("secret", repr(self.live) + repr(self.live._sentence))


class InTheProgramTest(test_more_languages.TwoLanguagesCase):
    def setUp(self) -> None:
        super().setUp()
        self.translator.live_seconds = 0.0
        self.change(live_translate=True, caption_second=False)

    def test_no_english_in_between_and_no_second_request(self) -> None:
        self.push(text="Hello", final=False)
        self.translator.answer("Salut")
        self.push(text="Hello you", final=False)
        self.translator.answer("Salut toi")
        self.push(text="Hello you")
        self.assertEqual(self.shown, [("Salut", "", False), ("Salut toi", "", False), ("Salut toi", "", True)])
        self.assertEqual(self.translator.requests(), [])        # the finished line needed none
        self.assertEqual((self.public, self.popups), ([("Salut toi",)],) * 2)

    def test_another_end_is_translated_as_always(self) -> None:
        self.push(text="Hello", final=False)
        self.translator.answer("Salut")
        self.push(text="Hello you" + speech.UNSURE)
        self.assertEqual(self.shown, [("Salut", "", False)])
        self.translator.answer(None)
        self.assertEqual(self.shown[-1], ("Hello you" + speech.UNSURE, "", True))
        self.assertEqual(self.public, [])                       # never English because of an error

    def test_strong_words(self) -> None:
        self.push(text="Oh fuck", final=False)
        self.translator.answer("Oh mince  [Oh fuck]")
        self.push(text="Oh fuck")
        self.assertEqual([text for text, *_ in self.shown], ["Oh mince", "Oh mince  [Oh fuck]"])
        self.assertEqual(self.public, [("Oh mince [fuck]",)])

    def test_english_as_second_is_live_too(self) -> None:
        self.change(caption_second=True, caption_second_language="en")
        self.push(text="Hello", final=False)
        self.translator.answer("Salut")
        self.push(text="Hello")
        self.assertEqual(self.shown, [("Salut", "Hello", False), ("Salut", "Hello", True)])

    def test_another_second_language_comes_at_the_end(self) -> None:
        self.change(caption_second=True, caption_second_language="ko")
        self.push(text="Hello", final=False)
        self.translator.answer("Salut")
        self.push(text="Hello")
        self.translator.answer("안녕")
        self.assertEqual(self.shown, [("Salut", "…", False), ("Salut", "…", True), ("Salut", "안녕", True)])

    def test_off_and_english_are_as_before(self) -> None:
        for change in ({"live_translate": False}, {"live_translate": True, "caption_language": "en"}):
            self.change(**change)
            self.push(text="Hello", final=False)
            self.assertEqual((self.shown[-1], self.translator.requests()), (("Hello", "", False), []))

    def test_another_language_in_the_middle(self) -> None:
        self.push(text="Hello", final=False)
        self.change(caption_language="ru")
        self.translator.answer("Salut")
        self.push(text="Hello")
        self.assertNotIn("Salut", [text for text, *_ in self.shown])
        self.assertEqual(self.translator.requests()[-1], ("Hello", "ru", "caption"))

    def test_busy_and_its_end_reach_the_window(self) -> None:
        self.controller._on_busy(True)
        self.bridge.status.emit.assert_called_with("live", "waiting", "")
        self.controller._live_words._load.paused = True
        self.change(live_translate=False)
        self.bridge.status.emit.assert_called_with("live", "ok", "")

    def test_the_translator_becomes_safe_with_the_speech_ai(self) -> None:
        self.controller._engine = mock.Mock(safe=True, summary="")
        self.jobs.clear()
        self.controller._on_speech_status("waiting", "")
        self.controller._on_speech_status("ok", "")
        self.assertEqual(len(self.jobs), 1)                     # once
        with mock.patch.object(app, "Translator") as translator:
            self.jobs[0]()
        self.assertIs(translator.call_args.args[2], True)


class ChatboxTest(test_more_languages.TwoLanguagesCase):
    """Words of someone who still talks, in the VRChat chatbox."""

    def setUp(self) -> None:
        super().setUp()
        self.translator.live_seconds = 0.0
        self.change(live_translate=True, caption_second=False, vrchat_live=True, vrchat_second=True)

    @property
    def chatted(self) -> list[tuple[int, str]]:
        return [call.args for call in self.chatbox.live.call_args_list]

    def hear(self, english: str, french: str, id: int = 1) -> None:
        self.push(id, english, final=False)
        self.translator.answer(french)

    def test_only_words_that_came_twice_and_at_least_three(self) -> None:
        self.hear("I am", "Je suis")
        self.hear("I am here", "Je suis ici")
        self.assertEqual(self.chatted, [])                      # only two are sure
        self.hear("I am here with", "Je suis ici avec")
        self.hear("I am here with you", "Je suis ici avec toi")
        self.push(text="I am here with you")
        self.assertEqual(self.chatted, [(1, "Je suis ici"), (1, "Je suis ici avec")])
        self.chatbox.end_live.assert_called_with(1)
        self.assertEqual(self.public, [("Je suis ici avec toi",)])

    def test_english_captions(self) -> None:
        self.change(caption_language="en")
        for text in ("I am", "I am here now", "I am here now with", "I am here now with you" + speech.UNSURE):
            self.push(text=text, final=False)
        self.assertEqual(self.chatted, [(1, "I am here now")])
        self.push(2, "One two three four", final=False)         # another sentence begins again
        self.assertEqual(len(self.chatted), 1)

    def test_english_words_never_leave_in_place_of_french(self) -> None:
        self.translator.ready = False
        for text in ("I am here now", "I am here now with", "I am here now with you"):
            self.push(text=text, final=False)
        self.assertEqual(self.chatted, [])

    def test_only_when_it_is_allowed(self) -> None:
        self.chatbox.close.return_value = []
        for off in ({"vrchat_live": False}, {"vrchat_captions": False}, {"live_translate": False}, {"live": False},
                    {"captions": False}, {"caption_language": "ko"}, {"caption_language": "de"}, {"vrchat": False}):
            on = {name: getattr(self.settings, name) for name in off}
            self.change(**off)
            chatbox = self.controller._chatbox = mock.Mock()
            language = self.settings.caption_language
            caption = words(5, "I am here now")
            self.controller._chat_translated(caption, "Je suis ici", language)
            chatbox.live.assert_not_called()
            chatbox.close.return_value = []
            self.change(**on)
            chatbox = self.controller._chatbox = mock.Mock(**{"close.return_value": []})
            self.controller._chat_translated(caption, "Je suis ici", "fr")
            chatbox.live.assert_called_once()
            self.controller._chat_translated(caption, "Ich bin hier", "de")   # a late answer in an older language
            chatbox.live.assert_called_once()

    def test_turning_it_off_forgets_the_words_that_wait(self) -> None:
        for off in ("vrchat_live", "live_translate", "live"):
            self.chatbox.forget_live.reset_mock()
            self.change(**{off: False})
            self.chatbox.forget_live.assert_called_once()
            self.change(**{off: True})
            self.chatbox.forget_live.assert_called_once()

    def test_no_word_can_leave_after_the_new_choice_counts(self) -> None:
        """The chatbox forgets its words at the same moment as the settings change, with the same lock."""
        held = []
        self.chatbox.forget_live.side_effect = lambda: held.append(
            (self.controller._spoken_lock.locked(), self.controller.settings.vrchat_live))
        self.change(vrchat_live=False)
        self.assertEqual(held, [(True, False)])
        self.change(vrchat_live=True)
        self.change(caption_language="es")
        self.assertEqual(held[1:], [(True, True)])              # words in the older language neither

    def test_finished_lines_in_both_languages(self) -> None:
        self.change(caption_second=True, caption_second_language="ko")
        self.push(text="Hello")
        self.translator.answer("Salut")
        self.assertEqual(self.public, [])
        self.translator.answer("안녕")
        self.assertEqual(self.public, [("Salut", "안녕")])

    def both(self, first: str, second: str) -> None:
        self.change(caption_language=first, caption_second=True, caption_second_language=second)

    def test_english_and_french_while_people_talk(self) -> None:
        self.both("en", "fr")
        self.hear("I am here", "Je suis ici")
        self.hear("I am here with you", "Je suis ici avec toi")
        self.hear("I am here with you now", "Je suis ici avec toi maintenant")
        self.assertEqual(self.shown, [
            ("I am here", "…", False), ("I am here", "Je suis ici", False),
            ("I am here with you", "Je suis ici", False), ("I am here with you", "Je suis ici avec toi", False),
            ("I am here with you now", "Je suis ici avec toi", False),
            ("I am here with you now", "Je suis ici avec toi maintenant", False)])
        self.assertEqual(self.chatted, [(1, "I am here", "Je suis ici"), (1, "I am here with you", "Je suis ici avec toi")])
        self.push(text="I am here with you now")                # the last live words were the whole sentence
        self.assertEqual(self.shown[-1], ("I am here with you now", "Je suis ici avec toi maintenant", True))
        self.assertEqual(self.public, [("I am here with you now", "Je suis ici avec toi maintenant")])
        self.assertEqual(self.translator.requests(), [])

    def test_without_live_words_the_finished_lines_have_both_languages(self) -> None:
        self.both("en", "fr")
        self.change(vrchat_live=False, vrchat_second=False)
        self.hear("I am here", "Je suis ici")
        self.push(text="I am here with you")
        self.assertEqual((self.chatted, self.public), ([], []))
        self.translator.answer("Je suis ici avec toi")
        self.assertEqual(self.public, [("I am here with you", "Je suis ici avec toi")])

    def test_only_english_when_the_person_did_not_choose_both(self) -> None:
        self.both("en", "fr")
        self.change(vrchat_second=False)
        self.hear("I am here", "Je suis ici")
        self.push(text="I am here with you", final=False)
        self.assertEqual(self.chatted, [(1, "I am here")])      # it does not wait for the French words
        self.translator.answer("Je suis ici avec toi")
        self.assertEqual(self.chatted, [(1, "I am here")])
        self.assertEqual(self.shown[-1], ("I am here with you", "Je suis ici avec toi", False))   # the window has both
        self.push(text="I am here with you")
        self.assertEqual(self.public, [("I am here with you",)])
        self.both("fr", "en")
        self.hear("I am here", "Je suis ici", 2)
        self.hear("I am here with", "Je suis ici avec", 2)
        self.assertEqual(self.chatted[1:], [(2, "Je suis ici")])

    def test_the_second_line_does_not_go_away_when_the_sentence_ends(self) -> None:
        self.both("en", "fr")
        self.hear("I am here", "Je suis ici")
        self.push(text="I am here now")
        self.assertEqual(self.shown[-1], ("I am here now", "Je suis ici", True))
        self.assertEqual(self.public, [])                       # VRChat waits for the finished French
        self.translator.answer("Je suis ici maintenant")
        self.assertEqual(self.shown[-1], ("I am here now", "Je suis ici maintenant", True))
        self.assertEqual(self.public, [("I am here now", "Je suis ici maintenant")])

    def test_english_does_not_wait_for_a_translator_that_does_not_work(self) -> None:
        self.both("en", "fr")
        self.hear("I am here now", None)
        self.hear("I am here now with", None)
        self.assertEqual(self.chatted, [(1, "I am here now")])
        self.translator.ready = False
        self.push(text="I am here now with you", final=False)
        self.assertEqual(self.chatted[1:], [(1, "I am here now with")])
        self.assertEqual(self.shown[-1][0], "I am here now with you")

    def test_another_second_language_in_the_middle_of_a_sentence(self) -> None:
        self.both("en", "fr")
        self.hear("I am here", "Je suis ici")
        self.both("en", "es")
        self.push(text="I am here now")
        self.assertEqual([(second, final) for _, second, final in self.shown[-2:]], [("…", False), ("…", True)])

    def test_french_above_english(self) -> None:
        self.both("fr", "en")
        self.hear("I am here now", "Je suis ici maintenant")
        self.hear("I am here now with", "Je suis ici maintenant avec")
        self.assertEqual(self.chatted, [(1, "Je suis ici maintenant", "I am here now")])

    def test_a_second_language_only_in_the_window(self) -> None:
        self.both("en", "ko")                                   # its first words are not good enough for VRChat
        self.hear("I am here now", "나는 지금 여기 있어")
        self.hear("I am here now with", "나는 지금 여기 함께 있어")
        self.assertEqual(self.chatted, [(1, "I am here now")])
        self.assertTrue(self.shown[-1][1].startswith("나는 지금 여기"))
        self.both("fr", "es")                                   # one translation at a time
        self.hear("I am here now", "Je suis ici maintenant", 2)
        self.assertEqual((self.shown[-1], self.translator.requests()), (("Je suis ici maintenant", "…", False), []))

    def test_without_live_translation_everything_is_as_before(self) -> None:
        self.both("en", "fr")
        self.change(live_translate=False)
        self.push(text="I am here now", final=False)
        self.push(text="I am here now with", final=False)
        self.assertEqual((self.translator.requests(), self.chatted), ([], [(1, "I am here now")]))
        self.assertEqual(self.shown[-1], ("I am here now with", "…", False))

    def test_live_words_never_pass_an_older_line(self) -> None:
        self.push(1, "Hello")                                   # its translation is not there yet
        self.controller._chat_translated(words(2, "I am here now"), "Je suis ici", "fr")
        self.assertEqual(self.chatted, [])
        self.translator.answer("Salut")
        self.controller._chat_translated(words(2, "I am here now"), "Je suis ici", "fr")
        self.assertEqual(self.chatted, [(2, "Je suis ici")])


class TroubleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.told: list[bool] = []
        self.trouble = app._Trouble(self.told.append)
        self.addCleanup(self.trouble.stop)
        for name, value in (("TROUBLE_AFTER", 0.05), ("TROUBLE_AGAIN", 0.4)):
            patch = mock.patch.object(app, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_start_is_no_trouble(self) -> None:
        self.trouble.news("speech", False)
        time.sleep(0.1)
        self.trouble.news("speech", True)
        self.trouble.forget("speech")
        self.trouble.news("speech", False)     # another AI size
        time.sleep(0.1)
        self.assertEqual(self.told, [])

    def test_stopped_and_back(self) -> None:
        self.trouble.news("speech", True)
        self.trouble.news("speech", False)
        self.trouble.news("speech", True)      # short: nobody needs to know
        time.sleep(0.1)
        self.assertEqual(self.told, [])
        self.trouble.news("audio", True)
        self.trouble.news("speech", False)
        self.trouble.news("audio", False)
        time.sleep(0.1)
        self.trouble.news("speech", True)
        self.assertEqual(self.told, [True])    # the other part is still missing
        self.trouble.news("audio", True)
        self.trouble.news("audio", True)
        self.assertEqual(self.told, [True, False])

    def test_not_again_and_again(self) -> None:
        self.trouble.news("speech", True)
        for _ in range(3):
            self.trouble.news("speech", False)
            time.sleep(0.08)
            self.trouble.news("speech", True)
        self.assertEqual(self.told, [True, False])
        self.trouble.news("speech", False)     # but trouble that stays is told in the end
        time.sleep(0.5)
        self.assertEqual(self.told, [True, False, True])


class TroubleInTheProgramTest(test_app.TranslatedCase):
    def test_a_pop_up_only_when_wanted(self) -> None:
        self.controller._xsoverlay = xsoverlay = mock.Mock()
        self.controller._tell_trouble(True)
        self.controller._tell_trouble(False)
        self.assertEqual([call.args[1] for call in xsoverlay.notify.call_args_list],
                         ["Captions stopped. Trying again.", "Captions work again."])
        self.change(xs_trouble=False)
        self.controller._tell_trouble(True)
        self.assertEqual(xsoverlay.notify.call_count, 2)

    def test_a_program_that_is_not_open_is_no_trouble(self) -> None:
        with mock.patch.object(self.controller._trouble, "news") as news:
            for state in ("ok", "waiting", "error"):
                self.controller._on_audio_status(state, "")
        self.assertEqual([call.args for call in news.call_args_list],
                         [("audio", True), ("audio", True), ("audio", False)])


if __name__ == "__main__":
    unittest.main()
