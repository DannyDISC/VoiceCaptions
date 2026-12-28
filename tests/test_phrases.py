"""Ready sentences, and "Reply in Korean" for one reply. No window appears, no sound plays, nothing is downloaded."""

from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "libs"), str(ROOT), str(ROOT / "tests")]

import test_app  # noqa: E402
import test_replies  # noqa: E402
import test_ui  # noqa: E402
from test_ui import caption, pump, sound  # noqa: E402
from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from voicecaptions import languages, speech, ui  # noqa: E402
from voicecaptions.events import Reply  # noqa: E402
from voicecaptions.languages import CAPTION_LANGUAGES, code_of  # noqa: E402
from voicecaptions.settings import MAX_PHRASES, PHRASE_LETTERS, PHRASES, Settings, tidy_phrases  # noqa: E402


ui.DOUBLE_PRESS = 0  # the tests are faster than a person


class SavedTest(unittest.TestCase):
    def load(self, text: str) -> list[str]:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "settings.json")
            path.write_text(text, encoding="utf-8")
            return Settings.load(path).phrases

    def test_the_file(self) -> None:
        self.assertEqual(self.load("{}"), list(PHRASES))
        self.assertEqual(self.load('{"phrases": []}'), [])            # the person deleted all of them
        self.assertEqual(self.load('{"phrases": ["Hi", 5]}'), list(PHRASES))
        self.assertEqual(self.load('{"phrases": [" a\\n b ", "", "a b", "c"]}'), ["a b", "c"])
        self.assertEqual(len(self.load(str({"phrases": [f"n{i}" for i in range(50)]}).replace("'", '"'))), MAX_PHRASES)

    def test_the_first_ones_are_good_and_not_shared(self) -> None:
        self.assertEqual(tidy_phrases(list(PHRASES)), list(PHRASES))
        one, two = Settings(), Settings()
        one.phrases.append("x")
        self.assertEqual(two.phrases, list(PHRASES))
        self.assertEqual(tidy_phrases(["x" * 500]), ["x" * PHRASE_LETTERS])

    def test_every_language_that_is_heard(self) -> None:
        unknown = {name for name in speech.LANGUAGES.values() if not code_of(name)}
        self.assertEqual(unknown, {"Bosnian", "Breton", "Faroese", "Hausa", "Hawaiian", "Latin", "Lingala", "Maori",
                                   "Occitan", "Shona", "Yoruba"})
        self.assertLessEqual({code_of(name) for name in speech.LANGUAGES.values()} - {""}, set(CAPTION_LANGUAGES))
        self.assertEqual([code_of(name) for name in ("Korean", "Kazakh", "Norwegian", "Tagalog", "")],
                         ["ko", "kk-Cyrl", "nb", "tl", ""])


class PageTest(test_ui.WindowCase):
    def make(self, *args, **settings):
        w = super().make(*args, **settings)
        w.said_in, w.asked = [], []
        w.say_in.connect(lambda *news: w.said_in.append(news))
        w.reply_in.connect(w.asked.append)
        return w

    def open(self, w):
        self.click(w.reply.phrases)
        self.assertIs(w.pages.currentWidget(), w.phrases_page)
        return w.phrases_page

    def test_one_press_sends_and_shows_the_captions_again(self) -> None:
        w = self.make()
        w.reply.edit.setPlainText("half a sen")
        page = self.open(w)
        self.assertEqual([row.title for row in page.rows], list(PHRASES))
        self.assertIn("as they stand here", page.where.text())
        self.click(page.rows[1])
        self.assertIs(w.pages.currentWidget(), w._main)
        self.assertEqual(w.said, [PHRASES[1]])
        self.assertEqual(w.view.lines(), [PHRASES[1]])
        self.assertEqual(w.reply.edit.toPlainText(), "half a sen")   # what was typed stays
        self.assertEqual(w.changes, [])

    def test_it_says_where_the_words_go(self) -> None:
        w = self.make(reply_translate=True, reply_language="ru", reply_second=True, reply_second_language="en")
        w.set_status("translation", "ready", "")
        self.assertIn("in Russian + English", self.open(w).where.text())

    def test_change_add_and_delete(self) -> None:
        w = self.make()
        page = self.open(w)
        self.click(page.change)
        self.assertEqual([box.text() for box in page.boxes], list(PHRASES))
        page.boxes[0].setText("  Hello   you ")
        self.click(page.deletes[1])
        self.assertEqual([box.text() for box in page.boxes], ["  Hello   you ", *PHRASES[2:]])
        self.click(page.add)
        pump()
        QTest.keyClicks(page.boxes[-1], "New one")
        self.assertEqual(w.changes, [])                               # nothing is kept before the end
        QTest.keyClick(page.boxes[-1], Qt.Key.Key_Return)
        wanted = ["Hello you", *PHRASES[2:], "New one"]
        self.assertEqual([row.title for row in page.rows], wanted)
        self.assertEqual((w.settings.phrases, len(w.changes)), (wanted, 1))
        self.click(page.change)
        self.click(page.change)
        self.assertEqual(len(w.changes), 1)                           # nothing was changed this time

    def test_leaving_or_closing_keeps_the_changes(self) -> None:
        for leave in ("back", "escape", "close"):
            with self.subTest(leave):
                w = self.make()
                page = self.open(w)
                self.click(page.change)
                page.boxes[0].setText(leave)
                if leave == "back":
                    page.back.emit()
                elif leave == "escape":
                    QApplication.sendEvent(page.boxes[0], QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape,
                                                                    Qt.KeyboardModifier.NoModifier))
                else:
                    w.close()
                self.assertEqual(w.settings.phrases[0], leave)
                self.assertFalse(page.editing)
                if leave != "close":
                    self.assertIs(w.pages.currentWidget(), w._main)

    def test_none_and_too_many(self) -> None:
        w = self.make(phrases=[])
        page = self.open(w)
        self.assertIn("No phrases", page.where.text())
        self.assertFalse(page.change.isVisible())
        self.click(page.add)
        self.assertEqual(len(page.boxes), 1)
        self.click(page.deletes[0])
        self.assertEqual(page.boxes, [])
        self.click(page.change)
        self.assertEqual(w.changes, [])
        for number in range(MAX_PHRASES):
            self.assertTrue(page.add.isVisible())
            self.click(page.add)
            page.boxes[-1].setText(f"Number {number}")
        self.assertFalse(page.add.isVisible())
        self.click(page.change)
        self.assertEqual(len(w.settings.phrases), MAX_PHRASES)

    def test_the_page_fits_a_small_window(self) -> None:
        w = self.make(400, 440, phrases=["A long sentence that needs more than one row in here. " * 2, "Short"])
        page = self.open(w)
        for _ in range(2):
            for part in page.content.findChildren(QWidget):
                if part.isVisible():
                    right = part.mapTo(page.content, part.rect().topRight()).x()
                    self.assertLessEqual(right, page.area.viewport().width())
            self.click(page.change)

    # ---- Reply in Korean

    def answers(self, w, language: str) -> str:
        """The words on the button for a line in this language, "" without the button."""
        w.show_caption(caption(len(w.view._lines) + 1, "Hello", language=language, started=float(len(w.view._lines)) * 10))
        w.view._select(w.view._lines[-1])
        pump()
        return w.view.answer.text() if w.view.answer.isVisible() else ""

    def test_which_lines_have_the_button(self) -> None:
        w = self.make()
        self.assertEqual(self.answers(w, "Korean"), "Reply in Korean")
        self.assertEqual(self.answers(w, "English"), "")              # the person types it already
        self.assertEqual(self.answers(w, ""), "")
        self.assertEqual(self.answers(w, "Hawaiian"), "")             # the translator does not know it
        w.show_sound(sound())
        w.view._select(w.view._lines[-1])
        self.assertFalse(w.view.answer.isVisible())
        w.view.add_reply(Reply(1, "Hi", "Hi"))
        w.view._select(w.view._lines[-1])
        self.assertFalse(w.view.answer.isVisible())
        w = self.make(reply_translate=True, reply_language="ko")
        self.assertEqual(self.answers(w, "Korean"), "")               # all replies go there
        self.assertEqual(self.answers(w, "English"), "Reply in English")
        w = self.make(vrchat=False)
        self.assertEqual(self.answers(w, "Korean"), "")
        w = self.make(caption_language="de")                          # probably types German
        self.assertEqual([self.answers(w, name) for name in ("English", "German")], ["Reply in English", ""])
        w = self.make(voice=True, voice_language="ko")
        self.assertEqual([self.answers(w, name) for name in ("English", "Korean")], ["Reply in English", ""])

    def test_a_word_that_is_still_put_together_is_not_lost(self) -> None:
        w = self.make()
        page = self.open(w)
        self.click(page.change)
        for button in (lambda: page.add, lambda: page.deletes[-1], lambda: page.change):
            box = page.boxes[0]
            commit = mock.Mock(side_effect=lambda: box.setText(box.text() + "한"))
            with mock.patch.object(ui.QGuiApplication, "inputMethod", lambda: mock.Mock(commit=commit)):
                self.click(button())
        self.assertEqual(w.settings.phrases, [PHRASES[0] + "한한한", *PHRASES[1:]])

    def test_only_the_next_reply(self) -> None:
        w = self.make(reply_translate=True, reply_language="ru")
        w.set_status("translation", "ready", "")
        self.answers(w, "Korean")
        self.click(w.view.answer)
        self.assertIsNone(w.view._selected)
        self.assertEqual(w.asked, ["ko"])
        self.assertTrue(w.reply.language.text().startswith("To Korean\nOnce"))
        self.assertEqual(w.reply.edit.placeholderText(), "Reply in Korean")
        page = self.open(w)                                           # a ready sentence is a reply too
        self.assertIn("in Korean", page.where.text())
        self.click(page.rows[0])
        self.assertEqual(w.said_in, [(1, PHRASES[0], "ko")])
        self.assertEqual((w.said, w.asked), ([], ["ko", ""]))
        self.assertEqual(w.view._lines[-1].tag, "Translating")
        self.assertEqual((w.reply.language.text(), w.reply.edit.placeholderText()), ("To Russian", "Type a reply"))
        w._send_reply("two")
        self.assertEqual((w.said, len(w.said_in)), (["two"], 1))
        self.assertEqual(w.changes, [])                               # the choice in Settings is the same

    def test_taking_it_back(self) -> None:
        w = self.make()
        self.answers(w, "Arabic")
        self.click(w.view.answer)
        self.assertIn("May break", w.reply.edit.placeholderText())
        self.click(w.reply.language)
        self.assertIs(w.pages.currentWidget(), w._main)
        self.assertEqual((w.asked, w.reply.language.text()), (["ar", ""], "Translate: off"))
        self.click(w.reply.language)                                  # now it opens the page again
        self.assertIs(w.pages.currentWidget(), w.replies_page)
        w.pages.setCurrentWidget(w._main)
        self.answers(w, "Korean")
        self.click(w.view.answer)
        w._change("vrchat", False)
        self.assertEqual((w._reply_in, w.asked[-1]), ("", ""))

    def test_it_says_when_the_translator_needs_files(self) -> None:
        w = self.make()
        w.set_status("translation", "off", "")
        self.assertTrue(w.translation_notice.isHidden())
        self.answers(w, "Korean")
        self.click(w.view.answer)
        self.assertIn("Your reply waits for it.", w.translation_notice.text())
        page = self.open(w)
        self.assertIn("Your reply waits for it.", page.where.text())
        w.set_status("translation", "missing", "Two files are missing.")
        self.assertIn("needs files", w.translation_notice.text())
        self.assertIn("Your own words are sent for now.", page.where.text())
        w.set_status("translation", "ready", "")
        self.assertIn("in Korean", page.where.text())
        w._send_reply("said with the microphone")                     # it uses the one reply, while the page is open
        self.assertIn("as they stand here", page.where.text())
        w._answer_in("ko")
        w.set_status("translation", "missing", "Two files are missing.")
        w.open_settings()
        pump()
        self.assertTrue(w.settings_page.repair.isVisible())

    def test_a_download_for_one_reply_stays_visible(self) -> None:
        w = self.make()
        w.set_status("translation", "off", "")
        w._answer_in("ko")
        w.set_status("translation", "missing", "Two files are missing.")
        w._send_reply("Hello")                                        # the one reply is used up
        w.open_settings()
        pump()
        self.assertEqual(w.translation_notice.text(), "The translator needs files. Open Settings.")
        self.assertTrue(w.settings_page.repair.isVisible())
        self.click(w.settings_page.repair)
        for state, message in (("checking", ""), ("downloading", "5 MB"), ("error", "Download interrupted.")):
            w.set_status("translation", state, message)
            self.assertTrue(w.settings_page.translation.isVisible())
            self.assertNotIn("Your", w.translation_notice.text() + w.settings_page.translation.text())
        self.assertIn("Download interrupted.", w.settings_page.translation.text())
        w.set_status("translation", "off", "")
        self.assertTrue(w.translation_notice.isHidden())
        self.assertFalse(w.settings_page.translator.isVisible())

    def test_a_double_press_sends_only_what_was_chosen(self) -> None:
        with mock.patch.object(ui, "DOUBLE_PRESS", 0.3):
            w = self.make()
            w.reply.edit.setPlainText("half a sen")
            page = self.open(w)
            self.click(page.rows[2])                                  # the second press of a double click
            self.assertEqual(w.said, [])
            self.assertIs(w.pages.currentWidget(), page)
            time.sleep(0.35)
            self.click(page.rows[2])
            self.click(w.reply.button)                                # again a second press, at another place
            self.assertEqual(w.said, [PHRASES[2]])
            time.sleep(0.35)
            self.click(w.reply.button)
            self.assertEqual(w.said, [PHRASES[2], "half a sen"])
            page = self.open(w)
            self.click(page.change)
            time.sleep(0.35)
            self.click(page.deletes[0])
            self.click(page.deletes[0])
            self.assertEqual(len(page.boxes), len(PHRASES) - 1)

    def test_the_notice_on_the_page_is_about_replies(self) -> None:
        w = self.make(caption_language="de", live_translate=True, reply_translate=True, reply_language="ko")
        w.set_status("translation", "ready", "")
        w.set_status("live", "waiting", "")
        self.assertIn("graphics card is busy", w.translation_notice.text())
        page = self.open(w)
        w._change("phrases", [PHRASES[0], "Mine"])
        self.assertIn("in Korean", page.where.text())
        w.set_status("translation", "missing", "")
        w._open_phrases()
        self.assertIn("have a ready translation", page.where.text())
        w._change("reply_language", "hu")
        self.assertNotIn("have a ready translation", page.where.text())

    def test_a_reply_behind_one_that_waits(self) -> None:
        w = self.make()
        w._send_reply("Hello")
        w.show_reply_news(Reply(1, "Hello", waits=True))
        self.assertEqual(w.view._lines[-1].tag, "Waiting")
        w.show_reply_news(Reply(1, "Hello", "Hello"))
        self.assertEqual(w.view._lines[-1].tag, "You")

    def test_the_buttons_over_the_captions_always_fit(self) -> None:
        names = ("Korean", "Haitian Creole", "Luxembourgish")
        for width in range(400, 1000, 50):
            for name in names:
                w = self.make(width, 440)
                self.fill(w, 20)
                view = w.view
                view.verticalScrollBar().setValue(0)                  # so "Newest" is there too
                w.show_caption(caption(90, "Hello", language=name, started=900.0))
                view._select(view._lines[-1])
                pump()
                shown = [button for button in (view.newest, view.copy, view.answer) if button.isVisible()]
                self.assertEqual(len(shown), 3)
                for one, two in zip(shown, shown[1:]):
                    self.assertLess(one.geometry().right(), two.geometry().left())
                for button in shown:
                    self.assertTrue(view.rect().contains(button.geometry()), (width, button.text()))
                    self.assertGreaterEqual(button.width(), button.sizeHint().width())
                    self.assertGreaterEqual(button.height(), ui.TARGET)
                self.assertEqual(view.answer.accessibleName(), f"Reply in {name}")
                self.copied(view.copy)
                self.assertGreaterEqual(view.newest.geometry().left(), 0)
                self.assertLessEqual(view.answer.geometry().right(), view.width())
                w.close()


class ControllerTest(test_app.TranslatedCase):
    def test_one_reply_in_another_language(self) -> None:
        self.controller.say(1, "How are you?", "ko")
        self.controller.say(2, "How are you?")
        self.assertEqual([asked[1] for asked in self.translator.asked], ["ko", "ru"])

    def test_the_first_sentences_have_fixed_translations(self) -> None:
        self.controller._translator = None                            # it is still starting
        self.controller.say(1, PHRASES[0], "ko")
        self.assertEqual(self.sent, [["저는 청각장애인이에요. 자막을 읽고 있어요."]])
        self.assertEqual((self.news[-1].language, self.news[-1].failed), ("Korean", False))
        self.controller._translator = self.translator
        self.change(reply_language="de", reply_second=True, reply_second_language="hu")
        self.controller.say(2, PHRASES[4])                            # one fixed, the other from the translator
        self.assertEqual([asked[1] for asked in self.translator.asked], ["hu"])
        self.controller.say(3, PHRASES[4] + "!", "ko")                # the person changed it
        self.assertEqual([asked[1] for asked in self.translator.asked][1:], ["ko"])

    def test_the_fixed_translations_are_complete(self) -> None:
        self.assertLessEqual(set(languages._PHRASES_IN), set(CAPTION_LANGUAGES))
        for code, texts in languages._PHRASES_IN.items():
            self.assertEqual((len(texts), len(set(texts))), (len(PHRASES), len(PHRASES)), code)
            for text, own in zip(texts, PHRASES):
                self.assertEqual(text, " ".join(text.split()))
                self.assertLessEqual(len(text), PHRASE_LETTERS // 2)
                self.assertEqual(languages.ready_phrase(own, code), text)
        self.assertEqual(languages.ready_phrase(PHRASES[0], "hu") + languages.ready_phrase("Hi", "ko"), "")

    def test_the_translator_runs_for_it_and_goes_again(self) -> None:
        self.change(reply_translate=False)
        self.assertFalse(self.controller._needs().translator)
        with mock.patch.object(self.controller, "_restart_translator") as restart:
            self.controller.reply_in("ko")
            self.assertTrue(self.controller._needs().translator)
            self.controller.rest()                                    # the person still writes
            self.assertEqual(restart.call_count, 1)
            self.controller.reply_in("")                              # sent: "It means" still needs it
            self.assertTrue(self.controller._needs().translator)
            self.controller._translation_status = ("downloading", "")
            self.controller.rest()
            self.assertEqual(restart.call_count, 1)
            self.controller._translation_status = ("ready", "")
            self.controller.rest()
            self.assertFalse(self.controller._needs().translator)
            self.assertEqual(restart.call_count, 2)

    def test_a_reply_waits_for_the_start_of_the_translator(self) -> None:
        self.change(reply_translate=False)
        for state, news in (("ready", 1), ("error", 0)):
            with self.subTest(state), mock.patch.object(self.controller, "_restart_translator"):
                before, asked = len(self.sent), len(self.translator.asked)
                self.controller._translation_status = ("checking", "")
                self.controller.say(1, "Hello", "ko")
                self.controller._translation_status = ("waiting", "")
                self.controller._ask_later()
                self.assertEqual((len(self.sent), len(self.translator.asked)), (before, asked))
                self.controller._translation_status = (state, "")
                self.controller._ask_later()
                self.assertEqual(len(self.translator.asked) - asked, news)
                self.assertEqual(self.sent[before:], [] if news else [["Hello"]])   # without it: the own words
                if news:
                    self.controller._time_is_over(self.controller._replies[0])

    def test_what_waits_behind_it_and_what_needs_no_translator(self) -> None:
        self.change(reply_translate=False)
        self.controller._translation_status = ("checking", "")
        self.controller.say(1, "123 :D", "ko")                        # no words: at once
        self.assertEqual(self.sent, [["123 :D"]])
        self.assertFalse(self.news[-1].failed)
        self.controller.say(2, "Hello", "ko")
        self.controller.say(3, "Mine")
        self.assertEqual((self.news[-1].id, self.news[-1].waits, self.news[-1].sent), (3, True, ""))
        self.assertEqual(len(self.sent), 1)
        self.controller._time_is_over(self.controller._replies[0])
        self.assertEqual(self.sent[1:], [["Hello"], ["Mine"]])
        self.assertEqual((self.news[-1].id, self.news[-1].waits, self.news[-1].sent), (3, False, "Mine"))

    def test_the_window_hears_the_state_again(self) -> None:
        self.change(reply_translate=False, caption_language="de", captions=False)
        with mock.patch.object(self.controller, "_restart_translator") as restart:
            self.controller.reply_in("ko")
            self.controller._translation_status = ("ready", "")
            self.bridge.status.emit.reset_mock()
            self.change(captions=True)
            self.assertIn(mock.call("translation", "ready", ""), self.bridge.status.emit.call_args_list)
            self.assertEqual(restart.call_count, 1)
            self.assertFalse(self.controller.lends())                 # the captions need it now

    def test_it_changes_nothing_when_the_translator_runs_anyway(self) -> None:
        with mock.patch.object(self.controller, "_restart_translator") as restart:
            self.controller.reply_in("ko")
            self.controller.reply_in("")
            self.controller.rest()
        restart.assert_not_called()

    def test_off_when_vrchat_is_off(self) -> None:
        self.change(reply_translate=False)
        with mock.patch.object(self.controller, "_restart_translator"):
            self.controller.reply_in("ko")
        self.change(vrchat=False)
        self.assertFalse(self.controller._needs().translator)


class WholeProgramTest(test_replies.ProgramCase):
    """From the press on the button to the message that VRChat gets."""

    def test_a_phrase_and_then_one_reply_in_russian(self) -> None:
        def act() -> None:
            w = self.window
            self.click(w.reply.phrases)
            self.click(w.phrases_page.rows[0])
            self.arrived(1)
            self.assertEqual(test_replies.Llama.made, [])             # no translator for own words
            w.show_caption(caption(1, "Hello", language="Russian"))
            w.view._select(w.view._lines[-1])
            self.click(w.view.answer)
            self.click(w.reply.phrases)                               # at once: the reply waits for the translator
            self.click(w.phrases_page.rows[1])
            self.arrived(2)
            self.wait_for(lambda: self.lines()[-1][-1] == "It means: I'm running late")
            self.type("I am late")                                    # the usual choice is back
            self.arrived(3)
            self.wait_for(lambda: self.controller._translation_status[0] == "off")   # it gave the memory back
            self.assertTrue(w.translation_notice.isHidden())
            Llama = test_replies.Llama
            self.assertEqual(len(Llama.made), 1)

        rest = mock.patch.object(test_replies.app, "REST_AFTER", 1500)
        rest.start()
        self.addCleanup(rest.stop)
        saved = self.run_program(act, phrases=["Where are you?", "I am late"])
        self.assertEqual([got[1] for got in self.vrchat.got], ["Where are you?", "Я опаздываю", "I am late"])
        self.assertEqual((saved.reply_translate, saved.reply_language), (False, ""))


if __name__ == "__main__":
    unittest.main()
