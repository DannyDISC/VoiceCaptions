"""The language of the program: python tests/test_words.py"""

import json
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "libs"), str(ROOT)]

import test_ui  # noqa: E402  the application, without a window on the screen
from PySide6.QtGui import QFontMetrics  # noqa: E402
from PySide6.QtWidgets import QAbstractButton, QLabel  # noqa: E402
from voicecaptions import speech, ui, vr, words  # noqa: E402
from voicecaptions.languages import CAPTION_LANGUAGES  # noqa: E402
from voicecaptions.settings import Settings  # noqa: E402
from voicecaptions.sounds import CATEGORIES  # noqa: E402

OTHERS = [code for code in words.PROGRAM_LANGUAGES if code != "en"]
PLACES = re.compile(r"\{\w+\}")
OWN_NAMES = {"ROCm", "CUDA", "Vulkan", *words.PROGRAM_LANGUAGES.values()}     # the same in every language


def file_of(code: str) -> dict[str, str]:
    return json.loads((ROOT / "voicecaptions" / "words" / f"{code}.json").read_text("utf-8"))


class Case(unittest.TestCase):
    def tearDown(self) -> None:
        words.choose("en")

    def using(self, texts: dict[str, str], code: str = "fr") -> None:
        """This language with only these texts."""
        with mock.patch.object(Path, "read_text", lambda *_: json.dumps(texts)):
            words.choose("en")
            words.choose(code)


class LookUpTest(Case):
    def test_english_stays(self) -> None:
        self.assertEqual((words.current(), words.tr("Settings")), ("en", "Settings"))

    def test_whole_texts_sentences_and_rows(self) -> None:
        self.using({"Back": "Retour", "One.": "Un.", "Two. Three.": "Deux trois.", "Two.": "FAUX", "Three.": "FAUX"})
        for english, french in (("Back", "Retour"), ("One.", "Un."), ("One. Two. Three.", "Un. Deux trois."),
                                ("One.\n\nBack", "Un.\n\nRetour"), ("Back  ·  One.", "Retour  ·  Un."),
                                ("One. Unknown words. One.", "Un. Unknown words. Un."), ("", ""), ("12:30", "12:30")):
            self.assertEqual(words.tr(english), french)
        self.assertEqual(words.untranslated("One. Unknown words. Back"), ["Unknown words."])

    def test_places(self) -> None:
        self.using({"To {languages}": "En {languages}", "{n} of {n2} parts": "{n2} parties, {n}", "Open {any} now": "Ouvrir {any}",
                    "It uses Vulkan, because {text}.": "Vulkan, car {text}.", "it did not start": "pas de démarrage",
                    "Sends {language} and {language2}.": "Envoie en {language} et {language2}."})
        for english, french in (("To German", "En allemand"), ("To German + Korean", "En allemand + coréen"),
                                ("2 of 10 parts", "10 parties, 2"), ("Open Back {n} now", "Ouvrir Back {n}"),
                                ("It uses Vulkan, because it did not start.", "Vulkan, car pas de démarrage."),
                                ("Sends English and Traditional Chinese.", "Envoie en anglais et chinois (traditionnel)."),
                                ("To Nobody", "To Nobody")):
            self.assertEqual(words.tr(english), french)

    def test_a_place_for_a_name_does_not_take_whole_sentences(self) -> None:
        self.using({"{any} for {any2}": "{any} pour {any2}", "Open Settings.": "Ouvrir."})
        self.assertEqual(words.tr("ROCm for AMD"), "ROCm pour AMD")
        self.assertEqual(words.tr("Open Settings. Only English for now. Bye."), "Ouvrir. Only English pour now. Bye.")
        self.assertEqual(words.untranslated("Unknown one. Open Settings."), ["Unknown one."])

    def test_words_of_people_are_not_looked_up(self) -> None:
        self.using({"Back": "Retour"})
        self.assertEqual(words.tr(words.Raw("Back")), "Back")
        self.using({"Back": "Retour", "Hi. ({any})": "Salut. ({any})", "{language}: {any}, woman, {text}": "{language} : {any}, femme, {text}",
                    "Wait.": "Attendez."})
        for said in ("Back", "Wait. Back", "Back, Back\nWait."):
            self.assertEqual(words.tr(f"Hi. ({words.own(said)})"), f"Salut. ({words.own(said)})")
            self.assertEqual(words.tr(f"Back  ·  {words.own(said)}"), f"Retour  ·  {words.own(said)}")
        self.assertEqual(words.tr(f"French: {words.own('Back')}, woman, Back"), f"Français : {words.own('Back')}, femme, Retour")

    def test_a_missing_or_broken_file_leaves_english(self) -> None:
        for trouble in (FileNotFoundError(), ValueError()):
            words.choose("en")
            with mock.patch.object(Path, "read_text", side_effect=trouble), self.assertLogs("voicecaptions.words", "ERROR"):
                words.choose("fr")
            self.assertEqual(words.tr("Settings"), "Settings")

    def test_every_language_has_a_name_in_every_language(self) -> None:
        heard = [name[:1].upper() + name[1:] for name in speech.LANGUAGES.values()]
        for code in OTHERS:
            words.choose(code)
            for name in {*CAPTION_LANGUAGES.values(), *heard}:
                self.assertTrue(words._windows_name(words._NAMES[name], code), (code, name))
        words.choose("fr")
        self.assertEqual((words.tr("German"), words.language_name("German")), ("Allemand", "allemand"))
        with mock.patch.object(words.ctypes, "WinDLL", side_effect=OSError):    # an old Windows
            words._windows_name.cache_clear()
            self.assertEqual(words.language_name("German"), "German")
        words._windows_name.cache_clear()

    def test_the_language_of_windows(self) -> None:
        for name, code in (("fr-CA", "fr"), ("en-GB", "en"), ("ko-KR", "ko"), ("pt-PT", "pt"), ("zh-CN", "zh"), ("zh-TW", "en"),
                           ("zh-Hant-HK", "en"), ("it-IT", "en")):
            def give(_number, buffer, *_, name=name):
                buffer.value = name
            with mock.patch.object(words.ctypes, "windll") as windll:
                windll.kernel32.LCIDToLocaleName = give
                self.assertEqual(words.windows_language(), code, name)


class FilesTest(Case):
    """The files with the translations. The meaning can only be checked by people."""

    def test_all_have_the_same_texts_and_places(self) -> None:
        wanted = list(file_of("fr"))
        self.assertGreater(len(wanted), 600)
        for code in OTHERS:
            texts = file_of(code)
            self.assertEqual(list(texts), wanted, code)
            for english, text in texts.items():
                self.assertEqual(sorted(PLACES.findall(english)), sorted(PLACES.findall(text)), (code, english))
                self.assertEqual(english.count("\n"), text.count("\n"), (code, english))
                self.assertEqual(text, text.strip(), (code, english))
                self.assertTrue(text, (code, english))

    def test_older_cpu_messages_are_available_in_all_languages(self):
        engine = speech.SpeechEngine
        for code in OTHERS:
            words.choose(code)
            for text in (engine.EXPERIMENTAL, engine._TOO_OLD, engine._COMPAT_MISSING):
                self.assertEqual(words.untranslated(text), [], (code, text))

    def test_the_notes_of_the_speech_ai(self) -> None:
        self.assertEqual(set(ui.SPEECH_NOTES), {speech.MISSED, speech.UNCLEAR})
        self.assertLessEqual({*ui.SPEECH_NOTES, vr.LOOK, *(text for text, _ in vr.TEST), *(each.label for each in CATEGORIES)},
                             set(file_of("fr")))


class WindowTest(test_ui.WindowCase):
    """Every page in every language."""

    ALL = dict(vrchat_captions=True, caption_second=True, caption_second_language="fr", live_translate=True, speak=True, voice=True,
               reply_translate=True, reply_language="ko", reply_second=True, vr_panel=True, vrchat_live=True)

    def tearDown(self) -> None:
        super().tearDown()
        words.choose("en")

    @staticmethod
    def texts(window) -> set[str]:
        """What the window shows, in English."""
        rows = [row for row in window.findChildren(ui.Row)]
        shown = {text for row in rows for text in (row.title, row.note)}
        shown |= {each.english() for each in [*window.findChildren(QLabel), *window.findChildren(QAbstractButton)] if hasattr(each, "english")}
        return {text for text in shown | set(window.view.HELP) | set(window.view.HELP_OFF)
                if text and not isinstance(text, words.Raw)}

    def test_no_text_stays_english(self) -> None:
        words.choose("fr")
        shown = set()
        for settings in ({}, self.ALL, self.ALL | dict(vrchat_live=False, captions=False), dict(caption_language="de"),
                         dict(vrchat=False, program_language="fr"), dict(caption_language="ja", vrchat_captions=True, graphics="cuda")):
            window = self.make(**settings)
            window.open_settings()
            shown |= self.texts(window)
        self.assertGreater(len(shown), 250)
        left = {text: rest for text in shown if (rest := [
            piece for piece in words.untranslated(text) if piece not in OWN_NAMES and not re.search(r"Voice Captions \d", piece)])}
        self.assertEqual(left, {})

    def test_the_choice_changes_every_text_at_once(self) -> None:
        window = self.make(**self.ALL)
        window.open_settings()
        page = window.settings_page
        window.show_caption(test_ui.caption(1, "Settings"))
        self.assertEqual(page.program_language.note, "Auto: the language of Windows")
        self.click(page.program_language)
        self.assertIs(window.pages.currentWidget(), window.program_language_page)
        texts = file_of("fr")
        self.click(window.program_language_page.rows["fr"])
        self.assertEqual((window.settings.program_language, words.current()), ("fr", "fr"))
        self.assertEqual(page.program_language.note, "Français")
        self.assertEqual(window.status.clear.text(), texts["Clear"])
        self.assertEqual(window.status.clear.english(), "Clear")
        self.assertEqual(window.reply.edit.placeholderText(), texts["Type a reply"])
        self.assertEqual(page.switches["captions"].accessibleName(), texts["Show captions of other people"])
        self.assertEqual(window.view._lines[0].text, "Settings", "words of people stay")
        self.click(window.program_language_page.rows["en"])
        self.assertEqual((window.status.clear.text(), page.switches["captions"].accessibleName()),
                         ("Clear", "Show captions of other people"))

    def test_words_of_people_and_names_stay(self) -> None:
        words.choose("de")
        window = self.make(voice=True, mic="mic:Music", source="app:Music.exe")
        window.speak.show()
        for text in ("Settings", "Wait. Thanks for coming. German. Bye"):
            window.speak.tell("Not sent, not clear. Please say it again." + f" ({words.own(text)})", ui.WARN)
            self.assertIn(words.own(text), words.tr(window.speak.words.english()))
        self.assertEqual((window.settings_page.mic.note, window.status.source.english()), ("Music", "Music"))
        self.assertEqual((words.tr(window.settings_page.mic.note), words.tr(window.status.source.english())), ("Music", "Music"))
        page = window.notes_page
        page.show_notes("1.2.3", "New: a button for ready phrases.\nSettings", 0)
        self.assertEqual(page.notes.text(), "New: a button for ready phrases.\nSettings")
        zira = ui.Voice("zira", "Best", "en-US", True)
        window.voice_page.open_for([zira], zira)
        test_ui.pump()
        self.assertEqual(words.tr(window.voice_page.rows["zira"].title), f"{words.own('Best')}, weiblich, United States")

    def test_the_reply_bar_shows_all_its_words(self) -> None:
        for code in words.PROGRAM_LANGUAGES:
            words.choose(code)
            for more in ({"reply_translate": False}, {"reply_second": False}, {"reply_language": "zh-TR", "reply_second_language": "en"}):
                window = self.make(400, 600, **(self.ALL | more))
                bar = window.reply
                for width in (400, 480, 560, 620, 740, 900, 1200):
                    window.resize(width, 600)
                    for length in (0, 60, 200, 1100):
                        bar.edit.setPlainText("a" * length)
                        test_ui.pump()
                        for part in (bar.language, bar.button, bar.counter):
                            self.assertGreaterEqual(part.width(), part.sizeHint().width(), (code, more, width, length, part.english()))
                            self.assertLessEqual(part.geometry().right(), bar.width(), (code, more, width, length))

    def test_the_refresh_button_after_another_language(self) -> None:
        window = self.make(400, 600)
        for page in (window.source_page, window.mic_page):
            words.choose("en")
            window._reword()
            window.pages.setCurrentWidget(page)
            test_ui.pump()
            window.open_settings()
            words.choose("ru")
            window._reword()
            window.pages.setCurrentWidget(page)
            test_ui.pump()
            self.assertGreaterEqual(page.refresh_button.width(), page.refresh_button.sizeHint().width())

    def test_the_tag_beside_a_message_is_not_cut(self) -> None:
        for code in words.PROGRAM_LANGUAGES:
            words.choose(code)
            for size in (14, 26, 40):
                view = self.make(1500, 600, font_size=size).view
                gutter = view._column()[0]
                for tag in ("Partly sent", "Not sent"):
                    self.assertLessEqual(QFontMetrics(view._tag_font()).horizontalAdvance(words.tr(tag)), gutter - 14, (code, size, tag))

    def test_languages_are_found_by_both_names_and_in_order(self) -> None:
        words.choose("fr")
        page = self.make().language_page
        titles = [words.tr(row.title).casefold() for row in page._grid._rows]
        self.assertEqual(titles, sorted(titles))
        for wanted in ("allem", "german"):
            page.search.setText(wanted)
            self.assertEqual([code for code, row in page.rows.items() if not row.isHidden()], ["de"], wanted)

    def test_reports_stay_english(self) -> None:
        words.choose("fr")
        window = self.make()
        window.settings_page.set_engine("The translator is ready.")
        self.assertNotEqual(window.settings_page.engine.text(), "The translator is ready.")
        self.assertIn("The translator is ready.", self.copied(window.settings_page.copy_pc))

    def test_experimental_notice_is_temporary_and_does_not_hide_problems(self):
        words.choose("ru")
        window = self.make(400, 440)
        self.ready(window)
        message = speech.SpeechEngine.EXPERIMENTAL
        window.set_status("notice", "warning", message)
        test_ui.pump()
        self.assertIn("Экспериментальный", window.banner.text())
        self.assertEqual(window.status.light.state, "listening")
        self.assertEqual(window.banner._icon.color, ui.WARN)
        self.assertTrue(window._notice_timer.isActive())
        self.assertGreater(window.view.height(), 60)
        window.set_status("engine", "ok", "Speech AI in use: Fast, on GTX 1660 Ti, safe graphics mode off\n" + message)
        window._notice_timer.timeout.emit()
        self.assertFalse(window.banner.text())
        self.assertIn("Экспериментальный", window.settings_page.engine.text())
        window.set_status("speech", "error", speech.SpeechEngine._NO_MEMORY)
        window.set_status("notice", "warning", message)
        self.assertEqual(window.banner.text(), words.tr(speech.SpeechEngine._NO_MEMORY))
        self.assertEqual(window.banner._icon.color, ui.BAD)
        window.set_status("notice", "error", "Failed reply")
        window.set_status("notice", "warning", message)
        self.assertEqual(window.banner.text(), "Failed reply")

    def test_the_narrowest_window_is_wide_enough(self) -> None:
        for code in words.PROGRAM_LANGUAGES:
            words.choose(code)
            window = self.make(400, 600, **self.ALL)
            for index in range(window.pages.count()):
                page = window.pages.widget(index)
                window.pages.setCurrentWidget(page)
                test_ui.pump()
                self.assertLessEqual(page.minimumSizeHint().width(), 400, (code, type(page).__name__, index))
                if hasattr(page, "area"):
                    self.assertLessEqual(page.area.widget().minimumSizeHint().width(), page.area.viewport().width(),
                                         (code, type(page).__name__, "inside"))
            for name, stepper in window.settings_page.vr_steps.items():
                for value in stepper._limits:
                    stepper.value = value
                    stepper._show()
                    self.assertLessEqual(stepper.number.sizeHint().width(), stepper.number.width(), (code, name, value))
            window._set_paused(True)
            test_ui.pump()
            self.assertLessEqual(window.status.minimumSizeHint().width(), 400, (code, "paused"))
            self.assertEqual(window.width(), 400, code)
            state = max(QFontMetrics(ui._font(16)).horizontalAdvance(words.tr(each)) for each in ("On", "Off"))
            self.assertLessEqual(state, ui.Row._state_width(), code)
            self.assertLess(state, 110, code)


class SettingsTest(unittest.TestCase):
    def test_the_first_start_uses_the_language_of_windows(self) -> None:
        self.assertEqual(Settings().program_language, "auto")


if __name__ == "__main__":
    unittest.main()
