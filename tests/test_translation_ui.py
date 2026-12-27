"""Caption language controls and notices, without a visible window or any downloads."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "libs"), str(ROOT)]

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtGui import QFontDatabase  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from voicecaptions.events import Caption  # noqa: E402
from voicecaptions.languages import CAPTION_LANGUAGES  # noqa: E402
from voicecaptions.settings import Settings  # noqa: E402
from voicecaptions.ui import CaptionWindow  # noqa: E402

app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
# The Windows offscreen plugin can start with no fonts. Use installed fonts in this process only.
if not QFontDatabase.families() and "WINDIR" in os.environ:
    fonts = Path(os.environ["WINDIR"]) / "Fonts"
    for font in ("segoeui.ttf", "seguisb.ttf", "segoeuib.ttf", "malgun.ttf", "segmdl2.ttf"):
        QFontDatabase.addApplicationFont(str(fonts / font))

FILES = (
    "Showing English for now. Two files are missing.\n"
    "Hy-MT3-1.8B-Q4_K_M.gguf\nTencent on Hugging Face, 1.35 GB, Apache-2.0\n"
    "llama-b13368-bin-win-vulkan-x64.zip\nggml-org on GitHub, 30.7 MB, MIT"
)


class CaptionLanguages(unittest.TestCase):
    def make(self, language="en", **more):
        settings = Settings(language="de", caption_language=language, on_top=False, **more)
        window = CaptionWindow(settings, {"de": "German", "fr": "French"}, [], lambda: [])
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        window.resize(400, 440)
        window.show()
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        app.processEvents()
        return window

    def test_separate_searchable_picker_in_the_same_window(self):
        w = self.make()
        settings = w.settings_page
        self.assertEqual(settings.caption_language.note, "English")
        self.assertTrue(w.translation_notice.isHidden())
        w.open_settings()
        self.assertTrue(settings.translation.isHidden())
        self.assertTrue(settings.translator.isHidden())
        self.assertTrue(settings.repair.isHidden())
        changed = []
        w.settings_changed.connect(lambda s: changed.append((s.language, s.caption_language)))
        settings.caption_language.click()
        page = w.caption_language_page
        self.assertIs(w.pages.currentWidget(), page)
        self.assertIs(page.window(), w)
        self.assertTrue(page.rows["en"].isChecked())
        self.assertEqual(set(page.rows), set(CAPTION_LANGUAGES))
        self.assertNotIn("auto", page.rows)
        page.search.setText(" KOr ")
        self.assertEqual([r.title for r in page.rows.values() if r.isVisible()], ["Korean"])
        page.rows["ko"].click()
        self.assertIs(w.pages.currentWidget(), settings)
        self.assertEqual(settings.caption_language.note, "Korean")
        self.assertEqual(settings.language.note, "German")
        self.assertIn("English", settings.switches["live"].note)
        self.assertIn("Korean", settings.switches["vrchat_captions"].note)
        self.assertIn("English", settings.switches["vrchat_captions"].note)
        settings.caption_language.click()
        self.assertTrue(page.rows["ko"].isChecked())
        self.assertEqual(page.search.text(), "")
        page.rows["ko"].click()
        self.assertEqual(changed, [("de", "ko")])
        settings.language.click()
        w.language_page.rows["auto"].click()
        self.assertEqual(changed[-1], ("auto", "ko"))
        settings.caption_language.click()
        page.search.setText("French")
        page.rows["fr"].click()
        self.assertEqual(changed[-1], ("auto", "fr"))
        self.assertFalse(w.settings.vrchat_captions)
        self.assertFalse(w.settings.xs_captions)
        settings.caption_language.click()
        QTest.keyClick(w, Qt.Key.Key_Escape)
        self.assertIs(w.pages.currentWidget(), settings)

    def test_file_details_fit_and_only_a_button_press_requests_download(self):
        w = self.make("ko")
        requested = []
        w.repair_requested.connect(lambda: requested.append(True))
        w.set_status("translation", "missing", FILES)
        self.assertIn("English", w.translation_notice.text())
        self.assertIn("Settings", w.translation_notice.text())
        self.assertNotIn(".zip", w.translation_notice.text())
        w.open_settings()
        p = w.settings_page
        app.processEvents()
        self.assertEqual(p.translation.text(), FILES)
        self.assertEqual(p.translation.textFormat(), Qt.TextFormat.PlainText)
        self.assertTrue(p.translation.wordWrap())
        self.assertGreaterEqual(p.translation.height(), p.translation.heightForWidth(p.translation.width()))
        self.assertLessEqual(p.content.width(), p.area.viewport().width())
        self.assertTrue(p.repair.isVisible())
        self.assertEqual(p.repair.accessibleName(), "Download and repair")
        self.assertGreaterEqual(p.repair.height(), 44)
        self.assertLessEqual(p.repair.mapTo(w, QPoint(p.repair.width(), 0)).x(), w.width())
        self.assertFalse(p.repair.visibleRegion().isEmpty())
        self.assertEqual(requested, [])
        QTest.mouseClick(p.repair, Qt.MouseButton.LeftButton)
        self.assertEqual(requested, [True])
        self.assertTrue(p.repair.isHidden())
        w.set_status("translation", "error", "Please try again.")
        self.assertTrue(p.repair.isVisible())
        self.assertIn("English", p.translation.text())

    def test_search_stays_in_reach_when_the_chosen_language_is_far_down(self):
        w = self.make("ko")
        for width in (400, 900):
            w.resize(width, 500)
            w.open_settings()
            w.settings_page.caption_language.click()
            app.processEvents()
            page = w.caption_language_page
            self.assertFalse(page.rows["ko"].visibleRegion().isEmpty())
            self.assertFalse(page.search.visibleRegion().isEmpty())
            page.area.verticalScrollBar().setValue(page.area.verticalScrollBar().maximum())
            self.assertFalse(page.search.visibleRegion().isEmpty())
            page.back.emit()

    def test_replies_alone_need_the_translator_too(self):
        w = self.make(reply_translate=True, reply_language="ru")
        page = w.settings_page
        w.set_status("translation", "missing", FILES.replace("Showing English for now. ", ""))
        self.assertIn("Your own words are sent for now.", w.translation_notice.text())
        self.assertNotIn("English", w.translation_notice.text())
        self.assertIn("Settings", w.translation_notice.text())
        w._open_over(w.replies_page)
        app.processEvents()
        row = w.replies_page.translator
        self.assertTrue(row.isVisible())
        self.assertIn("needs files", row.note)
        QTest.mouseClick(row, Qt.MouseButton.LeftButton)       # the way to the download
        self.assertIs(w.pages.currentWidget(), page)
        app.processEvents()
        self.assertTrue(page.translator.isVisible())
        self.assertIn("Tencent on Hugging Face, 1.35 GB", page.translation.text())
        self.assertIn("Your own words are sent for now.", page.translation.text())
        words = " ".join(label.text() for label in page.translator.findChildren(QLabel))
        for size in ("1.38 GB", "1.7 GB of graphics memory"):
            self.assertIn(size, words)
        self.assertFalse(page.repair.visibleRegion().isEmpty())
        requested = []
        w.repair_requested.connect(lambda: requested.append(True))
        QTest.mouseClick(page.repair, Qt.MouseButton.LeftButton)
        self.assertEqual(requested, [True])
        w.set_status("translation", "ready", "")
        self.assertTrue(w.translation_notice.isHidden())
        self.assertFalse(row.isVisibleTo(w.replies_page))
        self.assertEqual(page.translation.text(), "The translator is ready.")
        self.assertTrue(page.repair.isHidden())

    def test_both_users_are_named(self):
        w = self.make("ko", reply_translate=True, reply_language="ru")
        for state in ("checking", "downloading", "waiting", "error", "missing"):
            w.set_status("translation", state, "Please wait." if state == "waiting" else "")
            for text in (w.translation_notice.text(), w.settings_page.translation.text()):
                self.assertEqual(text.count("Showing English for now."), 1, state)
                self.assertEqual(text.count("Your own words are sent for now."), 1, state)
            self.assertEqual(w.settings_page.repair.isHidden(), state not in ("error", "missing"))
        w._change("caption_language", "en")        # one of them is left
        self.assertNotIn("English", w.translation_notice.text())
        self.assertIn("Your own words", w.translation_notice.text())
        w._change("caption_language", "ko")
        w._change("vrchat", False)                 # without VRChat nobody types a reply
        self.assertIn("English", w.translation_notice.text())
        self.assertNotIn("Your own words", w.translation_notice.text())
        w._change("caption_language", "en")
        self.assertTrue(w.translation_notice.isHidden())
        self.assertTrue(w.settings_page.translator.isHidden())

    def test_two_caption_languages_say_what_is_missing(self):
        short = {"checking": "Checking files for {}.", "downloading": "Downloading files for {}.",
                 "missing": "{} needs files. Open Settings.", "error": "{} is unavailable. Open Settings."}
        for first, second, name, effect in (
                ("fr", "en", "French", "Showing English for now."), ("fr", "fr", "French", "Showing English for now."),
                ("en", "fr", "French", "Showing only English for now."),
                ("fr", "ko", "the translator", "Showing English for now.")):
            w = self.make(first, caption_second=True, caption_second_language=second)
            page = w.settings_page
            for state, words in short.items():
                w.set_status("translation", state, "")
                words = words.format(name)
                self.assertEqual(w.translation_notice.text(), f"{words[0].upper()}{words[1:]} {effect}")
                self.assertEqual(page.translation.text(), f"{words[0].upper()}{words[1:]}\n{effect}")
            w.set_status("translation", "waiting", "")
            starting = "Starting the translator." if name == "the translator" else "Starting French captions."
            self.assertEqual(w.translation_notice.text(), f"{starting} {effect}")
            w.set_status("translation", "ready", "")
            self.assertTrue(w.translation_notice.isHidden())
            self.assertEqual(page.translation.text(),
                             "The translator is ready." if name == "the translator" else "French captions are ready.")

    def test_the_second_language_can_be_the_only_reason_for_the_translator(self):
        w = self.make("en", caption_second_language="ko")
        w.open_settings()
        page = w.settings_page
        page.switches["caption_second"].click()
        self.assertIs(w.pages.currentWidget(), page)               # English and Korean: nothing to ask
        self.assertIn("Checking files for Korean.", w.translation_notice.text())
        w.set_status("translation", "missing", FILES)
        app.processEvents()
        self.assertTrue(page.repair.isVisible())
        self.assertIn("Hy-MT3", page.translation.text())
        page.switches["caption_second"].click()                    # off: everything about the translator goes away
        self.assertTrue(w.translation_notice.isHidden())
        self.assertTrue(page.translator.isHidden())
        page.switches["caption_second"].click()
        w.set_status("translation", "ready", "")
        page.second.click()
        w.caption_language_pages["caption_second_language"].rows["en"].click()     # English twice needs no files
        self.assertTrue(page.translator.isHidden())
        self.assertEqual(w.settings.needs_translator(), False)
        page.caption_language.click()
        w.caption_language_page.rows["fr"].click()
        self.assertEqual(w.settings.caption_languages(), ["fr", "en"])
        self.assertIn("Checking files for French.", w.translation_notice.text())

    def test_a_new_language_keeps_the_state_of_the_running_translator(self):
        w = self.make("ko")
        w.set_status("translation", "ready", "")
        w._change("caption_language", "fr")        # the same translator does this one: no news will come
        self.assertTrue(w.translation_notice.isHidden())
        self.assertIn("French", w.settings_page.translation.text())
        w._change("caption_second_language", "ko")
        w._change("caption_second", True)          # this one too
        self.assertTrue(w.translation_notice.isHidden())
        self.assertEqual(w.settings_page.translation.text(), "The translator is ready.")
        w._change("caption_second", False)
        w._change("caption_language", "en")
        w._change("caption_language", "fr")        # it starts anew
        self.assertIn("Checking", w.translation_notice.text())

    def test_the_translator_card_moves_nothing_under_the_pointer(self):
        w = self.make(reply_translate=True, reply_language="ru")
        w.set_status("translation", "missing", FILES)
        for size in ((400, 440), (900, 600)):
            w.resize(*size)
            w.open_settings()
            QTest.qWait(20)
            page = w.settings_page
            row = page.switches["vrchat"]
            page.area.verticalScrollBar().setValue(row.mapTo(page.content, QPoint()).y() - 60)
            app.processEvents()
            place = row.mapTo(w, QPoint()).y()
            for on in (False, True):
                QTest.mouseClick(row, Qt.MouseButton.LeftButton)
                QTest.qWait(20)
                self.assertEqual(w.settings.vrchat, on)
                self.assertEqual(page.translator.isHidden(), not on)
                self.assertAlmostEqual(row.mapTo(w, QPoint()).y(), place, delta=2)
                w.set_status("translation", "waiting", "")
            sounds = page.switches["sounds"]       # any other switch leaves the page where it is
            w.set_status("translation", "missing", FILES)
            QTest.qWait(20)
            page.area.ensureWidgetVisible(sounds)
            value = page.area.verticalScrollBar().value()
            sounds.click()
            QTest.qWait(20)
            self.assertEqual(page.area.verticalScrollBar().value(), value)
            w.settings_page.back.emit()

    def test_news_of_the_translator_does_not_move_the_settings(self):
        w = self.make("fr", reply_translate=True, reply_language="ru")
        w.set_status("translation", "missing", FILES)
        for size in ((400, 440), (900, 600)):
            w.resize(*size)
            w.open_settings()
            QTest.qWait(20)
            page = w.settings_page
            row = page.switches["vrchat"]
            page.area.verticalScrollBar().setValue(row.mapTo(page.content, QPoint()).y() - 60)
            app.processEvents()
            place = row.mapTo(w, QPoint()).y()
            for state, message in (("missing", FILES), ("missing", FILES), ("checking", ""), ("error", FILES), ("missing", "")):
                w.set_status("translation", state, message)       # also the same again, as after each change of a language
                QTest.qWait(20)
                self.assertAlmostEqual(row.mapTo(w, QPoint()).y(), place, delta=2, msg=(size, state))
            # A person who pressed the button there sees the answer.
            page.area.ensureWidgetVisible(page.repair, 0, 20)
            app.processEvents()
            QTest.mouseClick(page.repair, Qt.MouseButton.LeftButton)
            w.set_status("translation", "error", FILES * 2)
            QTest.qWait(20)
            self.assertEqual(page.repair.visibleRegion().boundingRect().height(), page.repair.height())
            w.set_status("translation", "missing", FILES)
            w.settings_page.back.emit()

    def test_captions_keep_room_in_the_lowest_window(self):
        w = self.make("fr", reply_translate=True, reply_language="ru")
        w.set_status("translation", "missing", FILES)
        self.assertTrue(w.translation_notice.isVisible())
        w.set_status("notice", "error", "VRChat did not get your message. Open VRChat, then turn on OSC there: "
                                        "Action Menu, Options, OSC, Enabled.")
        app.processEvents()
        self.assertFalse(w.translation_notice.isVisible())
        self.assertGreaterEqual(w.view.height(), 60)
        w.open_settings()
        QTest.qWait(20)
        self.assertFalse(w.settings_page.repair.visibleRegion().isEmpty())     # Settings still shows the way
        w.settings_page.back.emit()
        w.set_status("notice", "ok", "")
        app.processEvents()
        self.assertTrue(w.translation_notice.isVisible())

    def test_progress_and_errors_do_not_replace_speech_status(self):
        w = self.make("fr")
        w.set_status("audio", "error", "Audio device missing.")
        for state in ("checking", "downloading", "waiting", "error", "missing"):
            w.set_status("translation", state, "Please wait." if state == "waiting" else "")
            app.processEvents()
            self.assertEqual(w.banner.text(), "Audio device missing.")
            self.assertTrue(w.translation_notice.isVisible())
            self.assertIn("French", w.translation_notice.text())
            self.assertIn("English", w.translation_notice.text())
            self.assertGreater(w.view.height(), 0)
            self.assertEqual(w.settings_page.repair.isHidden(), state not in ("error", "missing"))
        w.set_status("translation", "ready", "")
        self.assertTrue(w.translation_notice.isHidden())
        self.assertIn("French", w.settings_page.translation.text())
        self.assertTrue(w.settings_page.repair.isHidden())
        self.assertEqual(w.banner.text(), "Audio device missing.")

    def test_switching_to_english_clears_all_download_prompts(self):
        w = self.make("ko")
        w.set_status("translation", "missing", FILES)
        w.open_settings()
        w.settings_page.caption_language.click()
        w.caption_language_page.rows["en"].click()
        for state in ("off", "error", "missing"):
            w.set_status("translation", state, FILES)
            self.assertEqual(w.settings_page.caption_language.note, "English")
            self.assertTrue(w.settings_page.translation.isHidden())
            self.assertTrue(w.settings_page.repair.isHidden())
            self.assertTrue(w.translation_notice.isHidden())

    def test_translated_finals_update_the_original_line_and_keep_spoken_tags(self):
        w = self.make("ko")
        w.set_status("translation", "ready", "")
        w.show_caption(Caption(1, "Where are you?", "German", False, 10, 1, 0.1))
        w.show_caption(Caption(2, "By the door.", "French", False, 12, 1, 0.1))
        w.show_caption(Caption(1, "어디에 있어요?", "German", True, 10, 1, 0.4))
        w.show_caption(Caption(1, "Where", "German", False, 10, 1, 0.1))
        w.show_caption(Caption(2, "문 옆에 있어요.", "French", True, 12, 1, 0.5))
        self.assertEqual(w.view.lines(), ["어디에 있어요?", "문 옆에 있어요."])
        self.assertEqual([line.tag for line in w.view._lines], ["German", "French"])
        self.assertEqual(list(w.settings_page.delays), [0.4, 0.5])
        w.show_caption(Caption(3, "Hello!", "German", True, 14, 1, 0.5, second="안녕!"))
        for layout in (w.view._lines[0].layout, w.view._lines[1].layout, w.view._lines[2].small[0][0]):
            glyphs = [glyph for run in layout.glyphRuns() for glyph in run.glyphIndexes()]
            self.assertTrue(glyphs)
            self.assertNotIn(0, glyphs, "Missing Korean letters")


if __name__ == "__main__":
    unittest.main()
