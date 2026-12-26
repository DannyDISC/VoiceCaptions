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
from PySide6.QtWidgets import QApplication  # noqa: E402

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
    def make(self, language="en"):
        settings = Settings(language="de", caption_language=language, on_top=False)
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
        for line in w.view._lines:
            glyphs = [glyph for run in line.layout.glyphRuns() for glyph in run.glyphIndexes()]
            self.assertTrue(glyphs)
            self.assertNotIn(0, glyphs, "Missing Korean letters")


if __name__ == "__main__":
    unittest.main()
