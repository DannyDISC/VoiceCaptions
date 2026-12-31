"""Private word lists, translation, caption marks and the editor. No hardware or network needed."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "libs"), str(ROOT)]

import test_app
import test_ui
from voicecaptions import app, translation, vr, words
from voicecaptions.my_words import MAX_LETTERS, MAX_WORDS, MyWords
from voicecaptions.settings import Settings


class WordTests(unittest.TestCase):
    def test_literal_longest_whole_words_no_chaining(self):
        rules = MyWords({"star": "Starr", "star light": "Star", "r.d": "R&D", "a+b": "C++"}, ["Star", "R&D"])
        self.assertEqual(rules.correct("STAR light! STAR, Stardust, R.D, Rad, a+b."),
                         "Star! Starr, Stardust, R&D, Rad, C++.")
        self.assertTrue(rules.called("Hi, STAR!"))
        self.assertFalse(rules.called("Starfish, NorthStar, my_star and Star2"))
        self.assertFalse(rules.called("stars"))

    def test_unicode_and_combining_letters(self):
        rules = MyWords({"Renée": "Ren", "ミヤ": "ミア"}, ["REN", "Анна", "미아", "नम"])
        self.assertEqual(rules.correct("Rene\u0301e, ミヤ!"), "Ren, ミア!")
        for line in ("АННА.", "미아!", "Ren's here"):
            self.assertTrue(rules.called(line), line)
        for line in ("Аннабель", "미아님", "नमी", "Ren\u0301"):
            self.assertFalse(rules.called(line), line)

    def test_private_settings_round_trip_and_old_or_broken_files(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            path.write_text('{"live": false}')
            old = Settings.load(path)
            self.assertEqual((old.live, old.retry_unclear, old.corrections, old.call_names), (False, True, {}, []))
            s = Settings(corrections={"  May  Lin  ": " Mei  Lin ", "": "Bad", "Bad": " ", "why": 4},
                         call_names=["Mina", "MINA", " ", "\u202ewrong", "x" * (MAX_LETTERS + 1)], retry_unclear=False)
            s.save(path)
            restored = Settings.load(path)
            self.assertEqual(restored.corrections, {"May Lin": "Mei Lin"})
            self.assertEqual(restored.call_names, ["Mina"])
            self.assertFalse(restored.retry_unclear)
            for key in ("Mei", "May", "Mina"):
                self.assertNotIn(key, app.choices(restored))
            path.write_text(json.dumps({"corrections": [1, 2], "call_names": ["a", {}]}))
            self.assertEqual(Settings.load(path), Settings())
            Settings(call_names=[f"user{n}" for n in range(MAX_WORDS + 1)]).save(path)
            self.assertEqual(len(Settings.load(path).call_names), MAX_WORDS)

    def test_translation_protects_spelling_in_both_directions(self):
        t = translation.Translator(ROOT, mock.Mock())
        t.my_words = MyWords({"rows": "Rose", "blue": "Blue Sky"}, ["B4"])
        source = "Rose and Blue Sky meet K55 and B4."
        for kind in ("caption", "live", "reply", "check"):
            prepared, names = translation._protect(source, kind, t.my_words)
            self.assertEqual(prepared, "[X1] and [X2] meet [X3] and [X4].")
            self.assertEqual(names, ["Rose", "Blue Sky", "K55", "B4"])
            for response, expected in (("[X2] et [X1] voient [X3] et [X4].", "Blue Sky et Rose voient K55 et B4."),
                                       ("[X2] et [X1] voient [X3].", None)):
                result = {"choices": [{"finish_reason": "stop", "message": {"content": response}}]}
                with mock.patch.object(t, "_request", return_value=result) as ask:
                    self.assertEqual(t._translate(source, "fr", kind), expected)
                    self.assertNotIn("Rose", str(ask.call_args))
        with mock.patch.object(t, "_request") as ask:
            self.assertEqual(t._translate("Rose!", "ko"), "Rose!")
            ask.assert_not_called()


class ControllerTests(test_app.TranslatedCase):
    def test_live_final_translated_and_shared(self):
        self.change(corrections={"rows": "Rose"}, call_names=["Rose"], vrchat_captions=True,
                    caption_language="fr", caption_second=True, caption_second_language="en")
        for final in (False, True):
            self.controller._on_caption(test_ui.caption(7, "Hi, rows!", final))
            shown = self.bridge.caption.emit.call_args.args[0]
            self.assertTrue(shown.called)
            self.assertEqual((shown.text, shown.original), ("Hi, Rose!", "Hi, rows!"))
        self.assertEqual(self.translator.requests(), [("Hi, Rose!", "fr", "caption")])
        self.translator.answer("Salut, Rose !")
        shown = self.bridge.caption.emit.call_args.args[0]
        self.assertEqual((shown.text, shown.second, shown.called), ("Salut, Rose !", "Hi, Rose!", True))
        self.chatbox.caption.assert_called_once_with("Salut, Rose !", "Hi, Rose!")
        self.change(corrections={}, call_names=[])
        self.controller._on_caption(test_ui.caption(8, "Hi, rows!"))
        self.assertFalse(self.bridge.caption.emit.call_args.args[0].called)
        self.assertEqual(self.translator.requests()[0][0], "Hi, rows!")

    def test_mark_before_correction_no_notes_and_no_change_to_typed_words(self):
        self.change(corrections={"Mey": "Mei"}, call_names=["Mey", "speech"])
        self.controller._on_caption(test_ui.caption(9, "Mey?" + app.UNSURE))
        shown = self.bridge.caption.emit.call_args.args[0]
        self.assertEqual((shown.text, shown.called), ("Mei?" + app.UNSURE, True))
        self.controller._on_caption(test_ui.caption(10, app.UNCLEAR))
        self.assertFalse(self.bridge.caption.emit.call_args.args[0].called)
        self.controller.say(1, "Mey asked for Mei")
        self.assertEqual(self.translator.requests()[0][0], "Mey asked for Mei")

    def test_recovered_words_never_reach_chatbox_even_after_translation(self):
        self.change(vrchat_captions=True, vrchat_live=True, caption_second=True, caption_second_language="fr")
        self.controller._on_caption(test_ui.caption(1, "Come here." + app.UNSURE, recovered=True))
        self.translator.answer("Viens ici.")
        shown = self.bridge.caption.emit.call_args.args[0]
        self.assertEqual((shown.text, shown.second), ("Come here. (?)", "Viens ici. (?)"))
        self.chatbox.caption.assert_not_called()
        self.chatbox.live.assert_not_called()

    def test_the_panel_updates_one_mark_per_sentence(self):
        with mock.patch.object(vr.VrPanel, "_run"):
            panel = vr.VrPanel(ROOT, self.settings, mock.Mock())
        self.addCleanup(panel.stop)
        for final, line in ((False, "Rose"), (True, "Rose, Rose!")):
            panel.caption(test_ui.caption(8, line, final, called=True, second="Rose !"))
        self.assertEqual(panel._wanted(0)["lines"], [["★  Rose, Rose!", "called"], ["Rose !", "called second"]])
        panel.caption(test_ui.caption(8, "Rows"))
        self.assertEqual(panel._wanted(0)["lines"], [["Rows", "done"]])


class PageTests(test_ui.WindowCase):
    def test_selected_original_preview_save_edit_delete_and_back(self):
        w = self.make(400, 560)
        w.show_caption(test_ui.caption(1, "Bonjour, Rose !", original="Hello, rows!", called=True))
        line = w.view._lines[0]
        self.assertIn("★", line.layout.text())
        self.assertEqual(line.copied(), "Bonjour, Rose !")
        w.view._select(line)
        self.click(w.view.fix)
        p = w.my_words_page
        self.assertIs(w.pages.currentWidget(), p)
        self.assertEqual(p.sample.toPlainText(), "Hello, rows!")
        cursor = p.sample.textCursor()
        cursor.setPosition(7)
        cursor.setPosition(11, cursor.MoveMode.KeepAnchor)
        p.sample.setTextCursor(cursor)
        self.assertEqual(p.wrong.text(), "rows")
        p.right.setText("Rose")
        self.assertIn("Hello, Rose!", p.preview.text())
        self.assertFalse(w.changes)
        self.click(p.save)
        self.assertEqual(w.settings.corrections, {"rows": "Rose"})
        edit, delete = p.fixes.itemAt(0).widget().findChildren(test_ui.ui.QPushButton)
        self.click(edit)
        p.right.setText("Rosie")
        self.click(p.save)
        self.assertEqual(w.settings.corrections, {"rows": "Rosie"})
        self.click(p.fixes.itemAt(0).widget().findChildren(test_ui.ui.QPushButton)[1])
        self.assertEqual(w.settings.corrections, {})
        p.back.emit()
        self.assertIs(w.pages.currentWidget(), w._main)
        self.assertEqual(p.sample.toPlainText(), "")

    def test_add_name_from_settings_and_unclear_shortcut(self):
        w = self.make()
        w.show_caption(test_ui.caption(1, app.UNCLEAR))
        w.view._select(w.view._lines[0])
        self.click(w.view.fix)
        self.assertIs(w.pages.currentWidget(), w.settings_page)
        self.click(w.settings_page.my_words)
        p = w.my_words_page
        p.name.setText(" Sky ")
        self.click(p.add)
        self.assertEqual(w.settings.call_names, ["Sky"])
        p.name.setText("SKY")
        self.assertFalse(p.add.isEnabled())
        self.click(p.names.itemAt(0).widget().findChild(test_ui.ui.QPushButton))
        self.assertEqual(w.settings.call_names, [])
        p.back.emit()
        self.assertIs(w.pages.currentWidget(), w.settings_page)

    def test_narrow_layout_in_every_language(self):
        self.addCleanup(words.choose, "en")
        for language in words.PROGRAM_LANGUAGES:
            words.choose(language)
            w = self.make(400, 540, corrections={"Sky": "Skye"}, call_names=["Skye"])
            self.fill(w, 15)
            w.view.verticalScrollBar().setValue(0)
            w.view._select(w.view._lines[0])
            test_ui.pump()
            for button in (w.view.copy, w.view.answer, w.view.newest, w.view.fix):
                self.assertTrue(button.isVisible(), language)
                self.assertTrue(w.view.rect().contains(button.geometry()), (language, button.text()))
            self.click(w.view.fix)
            p = w.my_words_page
            self.assertLessEqual(p.content.minimumSizeHint().width(), p.area.viewport().width(), language)
            self.assertGreaterEqual(p.save.width(), p.save.sizeHint().width(), language)
            w.close()


if __name__ == "__main__":
    unittest.main()
