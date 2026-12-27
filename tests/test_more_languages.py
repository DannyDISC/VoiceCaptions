"""Two caption languages and three reply languages. New tests of the design; nothing appears on the screen."""
from __future__ import annotations
import json, sys, tempfile, threading, time, unittest
from pathlib import Path
from unittest import mock
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "libs"), str(ROOT), str(ROOT / "tests")]
import test_app, test_ui, test_replies
from test_ui import caption, pump, ui, QTest, Qt
from voicecaptions import app, translation, vrchat, xsoverlay
from voicecaptions.events import Caption, Reply
from voicecaptions.languages import CAPTION_LANGUAGES
from voicecaptions.settings import Settings


class SettingsTest(unittest.TestCase):
    def load(self, **data) -> Settings:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            return Settings.load(path)

    def test_the_file_of_1_3_0_means_the_same(self):
        s = self.load(caption_language="fr", reply_translate=True, reply_language="ru", reply_second=True, reply_second_language="en")
        self.assertEqual((s.caption_languages(), s.reply_languages()), (["fr"], ["ru", "en"]))
        self.assertEqual((Settings().caption_languages(), Settings().reply_languages(), Settings().needs_translator()), (["en"], [], False))

    def test_what_counts(self):
        s = self.load(caption_language="fr", caption_second=True, caption_second_language="xx", reply_translate=True,
                      reply_language="ru", reply_second=False, reply_third=True, reply_third_language="ko")
        self.assertEqual(s.caption_languages(), ["fr", "en"])       # a wrong code becomes the default
        self.assertEqual(s.reply_languages(), ["ru"])               # the third one only counts together with the second
        s.reply_second = True
        self.assertEqual(s.reply_languages(), ["ru", "en", "ko"])
        s.reply_third_language = "ru"
        self.assertEqual(s.reply_languages(), ["ru", "en"])         # never the same twice
        s.reply_third_language = ""
        self.assertEqual(s.reply_languages(), ["ru", "en"])
        s.vrchat = False
        self.assertEqual(s.reply_languages(), [])
        s = Settings(caption_second=True, caption_second_language="ko")
        self.assertEqual((s.caption_languages(), s.needs_translator()), (["en", "ko"], True))
        s.caption_second_language = "en"
        self.assertEqual((s.caption_languages(), s.needs_translator()), (["en"], False))


class CaptionsTest(test_app.RepliesTest):
    """The controller with a translator that answers when the test says so."""
    # only the helpers of RepliesTest, not its tests
    def setUp(self):
        super().setUp()
        self.change(reply_translate=False, vrchat_captions=True, xs_captions=True, caption_language="fr", caption_second=True, caption_second_language="ko")
        self.xs = self.controller._xsoverlay = mock.Mock()
        self.controller._check_vrchat = mock.Mock()
        self.translator.ready = True

    def push(self, id: int = 1, text: str = "Hello!") -> None:
        self.controller._on_caption(Caption(id, text, "German", True, time.time(), 1.0, 0.5))

    @property
    def shown(self) -> list[tuple]:
        return [(c.text, c.second or c.second_note, c.final) for c in (call.args[0] for call in self.bridge.caption.emit.call_args_list)]

    @property
    def public(self) -> list[tuple]:
        return [call.args for call in self.chatbox.caption.call_args_list]

    def test_one_line_from_start_to_end(self):
        self.push()
        self.assertEqual(self.translator.requests(), [("Hello!", "fr", "caption"), ("Hello!", "ko", "caption")])
        self.translator.answer("Salut !")
        self.assertEqual(self.public, [])                         # the others get both at once
        self.translator.answer("안녕!")
        self.assertEqual(self.shown, [("Hello!", "…", False), ("Salut !", "…", True), ("Salut !", "안녕!", True)])
        self.assertEqual(self.public, [("Salut !", "안녕!")])
        self.assertEqual(self.xs.caption.call_args_list, [mock.call("German", "Salut !", "안녕!")])

    def test_english_as_second_needs_one_request(self):
        self.change(caption_second_language="en")
        self.push()
        self.assertEqual(self.translator.requests(), [("Hello!", "fr", "caption")])
        self.translator.answer("Salut !")
        self.assertEqual(self.shown[1:], [("Salut !", "Hello!", True)])
        self.assertEqual(self.public, [("Salut !", "Hello!")])
        self.push(2)
        self.translator.answer(None)     # English is there anyway: once, and it is one of the chosen languages
        self.assertEqual(self.shown[-1], ("Hello!", "", True))
        self.assertEqual(self.public[-1], ("Hello!",))

    def test_english_as_first_is_there_at_once(self):
        self.change(caption_language="en")
        self.push()
        self.assertEqual(self.shown, [("Hello!", "…", True)])
        self.translator.answer("안녕!")
        self.assertEqual(self.shown[1:], [("Hello!", "안녕!", True)])
        self.assertEqual(self.public, [("Hello!", "안녕!")])

    def test_failures(self):
        self.push()
        self.translator.answer("Salut !", None)
        self.assertEqual(self.shown[-1], ("Salut !", "Korean: not translated", True))
        self.assertEqual(self.public, [("Salut !",)])
        self.push(2)
        self.translator.answer(None, "안녕!")
        self.assertEqual(self.shown[-1], ("Hello!", "안녕!", True))
        self.assertEqual(self.public[-1], ("안녕!",))              # nobody else gets the English words
        self.push(3)
        self.translator.answer(None, None)
        self.assertEqual(self.shown[-1], ("Hello!", "Korean: not translated", True))
        self.assertEqual(len(self.public), 2)
        self.translator.accepts = self.translator.ready = False   # the yellow line at the top says it already
        self.push(4)
        self.assertEqual(self.shown[-1], ("Hello!", "", True))

    def test_the_second_one_is_late(self):
        with mock.patch.object(app, "SECOND_SECONDS", 0.05):
            self.push(1)
            self.push(2, "Bye!")
            asked, self.translator.asked = self.translator.asked, []
            asked[2][2]("Au revoir !"), asked[3][2]("안녕히!")       # line 2 is complete, but line 1 is older
            self.assertEqual(self.public, [])
            asked[0][2]("Salut !")
            self.wait_for(lambda: len(self.public) == 2)
        self.assertEqual(self.public, [("Salut !",), ("Au revoir !", "안녕히!")])
        asked[1][2]("안녕!")                                       # the window still gets it
        self.assertEqual(self.shown[-1], ("Salut !", "안녕!", True))
        self.assertEqual(len(self.public), 2)

    def test_changes_while_it_waits(self):
        self.push()
        self.change(caption_second=False)
        self.translator.answer("Salut !", "안녕!")
        self.assertEqual(self.shown[-1], ("Hello!", "", True))
        self.assertEqual(self.public, [])

    def test_swear_words_show_the_english_line_once(self):
        source = "What the fuck was that"
        self.push(1, source)
        self.translator.answer(f"C'était quoi ?  [{source}]", f"뭐였어?  [{source}]")
        self.assertEqual(self.shown[-1], (f"C'était quoi ?  [{source}]", "뭐였어?", True))
        self.assertEqual(self.public, [("C'était quoi ? [fuck]", "뭐였어?")])


for name in dir(test_app.RepliesTest):
    if name.startswith("test_"):
        setattr(CaptionsTest, name, None)


class ThreeRepliesTest(CaptionsTest):
    def setUp(self):
        test_app.RepliesTest.setUp(self)
        self.change(reply_second=True, reply_third=True, reply_third_language="ko")

    def test_all_three(self):
        self.controller.say(1, "Hello my friend")
        self.assertEqual([r[1] for r in self.translator.requests()], ["ru", "en", "ko"])
        self.translator.answer("Привет, мой друг", "Hello, my friend!")
        self.assertEqual(self.sent, [])
        self.translator.answer("안녕, 친구야")
        self.assertEqual(self.sent, [["Привет, мой друг\n(Hello my friend)\n(안녕, 친구야)"]])
        self.assertEqual(self.news[-1], Reply(1, "Hello my friend", "Привет, мой друг", "Russian", more=("Hello my friend", "안녕, 친구야")))
        self.assertEqual(self.translator.requests(), [("Привет, мой друг", "en", "check")])

    def test_one_fails(self):
        for answers, sent, more, extra in (
            (("Привет", "Hello", None), "Привет\n(Hello)", ("Hello",), dict(language="Russian", missing=("Korean",))),
            ((None, "Hello", "안녕"), "Hello\n(안녕)", ("안녕",), dict(failed=True)),
            ((None, None, "안녕"), "Hello\n(안녕)", ("안녕",), dict(failed=True, missing=("English",))),
            ((None, None, None), "Hello", (), dict(failed=True, missing=("English", "Korean"))),
            (("lol", "LOL", "lol"), "lol", (), dict(language="Russian"))):
            self.translator.asked.clear()
            self.controller.say(1, "Hello")
            self.translator.answer(*answers)
            self.assertEqual(self.sent[-1], [sent])
            self.assertEqual(self.news[-1], Reply(1, "Hello", sent.split("\n")[0], more=more, **extra))


for name in [n for n in vars(CaptionsTest) if n.startswith("test_")]:
    if name not in vars(ThreeRepliesTest):
        setattr(ThreeRepliesTest, name, None)


class LanesTest(unittest.TestCase):
    def test_first_languages_go_first_and_the_oldest_extra_is_dropped(self):
        t = translation.Translator(ROOT, lambda *_: None); t._ready = True; dropped = []
        for n in range(6):
            self.assertTrue(t.submit(f"line {n}", "ko", lambda r, n=n: dropped.append((n, r)), "caption", True))
        self.assertTrue(t.submit("line 9", "fr", print, "caption"))
        self.assertTrue(t.submit("reply", "en", print, "reply", True))
        self.assertTrue(t.submit("reply", "ru", print, "reply"))
        self.assertEqual(dropped, [(0, None), (1, None)])
        self.assertEqual([(r.text, r.language) for r in iter(t._next, None)],
                         [("reply", "ru"), ("reply", "en"), ("line 9", "fr"), *((f"line {n}", "ko") for n in (2, 3, 4, 5))])
        self.assertFalse(t.submit("x", "ko", print, "check", True))


class OutputsTest(unittest.TestCase):
    def box(self):
        return mock.patch.object(vrchat.threading, "Thread")

    def test_the_second_language_only_uses_free_room(self):
        with self.box():
            b = vrchat.VRChatChatbox(port=1)
        self.addCleanup(b._socket.close)
        next_text = lambda: (b._next_job(time.monotonic())[0] or ("", None))[1]
        b.caption("Salut !", "안녕!"); b.caption("💨 Fart")
        self.assertEqual(next_text(), "Salut !\n(안녕!)\n💨 Fart")
        b.caption("a" * 100, "b" * 60)
        self.assertEqual(next_text(), "a" * 100)
        b.caption("a" * 90, "b" * 10); b.caption("c" * 90, "d" * 10)
        self.assertEqual([next_text(), next_text()], ["a" * 90, "c" * 90 + "\n(" + "d" * 10 + ")"])

    def test_pop_up(self):
        with mock.patch.object(xsoverlay.threading, "Thread"):
            x = xsoverlay.XSOverlayNotifier(lambda *_: None)
        x._connected = True
        x.caption("German", "Salut !" * 10, "안녕!" * 5)
        title, text, seconds = x._next(0)
        self.assertEqual((title, text.count("\n")), ("German", 1))
        self.assertAlmostEqual(seconds, 1.5 + 70 / 15)
        x.caption("German", "un", "하나"); x.caption("French", "deux", "둘")
        self.assertEqual(x._next(0)[1], "un\ndeux")


class WindowTest(test_ui.WindowCase):
    BOTH = dict(caption_language="fr", caption_second=True, caption_second_language="ko")

    def test_a_line_that_was_cleared_does_not_come_back(self):
        w = self.make(**self.BOTH)
        w.show_caption(caption(1, "Hello!", False))
        w.show_caption(test_ui.Caption(1, "Salut !", "German", True, 100.0, 2.0, 0.5, second_note="…"))
        w.view.clear()
        w.show_caption(test_ui.Caption(1, "Salut !", "German", True, 100.0, 2.0, 0.5, second="안녕!"))
        self.assertEqual(w.view.lines(), [])
        self.assertEqual(list(w.settings_page.delays), [0.5])     # counted once
        w.view._undo_clear()
        self.assertEqual([(l.text, l.notes) for l in w.view._lines], [("Salut !", [("안녕!", "second")])])

    def test_copy_has_both(self):
        w = self.make(**self.BOTH)
        w.show_caption(test_ui.Caption(1, "Salut !", "German", True, 100.0, 2.0, 0.5, second="안녕!"))
        w.show_caption(test_ui.Caption(2, "Oui", "German", True, 120.0, 2.0, 0.5, second_note="Korean: not translated"))
        self.assertEqual([l.copied() for l in w.view._lines], ["Salut !\n안녕!", "Oui"])

    def test_switch_in_the_settings(self):
        w = self.make()
        w.open_settings()
        page, picker = w.settings_page, w.caption_language_pages["caption_second_language"]
        self.assertFalse(page.second.isEnabled())
        page.switches["caption_second"].click()
        self.assertIs(w.pages.currentWidget(), picker)             # English and English says nothing new
        picker.rows["ko"].click()
        self.assertIs(w.pages.currentWidget(), page)
        self.assertEqual((page.second.note, w.settings.caption_languages()), ("Korean", ["en", "ko"]))
        self.assertIn("Korean", w.translation_notice.text())
        self.assertIn("Showing only English", w.translation_notice.text())
        w._change("caption_language", "fr")
        self.assertIn("The translator needs files", (w.set_status("translation", "missing", ""), w.translation_notice.text())[1])
        self.assertIn("Sends French and Korean", page.switches["vrchat_captions"].note)
        w._change("caption_second_language", "en")
        self.assertIn("French needs files", w.translation_notice.text())
        page.switches["caption_second"].click(); page.switches["caption_second"].click()
        self.assertIs(w.pages.currentWidget(), page)               # French and English: nothing to ask

    def test_third_language(self):
        w = self.make(reply_translate=True, reply_language="ru")
        page, picker = w.replies_page, w.reply_language_pages["reply_third_language"]
        self.click(w.reply.language)
        self.assertFalse(page.third_on.isEnabled())
        page.second_on.click()
        page.third_on.click()
        self.assertIs(w.pages.currentWidget(), picker)
        QTest.keyClick(w, Qt.Key.Key_Escape)
        self.assertFalse(page.third_on.isChecked())                # nothing chosen: it says off
        page.third_on.click()
        picker.rows["ko"].click()
        self.assertEqual(w.reply.language.accessibleName(), "To Russian + English + Korean")
        w.reply.edit.setPlainText("a" * 47)
        self.assertTrue(w.reply.counter.text().startswith("47 / 46"))
        self.assertIn("May be split", w.reply.counter.text())
        page.third.click(); picker.rows["en"].click()
        self.assertIn("shown once", page.third.note)
        self.assertEqual(w.reply.language.accessibleName(), "To Russian + English")

    def test_nothing_is_cut_off_or_covered_with_three_languages(self):
        longest = sorted(CAPTION_LANGUAGES, key=lambda code: len(CAPTION_LANGUAGES[code]))[-3:]
        for codes in (("ru", "en", "ko"), longest, ("ru", "es", "tr")):
            w = self.make(reply_translate=True, reply_language=codes[0], reply_second=True, reply_second_language=codes[1],
                          reply_third=True, reply_third_language=codes[2])
            bar = w.reply
            for text in ("", "Hello! " * 25):
                bar.edit.setPlainText(text)
                for width in range(400, 1100, 25):
                    w.resize(width, 440)
                    pump()
                    parts = (bar.language, bar.edit, bar.counter, bar.button)
                    for part in parts:
                        self.assertGreaterEqual(part.width(), 1 if part is bar.edit else part.sizeHint().width(), width)
                        self.assertTrue(bar.rect().contains(part.geometry()), (width, part.accessibleName()))
                        for other in parts:
                            self.assertTrue(part is other or not part.geometry().intersects(other.geometry()), width)
                    self.assertGreaterEqual(bar.edit.width(), 340)


class WholeProgram(test_replies.ProgramCase):
    def test_captions_in_two_languages_reach_the_chatbox(self):
        def act():
            self.wait_for(lambda: self.controller._translator and self.controller._translator.ready)
            for n, text in enumerate(("Where are you?", "I am late", "Where are you?"), 1):
                self.controller._on_caption(Caption(n, text, "French", True, 10.0 * n, 1.0, 0.5))
            view = self.window.view
            self.wait_for(lambda: len(view._lines) == 3 and all(l.notes and l.notes[0][0] != "…" for l in view._lines))
            self.lines = [(l.text, l.notes[0]) for l in view._lines]
            self.wait_for(lambda: "\n".join(self.vrchat.texts).count("Где ты?") == 2)
        with mock.patch.multiple(vrchat, CAPTION_GAP=0.05, OWN_WORDS=0.05):
            self.run_program(act, vrchat_captions=True, caption_language="ru", caption_second=True, caption_second_language="de")
        self.assertEqual(self.lines, [("Где ты?", ("Wo bist du?", "second")), ("Я опаздываю", ("German: not translated", "wait")),
                                      ("Где ты?", ("Wo bist du?", "second"))])
        self.assertEqual("\n".join(self.vrchat.texts), "Где ты?\n(Wo bist du?)\nЯ опаздываю\nГде ты?\n(Wo bist du?)")

    def test_three_languages_to_the_chatbox(self):
        def act():
            self.wait_for(lambda: self.controller._translator and self.controller._translator.ready)
            QTest.keyClicks(self.window.reply.edit, "Where are you?")
            QTest.keyClick(self.window.reply.edit, Qt.Key.Key_Return)
            self.wait_for(lambda: self.vrchat.texts and len(self.window.view._lines[0].notes) == 3)
            self.lines = self.window.view._lines[0].text, [t.strip("\u2068\u2069") for t, _ in self.window.view._lines[0].notes]
        self.run_program(act, reply_translate=True, reply_language="ru", reply_second=True, reply_third=True, reply_third_language="de")
        self.assertEqual(self.vrchat.texts, ["Где ты?\n(Where are you?)\n(Wo bist du?)"])
        self.assertEqual(self.lines, ("Где ты?", ["Where are you?", "Wo bist du?", "It means: \u2068Where are you now?"]))


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0], "SettingsTest", "CaptionsTest", "ThreeRepliesTest", "LanesTest", "OutputsTest", "WindowTest", "WholeProgram"])
