"""Tests for the caption window. No window ever appears on the screen."""

from __future__ import annotations

import ctypes
import json
import re
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "libs"), str(ROOT)]

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import (  # noqa: E402
    QColor, QFontMetrics, QGuiApplication, QInputMethodEvent, QMouseEvent, QWheelEvent,
)
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractButton, QApplication, QComboBox, QDialog, QLabel, QWidget,
)

from voicecaptions import __version__, ui  # noqa: E402
from voicecaptions.events import Caption, Reply as News, SoundEvent, Source  # noqa: E402
from voicecaptions.languages import CAPTION_LANGUAGES  # noqa: E402
from voicecaptions.settings import QUICK_LANGUAGES, Settings  # noqa: E402

app = QApplication.instance() or QApplication([])

LANGUAGES = {"en": "English", "de": "German", "fr": "French", "ja": "Japanese", "ar": "Arabic", "ru": "Russian"}
CATEGORIES = [SimpleNamespace(key=key, label=label, emoji=emoji, group=group) for key, label, emoji, group in (
    ("fart", "Fart", "💨", "funny"), ("burp", "Burp", "🤢", "funny"), ("laugh", "Laugh", "😂", "people"),
    ("siren", "Siren", "🚨", "alert"), ("dog", "Dog", "🐶", "other"))]
SOURCES = [Source("default", "All PC sound", "default"), Source("device:Index", "Valve Index", "device"),
           Source("app:VRChat.exe", "VRChat", "app"), Source("app:Discord.exe", "Discord", "app")]


def pump(seconds: float = 0.0) -> None:
    end = time.monotonic() + seconds
    while True:
        app.processEvents()
        if time.monotonic() >= end:
            return
        time.sleep(0.002)


def caption(id: int, text: str, final: bool = True, language: str = "German", started: float = 100.0,
            **second) -> Caption:
    return Caption(id, text, language, final, started, 2.0, 0.5, **second)


def sound(key: str = "fart") -> SoundEvent:
    category = next(c for c in CATEGORIES if c.key == key)
    return SoundEvent(category.key, category.label, category.emoji, 0.9, 100.0)


class WindowCase(unittest.TestCase):
    def setUp(self) -> None:
        self.windows: list[ui.CaptionWindow] = []

    def tearDown(self) -> None:
        for window in self.windows:
            window.close()
            window.deleteLater()
        pump()

    def make(self, width: int = 900, height: int = 600, list_sources=lambda: SOURCES, **settings):
        settings.setdefault("on_top", False)
        window = ui.CaptionWindow(Settings(**settings), LANGUAGES, CATEGORIES, list_sources)
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        window.resize(width, height)
        window.show()
        self.windows.append(window)
        window.changes = []
        window.settings_changed.connect(lambda s: window.changes.append(s))
        window.said, window.ids = [], []
        window.say.connect(lambda id, text: (window.ids.append(id), window.said.append(text)))
        window.typed = []
        window.typing.connect(window.typed.append)
        pump()
        return window

    def fill(self, window, count: int = 30, start: int = 1) -> None:
        for number in range(start, start + count):
            window.show_caption(caption(number, f"This is line number {number}."))
        pump()

    @staticmethod
    def ready(window) -> None:
        window.set_status("audio", "ok", "")
        window.set_status("speech", "ok", "")

    @staticmethod
    def click(widget: QWidget) -> None:
        QTest.mouseClick(widget, Qt.MouseButton.LeftButton)
        pump()

    def copied(self, button: QAbstractButton) -> str:
        """What this button copies. Never touches the person's own clipboard."""
        texts = []
        with mock.patch.object(ui.QGuiApplication, "clipboard", lambda: SimpleNamespace(setText=texts.append)):
            self.click(button)
        self.assertEqual(len(texts), 1)
        return texts[0]

    def assert_rows_fit(self, view) -> None:
        """Every row of every line stays in its column, and nothing covers the next words."""
        gutter, _, room = view._column()
        for line, below in zip(view._lines, [*view._lines[1:], None]):
            bottom = 0.0
            for layout, place in [(line.layout, 0.0), *line.small]:
                self.assertGreaterEqual(place, bottom)
                for index in range(layout.lineCount()):
                    row = layout.lineAt(index)
                    self.assertGreaterEqual(row.x(), 0)
                    self.assertLessEqual(row.x() + row.naturalTextWidth(), room + 1)
                    bottom = place + row.y() + row.height()
            bottom += line.top + view._tag_height(line, gutter)
            self.assertLessEqual(bottom, line.top + line.height + 1)
            if below:
                self.assertLessEqual(bottom, below.top)


class Captions(WindowCase):
    def test_live_text_is_updated_in_place(self):
        w = self.make()
        w.show_caption(caption(1, "Hello", final=False))
        self.assertTrue(w.view._lines[0].live)
        w.show_caption(caption(1, "Hello my", final=False))
        w.show_caption(caption(1, "Hello my friend."))
        self.assertEqual(w.view.lines(), ["Hello my friend."])
        self.assertFalse(w.view._lines[0].live)

    def test_empty_final_removes_the_line(self):
        w = self.make()
        w.show_caption(caption(1, "Uh", final=False))
        w.show_caption(caption(1, ""))
        w.show_caption(caption(2, ""))
        self.assertEqual(w.view.lines(), [])

    def test_late_guess_does_not_come_back(self):
        w = self.make()
        w.show_caption(caption(1, "Done."))
        w.show_caption(caption(1, "Don", final=False))
        w.show_caption(caption(2, "Noise", final=False))
        w.show_caption(caption(2, ""))
        w.show_caption(caption(2, "Noise", final=False))
        self.assertEqual(w.view.lines(), ["Done."])

    def test_ids_that_start_again_do_not_change_old_lines(self):
        w = self.make()
        w.show_caption(caption(1, "Old line.", started=100))
        w.show_caption(caption(1, "New", final=False, started=500))
        w.show_caption(caption(1, "New line.", started=500))
        self.assertEqual(w.view.lines(), ["Old line.", "New line."])

    def test_live_line_is_dimmer_and_marked(self):
        w = self.make()
        w.show_caption(caption(1, "MMMMMMMM", final=False))
        live = self.colors(w)
        w.show_caption(caption(1, "MMMMMMMM"))
        final = self.colors(w)
        self.assertIn(ui.LIVE.lower(), live)
        self.assertNotIn(ui.TEXT.lower(), live)
        self.assertIn(ui.TEXT.lower(), final)
        line = w.view._lines[0]
        edge = QPoint(6, round(w.view._y(line) + line.height / 2))
        self.assertNotEqual(w.view.viewport().grab().toImage().pixelColor(edge).name(), ui.ACCENT.lower())

    @staticmethod
    def colors(window) -> set[str]:
        image = window.view.viewport().grab().toImage()
        return {image.pixelColor(x, y).name() for y in range(0, image.height()) for x in range(0, image.width(), 2)}

    def test_shorter_live_text_does_not_bounce(self):
        w = self.make(420, 700)
        w.show_caption(caption(1, "word " * 30, final=False))
        tall = w.view._lines[0].height
        w.show_caption(caption(1, "word " * 5, final=False))
        self.assertEqual(w.view._lines[0].height, tall)
        w.show_caption(caption(1, "word " * 5))
        self.assertLess(w.view._lines[0].height, tall)

    def test_lost_live_text_becomes_normal(self):
        w = self.make()
        w.show_caption(caption(1, "Half a sen", final=False))
        w.view._settle_stale()
        self.assertTrue(w.view._lines[0].live)
        w.view._lines[0].updated -= ui.STALE + 1
        w.view._settle_stale()
        self.assertFalse(w.view._lines[0].live)
        self.assertFalse(w.view._stale_timer.isActive())

    def test_text_is_plain_and_one_line(self):
        w = self.make()
        w.show_caption(caption(1, "<b>Hi</b>\n &amp; \x07 \u202ebye", language="<i>German</i>"))
        line = w.view._lines[0]
        self.assertEqual(line.text, "<b>Hi</b> &amp; bye")
        self.assertEqual(line.layout.text(), "<b>Hi</b> &amp; bye")
        w.set_status("audio", "error", "<b>Bad</b>")
        self.assertEqual(w.banner.text(), "<b>Bad</b>")
        for label in w.findChildren(QLabel):
            self.assertEqual(label.textFormat(), Qt.TextFormat.PlainText, label.text())

    def test_right_to_left_rows_are_even_on_the_right(self):
        w = self.make(420, 700)
        w.show_caption(caption(1, "مرحبا كيف حالك اليوم أنا سعيد جدا بلقائك هنا في هذا العالم الجميل", language="Arabic"))
        layout = w.view._lines[0].layout
        self.assertGreater(layout.lineCount(), 1)
        ends = {round(layout.lineAt(i).x() + layout.lineAt(i).naturalTextWidth()) for i in range(layout.lineCount())}
        self.assertLessEqual(max(ends) - min(ends), 1)

    def test_very_long_word_stays_inside(self):
        w = self.make(420, 700)
        w.show_caption(caption(1, "x" * 400))
        layout = w.view._lines[0].layout
        _, left, _ = w.view._column()
        for index in range(layout.lineCount()):
            self.assertLessEqual(left + layout.lineAt(index).naturalTextWidth(), w.view.viewport().width())

    def test_memory_is_limited(self):
        w = self.make()
        self.fill(w, 400)
        self.assertEqual(len(w.view._lines), ui.MAX_LINES)
        self.assertEqual(w.view.lines()[-1], "This is line number 400.")

    def test_language_tag_can_be_hidden(self):
        w = self.make(show_language=True)
        w.show_caption(caption(1, "Hi"))
        self.assertEqual(w.view._tag_text(w.view._lines[0]), "German")
        self.assertGreater(w.view._column()[0], 0)
        w.settings_page.switches["show_language"].click()
        self.assertEqual(w.view._tag_text(w.view._lines[0]), "")
        self.assertEqual(w.view._column()[0], 0)

    def test_clear_and_undo(self):
        w = self.make()
        self.fill(w, 3)
        self.click(w.status.clear)
        self.assertEqual(w.view.lines(), [])
        self.assertTrue(w.view.undo.isVisible())
        w.show_caption(caption(9, "New."))
        self.click(w.view.undo)
        self.assertEqual(len(w.view.lines()), 4)
        self.assertEqual(w.view.lines()[-1], "New.")
        self.assertFalse(w.view.undo.isVisible())

    def test_clear_while_someone_talks(self):
        w = self.make()
        w.show_caption(caption(1, "Hel", final=False))
        self.click(w.status.clear)
        w.show_caption(caption(1, "Hello."))
        self.click(w.view.undo)
        self.assertEqual(w.view.lines(), ["Hello."])

    def test_undo_after_the_window_or_text_size_changed(self):
        w = self.make(900, 600)
        w.show_caption(caption(1, "word " * 40))
        self.click(w.status.clear)
        w.resize(420, 700)
        w._change("font_size", 40)
        pump()
        self.click(w.view.undo)
        layout = w.view._lines[0].layout
        self.assertEqual(layout.font().pixelSize(), 40)
        _, left, _ = w.view._column()
        for index in range(layout.lineCount()):
            self.assertLessEqual(left + layout.lineAt(index).naturalTextWidth(), w.view.viewport().width())


class TwoCaptionLanguages(WindowCase):
    """The second language comes with the first one, later, or never."""

    BOTH = {"caption_language": "fr", "caption_second": True, "caption_second_language": "ko"}

    def test_both_languages_in_one_place(self):
        w = self.make(**self.BOTH)
        self.fill(w, 20)
        tops = []
        coming, there = {"second_note": "…"}, {"second": "안녕!"}
        for text, final, second in (("Hello, where", False, coming), ("Hello!", False, coming),
                                    ("Salut !", True, coming), ("Salut !", True, there)):
            w.show_caption(caption(50, text, final, **second))
            line = w.view._lines[-1]
            self.assertEqual((line.text, line.live, [words for words, _ in line.notes]),
                             (text, not final, list(second.values())))
            tops.append((w.view._y(w.view._lines[-2]), line.height))
        self.assertEqual(tops, tops[:1] * 4)                       # nothing on the screen moved
        self.assertEqual(len(w.view._lines), 21)
        self.assertEqual(len(w.settings_page.delays), 21)          # a sentence counts once
        w.show_caption(caption(50, "Hello, where", False, second_note="…"))    # a late guess changes nothing
        self.assertEqual([words for words, _ in w.view._lines[-1].notes], ["안녕!"])

    def test_the_second_one_is_smaller_and_calmer(self):
        w = self.make(**self.BOTH)
        colors = []
        for second in ({"second": "MMMMMM"}, {"second_note": "Korean: not translated"}):
            w.show_caption(caption(1, "MMMMMM", **second))
            pump()
            image = w.view.viewport().grab().toImage()
            colors.append({image.pixelColor(x, y).name() for x in range(0, image.width(), 1)
                           for y in range(image.height() - 60, image.height())})
        self.assertIn(ui.SECOND.lower(), colors[0])
        self.assertIn(ui.DIM.lower(), colors[1])
        self.assertNotIn(ui.WARN.lower(), colors[1])               # the first line is good, so it is no alarm
        for size, second in ((14, 14), (16, 16), (26, 21), (72, 58)):
            w.view.set_style(size, True)
            self.assertEqual(w.view._note_font("second").pixelSize(), second)
            self.assertEqual(w.view._note_font("wait").pixelSize(), second)

    def test_dots_for_words_that_never_come_go_away(self):
        w = self.make(**self.BOTH)
        w.show_caption(caption(1, "Salut !", second_note="…"))
        self.assertTrue(w.view._stale_timer.isActive())
        w.show_caption(caption(2, "And then", False, second_note="…"))
        w.show_caption(caption(3, "Oui", second_note="Korean: not translated"))
        w.show_caption(caption(4, "Non", second_note="…"))
        for line in w.view._lines[:3]:
            line.updated -= 2 * ui.STALE
        height = w.view._lines[0].height
        w.view._settle_stale()
        self.assertEqual([[words for words, _ in line.notes] for line in w.view._lines],
                         [[], [], ["Korean: not translated"], ["…"]])
        self.assertFalse(any(line.live for line in w.view._lines))
        self.assertLess(w.view._lines[0].height, height)
        self.assertTrue(w.view._stale_timer.isActive())            # the last one still waits
        w.show_caption(caption(4, "Non", second="아니"))
        w.show_caption(caption(1, "Salut !", second="안녕!"))       # very late, but it still has its place
        self.assertEqual([words for words, _ in w.view._lines[0].notes], ["안녕!"])
        w.view._settle_stale()
        self.assertFalse(w.view._stale_timer.isActive())
        with mock.patch.object(w.view, "_stale_timer", mock.Mock(isActive=lambda: True)) as timer:
            w.show_caption(caption(5, "Someone talks", False))
        timer.start.assert_not_called()                            # or it never ends while people talk

    def test_words_that_were_no_speech_do_not_come_back(self):
        w = self.make(**self.BOTH)
        w.show_caption(caption(1, "Thank you.", False))
        w.view.clear()
        w.show_caption(caption(1, ""))
        w.view._undo_clear()
        self.assertEqual(w.view._lines, [])

    def test_the_first_language_that_fits_is_in_view(self):
        w = self.make(400, 440, reply_translate=True, reply_language="ko")
        page = w.reply_language_pages["reply_language"]
        w.replies_page.pick.emit("reply_language")
        bar = page.area.verticalScrollBar()
        pump(0.1)
        self.assertGreater(bar.value(), 0)              # it opens at the chosen one
        page.search.setText("a")
        pump(0.1)
        self.assertEqual(bar.value(), 0)

    def test_clear_stays_clear(self):
        w = self.make(**self.BOTH)
        w.show_caption(caption(1, "Salut !", second_note="…"))
        w.show_caption(caption(2, "And th", False, second_note="…"))
        w.view.clear()
        w.show_caption(caption(1, "Salut !", second="안녕!"))
        self.assertEqual(w.view.lines(), [])
        w.view._settle_stale()
        self.assertFalse(w.view._stale_timer.isActive())
        w.view._undo_clear()
        self.assertEqual([(line.text, line.notes) for line in w.view._lines],
                         [("Salut !", [("안녕!", "second")]), ("And th", [("…", "wait")])])
        self.assertTrue(w.view._stale_timer.isActive())            # the rest of the second one may never come
        w.show_caption(caption(2, "Et puis", second="그리고"))
        self.assertEqual(w.view.lines(), ["Salut !", "Et puis"])
        w.view.clear()
        w.view._forget_cleared()
        w.show_caption(caption(2, "Et puis", second="그리고"))
        self.assertEqual(w.view.lines(), [])

    def test_it_does_not_move_the_older_lines_that_are_read(self):
        w = self.make(**self.BOTH)
        for number in range(1, 40):
            w.show_caption(caption(number, f"Ligne {number}", second_note="…"))
        view = w.view
        view.verticalScrollBar().setValue(view.verticalScrollBar().value() - 300)
        pump()
        self.assertFalse(view.following)
        reading = next(line for line in view._lines if view._y(line) >= 0)
        y = view._y(reading)
        for number in (2, 39):                                     # above the place, and below it
            w.show_caption(caption(number, f"Ligne {number}", second="긴 줄 " * 60))
            pump()
            self.assertAlmostEqual(view._y(reading), y, delta=1)
            self.assertFalse(view.following)

    def test_copy_has_the_words_of_people_only(self):
        w = self.make(**self.BOTH)
        for number, second in enumerate(({"second": "안녕!"}, {"second_note": "Korean: not translated"},
                                         {"second_note": "…"}), 1):
            w.show_caption(caption(number, "Salut !", **second))
        copies = []
        for line in w.view._lines:
            w.view._select(line)
            copies.append(self.copied(w.view.copy))
        self.assertEqual(copies, ["Salut !\n안녕!", "Salut !", "Salut !"])

    def test_long_lines_fit_at_every_width_and_size(self):
        words = {"fr": "Tu veux voir le nouveau monde avec le grand lac ? C'est mon ami qui l'a créé. " * 3,
                 "ar": "هل تريد أن ترى العالم الجديد مع البحيرة الكبيرة؟ صديقي صنعه في ثلاثة أشهر. " * 3,
                 "long": "x" * 300}
        for width in (400, 900):
            for size in (14, 26, 72):
                w = self.make(width, 600, font_size=size, **self.BOTH)
                for number, (first, second) in enumerate((("fr", "ar"), ("ar", "fr"), ("long", "long")), 1):
                    w.show_caption(caption(number, words[first], second=words[second]))
                w.show_caption(caption(9, "Fin", second_note="…"))
                self.assert_rows_fit(w.view)

    def test_arabic_under_english(self):
        w = self.make(400, 600, **self.BOTH)
        w.show_caption(caption(1, "Hi! Where are you from?", second="مرحبا! من أين أنت؟"))
        line = w.view._lines[0]
        self.assertEqual(line.layout.lineAt(0).x(), 0)
        row = line.small[0][0].lineAt(0)
        places = [row.cursorToX(place) for place in (0, len("مرحبا!"))]
        first, later = [place[0] if isinstance(place, tuple) else place for place in places]
        self.assertGreater(first, later)                           # it begins on the right
        glyphs = [glyph for run in line.small[0][0].glyphRuns() for glyph in run.glyphIndexes()]
        self.assertTrue(glyphs)
        self.assertNotIn(0, glyphs, "Missing Arabic letters")


class Sounds(WindowCase):
    def test_same_sound_counts_up(self):
        w = self.make()
        w.show_sound(sound("fart"))
        w.show_sound(sound("fart"))
        w.show_sound(sound("burp"))
        w.show_sound(sound("fart"))
        self.assertEqual(w.view.lines(), ["💨 Fart ×2", "🤢 Burp", "💨 Fart"])

    def test_alerts_have_their_own_look(self):
        w = self.make()
        w.show_sound(sound("siren"))
        w.show_sound(sound("laugh"))
        self.assertEqual([line.alert for line in w.view._lines], [True, False])

    def test_switched_off_sounds_are_not_shown(self):
        w = self.make(sounds_off=["burp"])
        w.show_sound(sound("burp"))
        self.assertEqual(w.view.lines(), [])
        w.settings_page.switches["sounds"].click()
        w.show_sound(sound("fart"))
        self.assertEqual(w.view.lines(), [])

    def test_labels_are_never_cut_off(self):
        for width, size in ((420, 72), (400, 26), (900, 72), (900, 14)):
            w = self.make(width, 600, font_size=size)
            w.show_sound(SoundEvent("siren", "Gunshot or explosion", "💥", 0.9, 0.0))
            w.show_sound(sound("fart"))
            for _ in range(12):
                w.show_sound(SoundEvent("siren", "Gunshot or explosion", "💥", 0.9, 0.0))
            _, _, room = w.view._column()
            for line in w.view._lines:
                self.assertLessEqual(sum(w.view._sound_widths(line, line.size)) + 32, room, (width, size, line.text))
                self.assertGreaterEqual(line.size, ui.MIN_FONT)
            self.assertEqual(w.view._lines[1].size, size)  # a short label keeps the chosen size

    def test_many_long_labels_do_not_make_resizing_slow(self):
        w = self.make(900, 700, font_size=72)
        for number in range(ui.MAX_LINES):
            w.show_sound(SoundEvent(str(number), "Gunshot or explosion", "💥", 0.9, 0.0))
        start = time.perf_counter()
        w.resize(420, 700)
        pump()
        self.assertLess(time.perf_counter() - start, 0.5)


class Scrolling(WindowCase):
    def wheel(self, view, notches: int) -> None:
        middle = QPointF(view.viewport().rect().center())
        event = QWheelEvent(middle, view.viewport().mapToGlobal(middle), QPoint(), QPoint(0, 120 * notches),
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                            Qt.ScrollPhase.NoScrollPhase, False)
        app.sendEvent(view.viewport(), event)
        pump()

    def test_follows_the_newest_line(self):
        w = self.make()
        self.fill(w, 40)
        bar = w.view.verticalScrollBar()
        self.assertEqual(bar.value(), bar.maximum())
        last = w.view._lines[-1]
        self.assertLessEqual(w.view._y(last) + last.height, w.view.viewport().height())
        self.assertFalse(w.view.newest.isVisible())

    def test_few_lines_sit_at_the_bottom(self):
        w = self.make()
        w.show_caption(caption(1, "Hi"))
        line = w.view._lines[0]
        self.assertGreater(w.view._y(line) + line.height, w.view.viewport().height() - 30)

    def test_reading_older_lines_is_not_disturbed(self):
        w = self.make()
        view = w.view
        self.fill(w, 40)
        self.wheel(view, 3)
        self.assertFalse(view.following)
        self.assertTrue(view.newest.isVisible())
        reading = next(line for line in view._lines if view._y(line) >= 0)
        y = view._y(reading)
        self.fill(w, 5, start=41)
        w.show_caption(caption(99, "live", final=False))
        w.show_caption(caption(99, ""))
        self.assertAlmostEqual(view._y(reading), y, delta=1)
        self.assertIn("5 new", view.newest.text())
        # The button has its own strip and covers no text.
        self.assertFalse(view.newest.geometry().intersects(view.viewport().geometry()))
        self.click(view.newest)
        self.assertTrue(view.following)
        self.assertEqual(view.verticalScrollBar().value(), view.verticalScrollBar().maximum())
        self.assertFalse(view.newest.isVisible())

    def test_dropping_old_lines_does_not_move_the_text(self):
        w = self.make()
        view = w.view
        self.fill(w, ui.MAX_LINES)
        self.wheel(view, 5)
        reading = next(line for line in view._lines if view._y(line) >= 0)
        y = view._y(reading)
        self.fill(w, 20, start=1000)
        self.assertEqual(len(view._lines), ui.MAX_LINES)
        self.assertAlmostEqual(view._y(reading), y, delta=1)

    def test_scrolling_back_down_follows_again(self):
        w = self.make()
        self.fill(w, 40)
        self.wheel(w.view, 2)
        self.wheel(w.view, -20)
        self.assertTrue(w.view.following)
        self.fill(w, 1, start=50)
        self.assertEqual(w.view.verticalScrollBar().value(), w.view.verticalScrollBar().maximum())

    def test_resize_keeps_the_place(self):
        w = self.make()
        self.fill(w, 60)
        self.wheel(w.view, 6)
        anchor = w.view._anchor[0]
        w.resize(500, 700)
        pump(0.05)
        self.assertFalse(w.view.following)
        self.assertLessEqual(w.view._y(anchor), w.view.font_px * w.view.GAP + 1)
        self.assertGreater(w.view._y(anchor) + anchor.height, 0)
        w.view.follow()
        w.resize(1400, 500)
        pump(0.05)
        self.assertEqual(w.view.verticalScrollBar().value(), w.view.verticalScrollBar().maximum())

    def test_drag_scrolls_and_does_not_select(self):
        w = self.make()
        self.fill(w, 40)
        port = w.view.viewport()
        QTest.mousePress(port, Qt.MouseButton.LeftButton, pos=QPoint(300, 100))
        QTest.mouseMove(port, QPoint(300, 180))
        QTest.mouseMove(port, QPoint(300, 260))
        QTest.mouseRelease(port, Qt.MouseButton.LeftButton, pos=QPoint(300, 260))
        self.assertFalse(w.view.following)
        self.assertIsNone(w.view._selected)

    def test_new_lines_during_a_drag_do_not_move_the_text(self):
        w = self.make()
        self.fill(w, ui.MAX_LINES)  # from now on every new line drops an old one
        view, port = w.view, w.view.viewport()
        QTest.mousePress(port, Qt.MouseButton.LeftButton, pos=QPoint(300, 100))
        QTest.mouseMove(port, QPoint(300, 200))
        QTest.mouseMove(port, QPoint(300, 300))
        pump()
        reading = next(line for line in view._lines if view._y(line) >= 0)
        y = view._y(reading)
        self.fill(w, 5, start=1000)
        QTest.mouseMove(port, QPoint(300, 310))
        pump()
        self.assertAlmostEqual(view._y(reading), y + 10, delta=1)
        QTest.mouseRelease(port, Qt.MouseButton.LeftButton, pos=QPoint(300, 310))

    def test_a_tap_keeps_the_cursor_in_the_reply_box(self):
        w = self.make()
        self.fill(w, 40)
        w.reply.edit.setFocus()
        QTest.mouseClick(w.view.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(300, 300))
        self.assertIsNotNone(w.view._selected)
        self.assertIs(w.focusWidget(), w.reply.edit)
        w.open_settings()
        w.settings_page.back.emit()
        pump()
        self.assertIs(w.focusWidget(), w.reply.edit)

    def test_tap_and_copy(self):
        w = self.make()
        self.fill(w, 40)
        view, port = w.view, w.view.viewport()
        line = view._lines[-2]
        before = view.mapToGlobal(QPoint(0, 0)).y() + port.y() + view._y(line)
        point = QPoint(300, round(view._y(line) + line.height / 2))
        QTest.mousePress(port, Qt.MouseButton.LeftButton, pos=point)
        QTest.mouseMove(port, point + QPoint(5, 6))  # a shaking hand
        QTest.mouseRelease(port, Qt.MouseButton.LeftButton, pos=point + QPoint(5, 6))
        self.assertIs(view._selected, line)
        self.assertTrue(view.copy.isVisible())
        after = view.mapToGlobal(QPoint(0, 0)).y() + port.y() + view._y(line)
        self.assertAlmostEqual(before, after, delta=1)  # the button moved no text
        self.assertEqual(self.copied(view.copy), line.text)
        self.assertEqual(view.copy.text(), "Copied")
        pump(1.6)
        self.assertFalse(view.copy.isVisible())


class Status(WindowCase):
    def test_words(self):
        w = self.make()
        self.assertEqual(w.status.words.text(), "Starting")
        w.set_status("audio", "ok", "")
        w.set_status("speech", "waiting", "Loading the speech AI")
        self.assertEqual(w.status.words.text(), "Loading the speech AI")
        w.set_status("speech", "ok", "")
        self.assertEqual(w.status.words.text(), "Listening")
        w.set_talking(True)
        self.assertEqual(w.status.words.text(), "Someone is talking")
        w.set_talking(False)
        self.assertEqual(w.status.words.text(), "Listening")
        self.assertEqual(w.banner.text(), "")

    def test_errors_come_first(self):
        w = self.make()
        w.set_status("audio", "waiting", "Open VRChat to start.")
        w.set_status("speech", "error", "The speech AI stopped.")
        self.assertEqual(w.banner.text(), "The speech AI stopped.")
        self.assertEqual(w.status.light.state, "error")
        w.set_status("speech", "error", "")
        self.assertTrue(w.banner.text())
        self.ready(w)
        self.assertEqual(w.banner.text(), "")

    def test_long_waiting_message_is_shown_in_full(self):
        w = self.make(420, 700)
        w.set_status("speech", "ok", "")
        message = "VRChat is not open. Start it, or choose something else to listen to."
        w.set_status("audio", "waiting", message)
        self.assertEqual(w.banner.text(), message)
        w.set_status("audio", "waiting", "Open VRChat")
        self.assertEqual((w.status.words.text(), w.banner.text()), ("Open VRChat", ""))

    def test_status_words_fit_at_every_width(self):
        w = self.make()
        self.ready(w)
        w.set_talking(True)
        for width in range(400, 1000, 20):
            w.resize(width, 600)
            pump()
            self.assertTrue(w.status.room_for(w.status.words.text()), width)

    def test_long_source_name_ends_in_dots(self):
        w = self.make(420, 700, source="device:Speakers (Steam Streaming Speakers)")
        label = w.status.source
        self.assertGreater(QFontMetrics(label.font()).horizontalAdvance(label.text()), label.width())
        long = label.grab().toImage()
        label.setText(QFontMetrics(label.font()).elidedText(label.text(), Qt.TextElideMode.ElideRight, label.width()))
        self.assertTrue(label.text().endswith("…"))
        self.assertEqual(label.grab().toImage(), long)

    def test_missing_xsoverlay_is_only_on_the_settings_page(self):
        w = self.make()
        self.ready(w)
        w.set_status("xsoverlay", "error", "XSOverlay is not running.")
        self.assertEqual((w.status.words.text(), w.banner.text()), ("Listening", ""))
        self.assertEqual(w.settings_page.xsoverlay.text(), "XSOverlay is not running.")

    def test_pause(self):
        w = self.make()
        self.ready(w)
        states = []
        w.paused.connect(states.append)
        self.click(w.status.pause)
        self.assertEqual((w.status.words.text(), w.status.pause.text()), ("Paused", "Resume"))
        w.set_level(0.5)
        pump(0.1)
        self.assertFalse(any(w.status.meter.shown()))
        self.click(w.status.pause)
        self.assertEqual((w.status.words.text(), w.status.pause.text()), ("Listening", "Pause"))
        self.assertEqual(states, [True, False])

    def test_level_meter_moves_and_runs_out(self):
        w = self.make()
        meter = w.status.meter
        for _ in range(4):  # slower than the bars move: there must be no gaps
            w.set_level(0.6)
            pump(0.1)
        bars = [bar for bar in meter.shown() if bar]
        self.assertEqual(set(bars), {0.6})
        self.assertNotIn(0.0, meter.shown()[-4:])
        pump(0.5)
        self.assertEqual(meter.shown()[-1], 0.0)  # no new levels: the bars go flat instead of freezing
        for odd, shown in ((-1.0, 0.0), (5.0, 1.0), (float("inf"), 1.0), (float("nan"), 1.0)):
            w.set_level(odd)
            self.assertEqual(meter._level, shown)


class Reply(WindowCase):
    def test_enter_and_button_send(self):
        w = self.make()
        QTest.keyClicks(w.reply.edit, "  Hello there ")
        QTest.keyClick(w.reply.edit, Qt.Key.Key_Return)
        self.assertEqual(w.said, ["Hello there"])
        self.assertEqual(w.reply.edit.toPlainText(), "")
        QTest.keyClicks(w.reply.edit, "Second")
        self.click(w.reply.button)
        self.assertEqual(w.said, ["Hello there", "Second"])
        self.assertEqual(w.view.lines(), ["Hello there", "Second"])
        self.assertEqual(w.typed, [True, False, True, False])
        self.assertEqual(w.ids, [1, 2])

    def test_a_reply_that_did_not_arrive_stays_marked(self):
        w = self.make()
        w.say.connect(lambda id, text: w.show_reply_news(News(id, text, text, delivered=text != "second")))
        w._send_reply("first")
        w._send_reply("second")
        w.set_status("notice", "error", "VRChat did not get your message.")
        w.set_status("notice", "ok", "")    # the red bar goes away after some seconds
        self.assertEqual([(line.text, line.tag, line.alert, line.notes) for line in w.view._lines],
                         [("first", "You", False, []), ("second", "Not sent", True, [])])
        w._send_reply("third")
        w.set_status("notice", "error", "VRChat does not get your captions.")   # not about a reply
        self.assertEqual([line.tag for line in w.view._lines], ["You", "Not sent", "You"])

    def test_empty_text_is_not_sent(self):
        w = self.make()
        QTest.keyClicks(w.reply.edit, "   ")
        QTest.keyClick(w.reply.edit, Qt.Key.Key_Return)
        self.assertFalse(w.reply.button.isEnabled())
        self.assertEqual((w.said, w.typed, w.view.lines()), ([], [], []))

    def test_long_text_is_allowed_and_counted(self):
        w = self.make()
        w.reply.edit.setPlainText("a" * 200)
        self.assertIn("200 / 144", w.reply.counter.text())
        self.assertIn("split", w.reply.counter.text())
        QTest.keyClick(w.reply.edit, Qt.Key.Key_Enter)
        self.assertEqual(w.said, ["a" * 200])
        self.assertEqual(w.reply.counter.text(), "0 / 144")

    def test_emoji_count_as_two_like_in_vrchat(self):
        w = self.make()
        w.reply.edit.setPlainText("😂" * 72)
        self.assertEqual(w.reply.counter.text(), "144 / 144")
        w.reply.edit.setPlainText("😂" * 73)
        self.assertIn("split", w.reply.counter.text())

    def test_send_button_takes_the_word_that_is_being_composed(self):
        w = self.make()
        QTest.keyClicks(w.reply.edit, "Hi ")
        app.sendEvent(w.reply.edit, QInputMethodEvent("녕", []))

        def commit():  # what Windows does when it is asked to finish the word
            event = QInputMethodEvent("", [])
            event.setCommitString("녕")
            app.sendEvent(w.reply.edit, event)
        original, ui.QGuiApplication = ui.QGuiApplication, SimpleNamespace(
            inputMethod=lambda: SimpleNamespace(commit=commit))
        try:
            self.click(w.reply.button)
        finally:
            ui.QGuiApplication = original
        self.assertEqual(w.said, ["Hi 녕"])
        self.assertEqual(w.reply.edit.toPlainText(), "")

    def test_typing_stops_after_a_break(self):
        w = self.make()
        w.reply._idle.setInterval(50)
        QTest.keyClicks(w.reply.edit, "Hm")
        pump(0.15)
        self.assertEqual(w.typed, [True, False])
        QTest.keyClicks(w.reply.edit, "m")
        self.assertEqual(w.typed, [True, False, True])

    def test_box_grows_to_three_rows(self):
        w = self.make()
        one = w.reply.edit.height()
        self.assertGreaterEqual(one, 44)
        w.reply.edit.setPlainText("a\nb")
        two = w.reply.edit.height()
        w.reply.edit.setPlainText("a\nb\nc\nd\ne\nf")
        self.assertTrue(one < two < w.reply.edit.height())
        self.assertLess(w.reply.edit.height(), 2 * two)
        row = QFontMetrics(w.reply.edit.font()).lineSpacing()
        self.assertAlmostEqual(w.reply.edit.viewport().height(), 3 * row, delta=2)    # no half row under the third
        w.reply.edit.clear()
        self.assertEqual(w.reply.edit.height(), one)

    def test_long_reply_does_not_slip_to_the_left(self):
        w = self.make(420, 700)
        for letter in ("Hello everyone! I am deaf, so I read what you say with a caption program. It is a little slow, so "
                       "please give me a few seconds to answer. Thank you for being so patient with me!"):
            QTest.keyClicks(w.reply.edit, letter)
            self.assertEqual(w.reply.edit.horizontalScrollBar().value(), 0)
        self.assertGreater(w.reply.edit.verticalScrollBar().value(), 0)  # it did scroll down to the cursor

    def test_the_warning_names_words_from_other_programs(self):
        w = self.make()
        w.open_settings()
        note = lambda: w.settings_page.switches["vrchat_captions"].note
        self.assertIn("Discord", note())
        w._picked("source", "app:VRChat.exe")
        self.assertNotIn("Discord", note())
        self.assertIn("Everyone near you", note())

    def test_words_of_people_who_still_talk(self):
        w = self.make()
        w.open_settings()
        row = w.settings_page.switches["vrchat_live"]
        self.assertFalse(w.settings.vrchat_live)
        self.assertEqual((row.isEnabled(), row.note), (False, "First turn on the switch above."))
        w.settings_page.switches["vrchat_captions"].click()
        self.assertTrue(row.isEnabled())
        for words in ("Everyone near you", "can be wrong", "replies go first"):
            self.assertIn(words, row.note)
        row.click()
        self.assertTrue(w.settings.vrchat_live)
        self.assertTrue(w.settings.chats_live())
        w._change("caption_language", "de")
        self.assertFalse(row.isEnabled() or w.settings.chats_live())
        self.assertIn("Not for German", row.note)
        w._change("caption_language", "fr")
        self.assertEqual((row.isEnabled(), row.note), (False, "First turn on Translate words while people talk."))
        w._change("live_translate", True)
        self.assertNotIn("comes only", row.note)
        w._change("caption_second", True)
        w._change("vrchat_second", True)
        for first, second, words in (("fr", "en", ""), ("en", "fr", ""), ("fr", "es", "Spanish comes only with"),
                                     ("en", "ko", "Korean comes only with")):
            w._change("caption_language", first)
            w._change("caption_second_language", second)
            self.assertIn(words, row.note)
            self.assertEqual("comes only" in row.note, bool(words))
            self.assertTrue(w.settings_page.switches["live_translate"].isEnabled())
        w._change("caption_second_language", "en")
        self.assertIn("Not needed", w.settings_page.switches["live_translate"].note)
        w._change("caption_language", "fr")
        w._change("live", False)
        self.assertEqual(row.note, "First turn on Show words while people talk.")

    def test_two_languages_while_people_talk_are_an_experiment(self):
        w = self.make(vrchat_captions=True, caption_second=False, live_translate=True)
        w.open_settings()
        row, finished = (w.settings_page.switches[name] for name in ("vrchat_second", "vrchat_captions"))
        self.assertEqual((row.isEnabled(), row.note), (False, "Only for two caption languages."))
        w._change("caption_second_language", "fr")
        w._change("caption_second", True)
        self.assertFalse(row.isEnabled())
        self.assertIn("finished captions have both", row.note)
        self.assertIn("Sends English and French.", finished.note)
        w._change("vrchat_live", True)
        self.assertTrue(row.isEnabled())
        self.assertIn("(experimental)", row.title)
        self.assertIn("VRChat gets only English, and French stays in your window", row.note)
        self.assertNotIn("French", finished.note)
        row.click()
        self.assertTrue(w.settings.vrchat_second)
        self.assertIn("Sends English and French.", finished.note)
        w._change("caption_language", "de")     # no live words in German
        self.assertFalse(row.isEnabled())
        self.assertIn("Sends German and French.", finished.note)
        w._change("vrchat_captions", False)
        self.assertEqual((row.isEnabled(), row.note), (False, "First turn on Also send finished captions."))

    def test_hidden_without_vrchat(self):
        w = self.make(vrchat=False)
        self.assertFalse(w.reply.isVisible())
        w.open_settings()
        self.assertFalse(w.settings_page.switches["vrchat_captions"].isEnabled())
        w.settings_page.switches["vrchat"].click()
        w.settings_page.back.emit()
        self.assertTrue(w.reply.isVisible())
        self.assertTrue(w.settings_page.switches["vrchat_captions"].isEnabled())


class ReplyLines(WindowCase):
    """What happens to a reply while it is translated. The news has the number of its line."""

    RUSSIAN = {"reply_translate": True, "reply_language": "ru"}
    THREE = RUSSIAN | {"reply_second": True, "reply_third": True, "reply_third_language": "ko"}

    @staticmethod
    def notes(line) -> list[str]:
        return [re.sub("[\u2068\u2069]", "", text) for text, _ in line.notes]

    def test_from_waiting_to_the_meaning_in_one_line(self):
        w = self.make(**self.RUSSIAN)
        w._send_reply("Where are you?")
        w.show_caption(caption(1, "Here."))
        line = w.view._lines[0]
        w.show_reply_news(News(1, "Where are you?"))
        self.assertEqual((line.text, line.tag, line.live, line.notes), ("Where are you?", "Translating", True, []))
        w.show_reply_news(News(1, "Where are you?", "Где ты?", "Russian"))
        self.assertEqual((line.text, line.tag, line.live), ("Где ты?", "You", False))
        self.assertEqual(self.notes(line), ["You typed: Where are you?"])
        height = line.height
        w.show_reply_news(News(1, "Where are you?", "Где ты?", "Russian", meaning="Where are you now?"))
        self.assertEqual(self.notes(line), ["You typed: Where are you?", "It means: Where are you now?"])
        self.assertGreater(line.height, height)
        self.assertEqual(len(line.small), 2)
        self.assertEqual(w.view.lines(), ["Где ты?", "Here."])

    def test_without_translation_nothing_ever_looks_unfinished(self):
        w = self.make()
        tags = []
        w.say.connect(lambda *_: tags.append((w.view._lines[-1].tag, w.view._lines[-1].live)))
        w._send_reply("Hi")
        w.show_reply_news(News(1, "Hi", "Hi"))
        self.assertEqual(tags, [("You", False)])
        self.assertEqual(w.view._lines[0].notes, [])

    def test_a_failure_and_parts_are_told_in_words(self):
        w = self.make(**self.RUSSIAN)
        for text in ("one", "two", "three four", "five"):
            w._send_reply(text)
        w.show_reply_news(News(1, "one", "one", failed=True))
        w.show_reply_news(News(2, "two", "два", "Russian", parts=2))
        w.show_reply_news(News(3, "three four", "three\nfour", failed=True, parts=2))   # split between two words
        w.show_reply_news(News(4, "five", "пять", "Russian", failed=True, delivered=False, parts=3))
        self.assertEqual([self.notes(line) for line in w.view._lines], [
            ["Not translated. Your own words were sent."], ["You typed: two", "Sent in 2 parts"],
            ["Not translated. Your own words were sent.", "Sent in 2 parts"], ["You typed: five"]])
        self.assertEqual([line.tag for line in w.view._lines], ["You", "You", "You", "Not sent"])
        self.assertEqual([role for line in w.view._lines for _, role in line.notes],
                         ["problem", "note", "note", "problem", "note", "note"])
        w.show_reply_news(News(1, "one", "раз", "Russian", missing=("English",)))
        w.show_reply_news(News(2, "two", "два", "Russian", delivered=False, parts=3, unsent=2))
        self.assertEqual([self.notes(line) for line in w.view._lines[:2]], [
            ["English did not work. The rest was sent.", "You typed: one"],
            ["VRChat was turned off here. It got 1 of 3 parts.", "You typed: two"]])
        self.assertEqual([line.tag for line in w.view._lines], ["You", "Partly sent", "You", "Not sent"])

    def test_every_language_that_failed_is_told(self):
        w = self.make(**self.THREE)
        second, note, problem = "second", "note", "problem"
        first = ("The first language did not work. Your own words were sent in its place.", problem)
        for number, (news, notes) in enumerate((
            (dict(sent="раз", more=("one", "하나"), language="Russian"), [("one", second), ("하나", second)]),
            (dict(sent="раз", more=("one",), language="Russian", missing=("Korean",)),
             [("one", second), ("Korean did not work. The rest was sent.", problem)]),
            (dict(sent="раз", language="Russian", missing=("English", "Korean")),
             [("English and Korean did not work. The rest was sent.", problem), ("You typed: one", note)]),
            (dict(sent="one", more=("하나",), failed=True), [("하나", second), first]),
            (dict(sent="one", more=("하나",), failed=True, missing=("English",)),
             [("하나", second), first, ("English did not work. The rest was sent.", problem)]),
            (dict(sent="one", failed=True, missing=("English", "Korean")),
             [("Not translated. Your own words were sent.", problem)]),
            # Nothing was sent, so nobody needs to know what else did not work.
            (dict(sent="one", more=("하나",), failed=True, missing=("English",), delivered=False),
             [("하나", second)])), 1):
            w._send_reply("one")
            w.show_reply_news(News(number, "one", **news))
            line = w.view._lines[-1]
            self.assertEqual(list(zip(self.notes(line), (role for _, role in line.notes))), notes)

    def test_words_that_are_there_already_are_not_said_again(self):
        w = self.make(**self.THREE)
        w._send_reply("Hello  there")
        for english, typed in (("Hello there", []), ("Hello, you there", ["You typed: Hello there"])):
            w.show_reply_news(News(1, "Hello  there", "Привет", "Russian", more=(english, "안녕"), meaning="Hi"))
            self.assertEqual(self.notes(w.view._lines[0]), [english, "안녕", *typed, "It means: Hi"])
        w._send_reply("Привет")     # typed in the first language already
        w.show_reply_news(News(2, "Привет", "Привет", more=("Hello", "안녕")))
        self.assertEqual(self.notes(w.view._lines[1]), ["Hello", "안녕"])

    def test_copy_has_every_language(self):
        w = self.make(**self.THREE)
        w._send_reply("Hi\nWhere are you?")
        w.show_reply_news(News(1, "Hi\nWhere are you?", "Привет\nГде ты?", "Russian", missing=("Thai",), parts=2,
                               more=("Hi\nWhere are you?", "안녕"), meaning="Hi. Where are you?"))
        w.view._select(w.view._lines[0])
        self.assertEqual(self.copied(w.view.copy), "Привет\nГде ты?\nHi\nWhere are you?\n안녕")

    def test_news_does_not_move_the_older_lines_that_are_read(self):
        w = self.make(**self.RUSSIAN)
        view = w.view
        self.fill(w, 20)
        w._send_reply("first")
        self.fill(w, 20, start=100)
        w._send_reply("last")
        view.verticalScrollBar().setValue(view.verticalScrollBar().value() - 200)
        pump()
        self.assertFalse(view.following)
        reading = next(line for line in view._lines if view._y(line) >= 0)
        y = view._y(reading)
        for number, text in ((1, "first"), (2, "last")):     # one line above the place, one below it
            for sent, meaning in (("", ""), ("раз два три " * 20, "one two " * 40)):
                w.show_reply_news(News(number, text, sent, "Russian", meaning=meaning))
                pump()
                self.assertAlmostEqual(view._y(reading), y, delta=1)
                self.assertFalse(view.following)
        self.assertIs(w.focusWidget(), w.reply.edit)

    def test_news_after_clear(self):
        w = self.make(**self.RUSSIAN)
        w._send_reply("one")
        w._send_reply("two")
        w.view.clear()
        w.show_reply_news(News(1, "one", "раз", "Russian"))
        self.assertEqual(w.view.lines(), [])
        w.view._undo_clear()
        self.assertEqual([(line.text, line.live) for line in w.view._lines], [("раз", False), ("two", True)])
        w.view.clear()
        w.view._forget_cleared()
        w.show_reply_news(News(2, "two", "два", "Russian"))     # the line is gone and stays away
        self.assertEqual(w.view.lines(), [])

    def test_waiting_ends_only_with_news(self):
        w = self.make(**self.RUSSIAN)
        w._send_reply("one")
        w.view._lines[0].updated -= 2 * ui.STALE
        w.view._settle_stale()
        self.assertTrue(w.view._lines[0].live)

    def test_two_directions_in_one_reply(self):
        w = self.make(400, 700, reply_translate=True, reply_language="ar", reply_second=True)
        w._send_reply("Where are you?")
        w.show_reply_news(News(1, "Where are you?", "أين أنت؟\n(Where are you?)", "Arabic", more=("Where are you?",)))
        line = w.view._lines[0]
        self.assertEqual(line.small[0][0].lineAt(0).x(), 0)              # English under Arabic begins on the left
        self.assertEqual(line.text, "أين أنت؟\u2028(Where are you?)")     # what is copied has no hidden marks
        layout = line.layout
        self.assertEqual(layout.lineCount(), 2)
        for index in range(2):
            self.assertGreaterEqual(layout.lineAt(index).x(), 0)
        # The brackets stay outside of the words, also under Arabic.
        row = layout.lineAt(1)
        start = layout.text().index("(")
        places = [row.cursorToX(start + offset) for offset in range(len("(Where"))]
        places = [place[0] if isinstance(place, tuple) else place for place in places]
        self.assertEqual(places, sorted(places))

    def test_long_replies_fit_at_every_width_and_size(self):
        words = "Всем привет! Я глухой, поэтому читаю ваши слова с помощью программы. " * 8
        for width in (400, 900):
            for size in (14, 26, 72):
                w = self.make(width, 600, font_size=size, **self.RUSSIAN)
                w._send_reply("hello " * 80 + "x" * 200)
                w.show_reply_news(News(1, "hello " * 80 + "x" * 200, words, "Russian", parts=5, meaning="hi " * 200,
                                       more=("How are you? " * 30 + "x" * 200, "여러분의 말을 글로 읽어요. " * 20)))
                w.show_caption(caption(1, "Next."))
                self.assertEqual(len(w.view._lines[0].small), 5)
                self.assert_rows_fit(w.view)


class ReplyLanguages(WindowCase):
    def test_the_first_time_opens_the_list(self):
        w = self.make()
        self.assertEqual(w.reply.language.accessibleName(), "Translate: off")
        self.click(w.reply.language)
        page, picker = w.replies_page, w.reply_language_pages["reply_language"]
        self.assertIs(w.pages.currentWidget(), page)
        self.assertEqual([row.isEnabled() for row in (page.on, page.first, page.second_on, page.second)],
                         [True, False, False, False])
        self.click(page.on)
        self.assertIs(w.pages.currentWidget(), picker)
        self.assertFalse(any(row.isChecked() for row in picker.rows.values()))
        QTest.keyClick(w, Qt.Key.Key_Escape)            # nothing chosen: it is still off, and says so
        self.assertIs(w.pages.currentWidget(), page)
        self.assertFalse(page.on.isChecked())
        self.assertFalse(w.settings.replies_translated())
        self.click(page.on)
        self.click(picker.rows["en"])
        self.assertIs(w.pages.currentWidget(), page)
        self.assertTrue(page.on.isChecked())
        self.assertEqual((w.settings.reply_translate, w.settings.reply_language), (True, "en"))
        self.click(page.first)
        self.assertTrue(picker.rows["en"].isChecked())
        picker.search.setText("russ")
        self.click(picker.rows["ru"])
        self.assertEqual(page.first.note, "Russian")
        page.back.emit()
        self.assertIs(w.pages.currentWidget(), w._main)
        self.assertEqual(w.reply.language.accessibleName(), "To Russian")
        self.click(w.reply.language)
        self.click(page.on)                             # off and on again: the language is still known
        self.assertEqual(w.reply.language.text(), "Translate: off")
        self.click(page.on)
        self.assertIs(w.pages.currentWidget(), page)
        self.assertTrue(w.settings.replies_translated())

    def test_second_language(self):
        w = self.make(reply_translate=True, reply_language="ru")
        page = w.replies_page
        self.click(w.reply.language)
        self.assertIn("brackets", page.second_on.note)
        self.click(page.second_on)
        self.assertEqual(w.reply.language.accessibleName(), "To Russian + English")
        self.assertEqual(w.reply.language.text().split("\n"), ["To Russian", "+ English"])
        self.click(page.second)
        self.click(w.reply_language_pages["reply_second_language"].rows["ru"])
        self.assertEqual(w.settings.reply_second_language, "ru")
        self.assertIn("once", page.second.note)         # the same language twice makes no sense
        self.assertEqual(w.reply.language.accessibleName(), "To Russian")
        self.assertEqual(w.settings.reply_language, "ru")

    def test_third_language(self):
        w = self.make(reply_translate=True, reply_language="ru")
        page, picker = w.replies_page, w.reply_language_pages["reply_third_language"]
        self.click(w.reply.language)
        self.assertEqual([row.isEnabled() for row in (page.third_on, page.third)], [False, False])
        self.assertIn("First turn on the second", page.third_on.note)
        self.click(page.second_on)
        self.assertIn("45 letters", page.third_on.note)
        self.click(page.third_on)
        self.assertIs(w.pages.currentWidget(), picker)
        QTest.keyClick(w, Qt.Key.Key_Escape)            # nothing chosen: it is still off, and says so
        self.assertIs(w.pages.currentWidget(), page)
        self.assertEqual((page.third_on.isChecked(), page.third.note), (False, "Not chosen yet"))
        self.assertEqual(w.settings.reply_languages(), ["ru", "en"])
        self.click(page.third_on)
        picker.search.setText("kor")
        self.click(picker.rows["ko"])
        self.assertTrue(page.third_on.isChecked())
        self.assertEqual(w.settings.reply_languages(), ["ru", "en", "ko"])
        self.assertEqual(w.reply.language.accessibleName(), "To Russian + English + Korean")
        self.assertEqual(w.reply.language.text(), "To Russian\n+ English + Korean")
        self.assertEqual(w.settings_page.replies.note, "To Russian + English + Korean")
        self.click(page.third)
        self.assertTrue(picker.rows["ko"].isChecked())
        self.click(picker.rows["en"])
        self.assertEqual(page.third.note, "English. You chose this language above too, so it is shown once.")
        self.assertEqual(w.reply.language.accessibleName(), "To Russian + English")
        self.click(page.second_on)                      # the third one needs the second one
        self.assertEqual([row.isEnabled() for row in (page.second, page.third_on, page.third)], [False] * 3)
        self.assertEqual((page.second.note, page.third.note), ("English", "English"))
        self.assertEqual(w.settings.reply_languages(), ["ru"])

    def test_languages_that_vrchat_shows_badly_have_a_note(self):
        note = "VRChat may not show this language well."
        self.assertEqual({ui.CAPTION_LANGUAGES[code] for code in ui.ARABIC_LETTERS}, {
            "Arabic", "Persian", "Urdu", "Uyghur", "Sindhi", "Pashto", "Central Kurdish", "Arabic Kazakh"})
        w = self.make(reply_translate=True, reply_language="ar", reply_second=True, reply_third=True,
                      reply_third_language="fa")
        for page in w.reply_language_pages.values():
            self.assertEqual({code for code, row in page.rows.items() if row.note == note}, ui.ARABIC_LETTERS)
        for page in w.caption_language_pages.values():  # this window shows them well
            self.assertNotIn(note, [row.note for row in page.rows.values()])
        page = w.replies_page
        self.assertEqual([row.note for row in (page.first, page.second, page.third)],
                         [f"Arabic. {note}", "English", f"Persian. {note}"])
        w._change("reply_third_language", "ar")
        self.assertEqual(page.third.note, f"Arabic. {note} You chose this language above too, so it is shown once.")

    def test_from_settings_and_back(self):
        w = self.make(reply_translate=True, reply_language="ru")
        w.open_settings()
        row = w.settings_page.replies
        self.assertEqual(row.note, "To Russian")
        row.click()
        self.assertIs(w.pages.currentWidget(), w.replies_page)
        w.replies_page.on.click()
        w.replies_page.back.emit()
        self.assertIs(w.pages.currentWidget(), w.settings_page)
        self.assertEqual(row.note, "Off")
        w.settings_page.switches["vrchat"].click()
        self.assertFalse(row.isEnabled())

    def test_typing_goes_on_after_the_page(self):
        w = self.make()
        w.reply.edit.setFocus()
        QTest.keyClicks(w.reply.edit, "Hel")
        self.click(w.reply.language)
        self.click(w.replies_page.on)
        picker = w.reply_language_pages["reply_language"]
        self.click(picker.search)
        QTest.keyClicks(picker.search, "germ")
        self.click(picker.rows["de"])
        QTest.keyClick(w, Qt.Key.Key_Escape)
        self.assertIs(w.focusWidget(), w.reply.edit)
        QTest.keyClicks(w.focusWidget(), "lo")
        self.assertEqual(w.reply.edit.toPlainText(), "Hello")

    def test_the_counter_counts_before_translation(self):
        w = self.make(reply_translate=True, reply_language="ru")
        w.reply.edit.setPlainText("a" * 20)
        self.assertEqual(w.reply.counter.text().split("\n"), ["20 / 144", "before translation"])
        w.reply.edit.setPlainText("a" * 200)
        self.assertIn("May be split", w.reply.counter.text())
        w.reply.edit.setPlainText("a" * (ui.REPLY_LIMIT + 1))
        self.assertIn("Too long", w.reply.counter.text())
        self.assertFalse(w.reply.button.isEnabled())
        w._change("reply_translate", False)
        w.reply.edit.setPlainText("a")
        self.assertEqual(w.reply.counter.text(), "1 / 144")

    def test_the_counter_is_the_room_for_one_language(self):
        w = self.make(reply_translate=True, reply_language="ru", reply_second=True, reply_third_language="ko")
        for third, room in ((False, 70), (True, 46)):
            w._change("reply_third", third)
            languages = len(w.settings.reply_languages())
            self.assertLessEqual(languages * room + 3 * (languages - 1), 144)     # "\n(" and ")" for each other one
            for length in (room, room + 1):
                w.reply.edit.setPlainText("a" * length)
                notes = re.split(r"\n|  ·  ", w.reply.counter.text())
                self.assertEqual(notes[:2], [f"{length} / {room}", "before translation"])
                self.assertEqual(notes[2:], ["May be split"] * (length > room))

    def test_nothing_is_cut_off_or_covered_at_any_width(self):
        longest = sorted(ui.CAPTION_LANGUAGES, key=lambda code: len(ui.CAPTION_LANGUAGES[code]))[-3:]
        for codes in ((), ("ru", "en"), longest[1:], ("ru", "en", "ko"), longest):
            w = self.make(reply_translate=bool(codes), reply_second=len(codes) > 1, reply_third=len(codes) > 2,
                          **dict(zip(("reply_language", "reply_second_language", "reply_third_language"), codes)))
            self.assertEqual(len(w.settings.reply_languages()), len(codes))
            bar = w.reply
            for text in ("", "Hello! " * 25):
                bar.edit.setPlainText(text)
                for width in range(400, 1100, 25):
                    w.resize(width, 440)
                    pump()
                    names = [ui.CAPTION_LANGUAGES[code] for code in codes]
                    whole = f"To {' + '.join(names)}" if names else "Translate: off"
                    self.assertEqual(bar.language.accessibleName(), whole)
                    if bar.language.text() != whole.replace(" + ", "\n+ ", 1):
                        self.assertEqual((bar.language.text(), codes), (f"To {names[0]}\n+ 2 languages", longest))
                    parts = (bar.language, bar._words, bar.counter, bar.button)
                    for part in parts:
                        self.assertGreaterEqual(part.width(), 1 if part is bar._words else part.sizeHint().width(), width)
                        self.assertTrue(bar.rect().contains(part.geometry()), (width, part.accessibleName()))
                        for other in parts:
                            self.assertTrue(part is other or not part.geometry().intersects(other.geometry()), width)
                    self.assertGreaterEqual(bar.phrases.width(), bar.phrases.sizeHint().width())
                    self.assertFalse(bar.phrases.geometry().intersects(bar.edit.geometry()))
                    self.assertGreaterEqual(bar.edit.width(), 230 if width < 500 else 290)
                    self.assertGreaterEqual(bar.geometry().bottom(), w.height() - 1)
                    self.assertLessEqual(bar.geometry().bottom(), w.height())


class Updates(WindowCase):
    settle = 0   # the pause for new buttons has its own test

    @staticmethod
    def click(widget: QWidget) -> None:
        pump()
        WindowCase.click(widget)

    @staticmethod
    def news(state: str, **more) -> SimpleNamespace:
        values = {"version": "1.4.0-dev", "notes": "", "size": 66_000_000, "percent": 0, "message": "", "asked": False}
        return SimpleNamespace(state=state, **values | more)

    def make(self, *args, **settings):
        with mock.patch.object(ui.UpdatePanel, "SETTLE", self.settle):
            window = super().make(*args, **settings)
        window.wanted = []
        for name in ("update_check", "update_wanted", "update_cancelled", "restart_wanted"):
            getattr(window, name).connect(lambda name=name: window.wanted.append(name))
        return window

    @staticmethod
    def shown(panel) -> list[str]:
        return [name for name, button in panel.buttons.items() if not button.isHidden()]

    def test_the_whole_way_to_a_new_version(self):
        w = self.make()
        bar = w.update_bar
        self.assertFalse(bar.isVisible())
        w.reply.edit.setFocus()
        w.show_update(self.news("available", notes="One\nTwo"))
        self.assertTrue(bar.isVisible())
        self.assertEqual(bar.words.text(), "New version 1.4.0-dev is available.")
        self.assertEqual(self.shown(bar), ["update", "ignore", "notes"])
        self.click(bar.buttons["update"])
        self.assertEqual(w.wanted, ["update_wanted"])
        self.assertEqual(self.shown(bar), ["cancel"])     # at once, before the first news
        w.show_update(self.news("downloading", percent=45))
        self.assertIn("45%", bar.words.text())
        self.assertEqual((bar.progress.value(), bar.progress.isVisible()), (45, True))
        w.show_update(self.news("downloading", percent=100, message="Unpacking the new version…"))
        self.assertEqual(bar.words.text(), "Unpacking the new version…")
        self.click(bar.buttons["cancel"])
        self.assertEqual(w.wanted[-1], "update_cancelled")
        w.show_update(self.news("downloading", percent=46))     # was already on its way from the other thread
        self.assertEqual(self.shown(bar), ["update", "ignore", "notes"])
        self.click(bar.buttons["update"])
        w.show_update(self.news("ready"))
        self.assertIn("Press Restart now: Voice Captions closes and opens again", bar.words.text())
        self.assertEqual(self.shown(bar), ["restart", "later"])
        self.click(bar.buttons["restart"])
        self.assertEqual(w.wanted[-1], "restart_wanted")
        self.assertIs(w.focusWidget(), w.reply.edit)      # nothing took the cursor out of the reply box

    def test_a_new_button_does_nothing_for_a_moment(self):
        """A click for "Cancel" can be on its way when "Restart now" comes to its place."""
        self.settle = 150
        for width in (400, 500, 700, 900):
            for where in ("bar", "notes", "settings"):
                with self.subTest(width=width, where=where):
                    w = self.make(width, 700)
                    w.show_update(self.news("available"))
                    page, panel = {"bar": (w._main, w.update_bar), "notes": (w.notes_page, w.notes_page.panel),
                                   "settings": (w.settings_page, w.settings_page.update_panel)}[where]
                    w.pages.setCurrentWidget(page)
                    pump()
                    if where == "settings":
                        w._show_update_panel()
                    self.click(panel.buttons["update"])
                    for state in ("downloading", "ready"):
                        w.show_update(self.news(state))
                        for name in set(self.shown(panel)) - {"notes"}:
                            self.assertTrue(panel.buttons[name].isVisible())
                            self.click(panel.buttons[name])
                        self.assertEqual(w.wanted, ["update_wanted"], state)
                        pump(0.16)
                    self.click(panel.buttons["restart"])
                    self.assertEqual(w.wanted, ["update_wanted", "restart_wanted"])

    def test_later_hides_the_bar_but_settings_keep_the_button(self):
        w = self.make()
        w.show_update(self.news("ready"))
        self.click(w.update_bar.buttons["later"])
        self.assertFalse(w.update_bar.isVisible())
        w.show_update(self.news("ready"))
        self.assertFalse(w.update_bar.isVisible())
        w.open_settings()
        panel = w.settings_page.update_panel
        self.assertIn("restart", self.shown(panel))
        panel.buttons["restart"].click()
        self.assertEqual(w.wanted, ["restart_wanted"])

    def test_an_ignored_version_stays_away_until_it_is_wanted(self):
        w = self.make()
        w.show_update(self.news("available"))
        self.click(w.update_bar.buttons["ignore"])
        self.assertEqual(w.settings.ignored_update, "1.4.0-dev")
        self.assertIs(w.changes[-1], w.settings)
        self.assertFalse(w.update_bar.isVisible())
        w.show_update(self.news("available"))
        self.assertFalse(w.update_bar.isVisible())
        panel = w.settings_page.update_panel
        self.assertEqual(self.shown(panel), ["update", "notes"])
        self.assertEqual(panel.buttons["update"].text(), "Update to 1.4.0-dev")
        panel.buttons["notes"].click()
        self.assertEqual(self.shown(w.notes_page.panel), ["update"])
        w.show_update(self.news("available", version="1.5.0-dev"))     # a newer one is a new question
        self.assertTrue(w.update_bar.isHidden() is False)
        panel.buttons["update"].click()
        self.assertEqual(w.settings.ignored_update, "")
        self.assertEqual(w.wanted, ["update_wanted"])
        self.assertEqual(self.shown(w.update_bar), ["cancel"])

    def test_an_error_stays_until_it_is_closed_and_can_be_tried_again(self):
        w = self.make()
        w.show_update(self.news("available"))
        self.click(w.update_bar.buttons["update"])
        w.show_update(self.news("error", version="", message="The download stopped."))
        bar = w.update_bar
        self.assertEqual((bar.words.text(), self.shown(bar)), ("The download stopped.", ["update", "close"]))
        self.assertEqual((bar.buttons["update"].text(), bar.buttons["update"].accessibleName()), ("Try again",) * 2)
        self.assertTrue(bar.icon.isVisible())
        self.assertIn("update", self.shown(w.settings_page.update_panel))
        self.click(bar.buttons["update"])
        self.assertEqual(w.wanted, ["update_wanted"] * 2)
        self.assertEqual((bar.words.text(), self.shown(bar)), ("Downloading 1.4.0-dev: 0%", ["cancel"]))
        w.show_update(self.news("error", version="", message="The download stopped."))
        self.click(bar.buttons["close"])
        self.assertFalse(w.update_bar.isVisible())
        panel = w.settings_page.update_panel
        self.assertEqual(panel.words.text(), "New version 1.4.0-dev is available.")
        self.assertEqual(self.shown(panel), ["update", "notes"])
        self.assertTrue(panel.icon.isHidden())

    def test_check_now_always_answers(self):
        for state, words in (("none", "You have the newest version."), ("error", "No connection.")):
            w = self.make(400, 500)
            w.open_settings()
            page = w.settings_page
            w._show_update_panel()
            page.area.ensureWidgetVisible(page.check_now)
            pump()
            place = page.check_now.mapTo(w, QPoint())
            page.check_now.click()
            self.assertEqual(w.wanted, ["update_check"])
            self.assertEqual(page.update_panel.words.text(), "Looking for a new version.")
            w.show_update(self.news("checking", version="", asked=True))
            w.show_update(self.news(state, version="", message="No connection.", asked=True))
            pump(0.05)
            self.assertEqual(page.update_panel.words.text(), words)
            self.assertFalse(page.update_panel.words.visibleRegion().isEmpty())
            self.assertLessEqual(page.check_now.mapTo(w, QPoint()).y(), place.y())
            page.back.emit()
            self.assertFalse(w.update_bar.isVisible())   # it was read there
            page.check_now.click()
            w.show_update(self.news(state, version="", message="No connection.", asked=True))
            where = "" if state == "none" else " You can try again in Settings: press Check now."
            self.assertEqual((w.update_bar.isVisible(), w.update_bar.words.text()), (True, words + where))
            self.click(w.update_bar.buttons["close"])
            self.assertFalse(w.update_bar.isVisible())

    def test_an_error_that_was_read_in_settings_keeps_the_offer(self):
        w = self.make()
        w.show_update(self.news("available"))
        w.open_settings()
        w.settings_page.check_now.click()
        w.show_update(self.news("error", message="No connection.", asked=True))
        panel = w.settings_page.update_panel
        self.assertEqual((panel.words.text(), self.shown(panel)), ("No connection.", ["update", "notes"]))
        w.settings_page.back.emit()
        pump()
        self.assertEqual((w.update_bar.isVisible(), w.update_bar.words.text()),
                         (True, "New version 1.4.0-dev is available."))
        self.assertEqual(self.shown(w.update_bar), ["update", "ignore", "notes"])

    def test_check_now_also_finds_an_ignored_version(self):
        w = self.make(ignored_update="1.4.0-dev")
        w.open_settings()
        w.settings_page.check_now.click()
        w.settings_page.back.emit()     # the answer comes later, and the person waits for it
        w.show_update(self.news("available", asked=True))
        self.assertTrue(w.update_bar.isVisible())
        self.click(w.update_bar.buttons["ignore"])
        self.assertFalse(w.update_bar.isVisible())
        w.show_update(self.news("available"))
        self.assertFalse(w.update_bar.isVisible())

    def test_the_keyboard_stays_at_the_update(self):
        w = self.make()
        bar = w.update_bar
        w.show_update(self.news("available"))
        for before, after in (("update", "cancel"), ("cancel", "update")):
            bar.buttons[before].setFocus()
            QTest.keyClick(bar.buttons[before], Qt.Key.Key_Space)
            pump(0.02)
            self.assertIs(w.focusWidget(), bar.buttons[after])
        bar.buttons["ignore"].setFocus()
        QTest.keyClick(bar.buttons["ignore"], Qt.Key.Key_Space)
        self.assertIs(w.focusWidget(), w.reply.edit)

    def test_the_note_about_an_update_that_failed_shows_after_the_start(self):
        for settings_open in (False, True):
            w = self.make()
            if settings_open:
                w.open_settings()
                pump()
            place = w.settings_page.area.verticalScrollBar().value()
            w.show_update(self.news("error", message="The update did not work. Your old version is back.", asked=True))
            pump()
            self.assertEqual(w.settings_page.area.verticalScrollBar().value(), place)   # not the answer to a button
            w.settings_page.back.emit()
            self.assertTrue(w.update_bar.isVisible())
            self.assertIn("old version is back", w.update_bar.words.text())
            self.click(w.update_bar.buttons["close"])
            self.assertFalse(w.update_bar.isVisible())
            self.assertEqual(self.shown(w.settings_page.update_panel), [])

    def test_a_very_low_window_covers_nothing(self):
        w = self.make(400, 440, reply_translate=True, reply_language="ru")
        w.set_status("translation", "ready", "")
        w.set_status("audio", "error", "VRChat did not get your message. Open VRChat, then turn on OSC: Action Menu.")
        w.reply.edit.setPlainText("long words " * 30)
        w.show_update(self.news("ready"))
        pump(0.02)
        parts = [w.status, w.banner, w.view, w.reply]
        for above, below in zip(parts, parts[1:]):
            self.assertGreaterEqual(below.geometry().top(), above.geometry().bottom())
        self.assertGreaterEqual(w.reply.height(), w.reply.sizeHint().height())
        self.assertLessEqual(w.reply.geometry().bottom(), w.height())

    def test_a_low_window_can_close_everything_too(self):
        w = self.make(400, 440)
        for news, button in ((self.news("ready"), "later"), (self.news("error", message="No space."), "close")):
            w.show_update(news)
            pump()
            self.click(w.update_bar.more)
            self.click(w.notes_page.panel.buttons[button])
            self.assertIs(w.pages.currentWidget(), w._main)
            self.assertFalse(w.update_bar.isVisible())
        w = self.make(400, 440)
        w.show_update(self.news("error", message="Your old version is back.", asked=True))     # no version to take
        w._open_over(w.notes_page)
        self.assertEqual(self.shown(w.notes_page.panel), ["close"])
        self.assertFalse(w.notes_page.notes.isVisible())

    def test_the_real_status_fits(self):
        from voicecaptions.updater import UpdateStatus
        w = self.make()
        w.show_update(UpdateStatus("available", "1.4.0-dev", "New.", 1))
        self.assertEqual(self.shown(w.update_bar), ["update", "ignore", "notes"])

    def test_a_check_that_nobody_asked_for_is_quiet(self):
        w = self.make()
        for state in ("checking", "none", "error"):
            w.show_update(self.news(state, version="", message="No connection."))
            self.assertFalse(w.update_bar.isVisible())
            self.assertTrue(w.settings_page.update_panel.isHidden())
        w.show_update(self.news("available"))
        w.show_update(self.news("checking"))
        w.show_update(self.news("error", message="No connection."))
        self.assertEqual(self.shown(w.update_bar), ["update", "ignore", "notes"])     # the offer is still good

    def test_what_is_new(self):
        w = self.make(400, 700)
        text = "<b>Faster</b>\n\n- \x07A very long line " + "word " * 60 + "\n" + "- one more\n" * 40
        w.show_update(self.news("available", notes=text))
        self.click(w.update_bar.buttons["notes"])
        page = w.notes_page
        self.assertIs(w.pages.currentWidget(), page)
        self.assertEqual(page.version.text(), "Version 1.4.0-dev (66 MB to download)")
        self.assertTrue(page.notes.text().startswith("<b>Faster</b>\n\n- A very long line"))
        self.assertEqual(page.notes.textFormat(), Qt.TextFormat.PlainText)
        self.assertGreaterEqual(page.notes.height(), page.notes.heightForWidth(page.notes.width()))
        self.assertLessEqual(page.content.width(), page.area.viewport().width())
        QTest.keyClick(w, Qt.Key.Key_Escape)
        self.assertIs(w.pages.currentWidget(), w._main)
        w.open_settings()
        w.settings_page.update_panel.buttons["notes"].click()
        page.back.emit()
        self.assertIs(w.pages.currentWidget(), w.settings_page)
        w.settings_page.update_panel.buttons["notes"].click()
        page.panel.buttons["ignore"].click()                # the question is answered: back to where it came from
        self.assertIs(w.pages.currentWidget(), w.settings_page)

    def test_a_very_long_word_in_the_notes_stays_inside(self):
        w = self.make(400, 700)
        word = "0123456789abcdef" * 4
        w.show_update(self.news("available", notes=f"New: {word}\n\n- fine"))
        self.click(w.update_bar.buttons["notes"])
        page = w.notes_page
        self.assertLessEqual(page.content.width(), page.area.viewport().width())
        self.assertEqual(page.notes.text().replace("\u200b", ""), f"New: {word}\n\n- fine")
        words = page.notes.fontMetrics().boundingRect(page.notes.contentsRect().adjusted(16, 0, -16, 0),
                                                      Qt.TextFlag.TextWordWrap, page.notes.text())
        self.assertLessEqual(words.width(), page.notes.width() - 32)
        self.assertGreaterEqual(page.notes.height(), words.height())

    def test_the_bar_covers_no_captions_and_fits(self):
        for width, height in ((400, 440), (400, 700), (560, 600), (900, 600)):
            w = self.make(width, height)
            self.fill(w, 10)
            for news in (self.news("available", version="10.20.30-dev"), self.news("downloading", percent=100),
                         self.news("ready"), self.news("error", message="This folder cannot be changed. " * 3)):
                w.show_update(news)
                pump()
                bar, view = w.update_bar, w.view
                self.assertTrue(bar.isVisible(), (width, height, news.state))
                self.assertFalse(bar.geometry().intersects(view.geometry()))
                self.assertGreaterEqual(view.height(), 100)
                self.assertLessEqual(w.reply.geometry().bottom(), w.height())
                self.assertEqual(view.verticalScrollBar().value(), view.verticalScrollBar().maximum())
                if not bar.small:
                    self.assertGreaterEqual(bar.words.height(), bar.words.heightForWidth(bar.words.width()),
                                            (width, height, news.state))
                else:                                       # a low window: one button opens a page with everything
                    self.assertEqual(height, 440)
                    self.click(bar.more)
                    self.assertIs(w.pages.currentWidget(), w.notes_page)
                    self.assertEqual(w.notes_page.panel.words.text(), bar.words.text())
                    self.assertLessEqual(set(bar._names) - {"notes"}, set(self.shown(w.notes_page.panel)))
                    w.notes_page.back.emit()
                for button in bar.findChildren(QAbstractButton):
                    if button.isVisible():
                        self.assertGreaterEqual(button.width(), button.sizeHint().width())

    def test_warnings_come_before_an_update_in_a_very_low_window(self):
        w = self.make(400, 440, caption_language="ko", reply_translate=True, reply_language="ru")
        w.set_status("translation", "missing", "")
        w.show_update(self.news("available"))
        pump()
        self.assertFalse(w.update_bar.isVisible())
        self.assertGreaterEqual(w.view.height(), 80)
        self.assertEqual(self.shown(w.settings_page.update_panel), ["update", "notes"])
        w.set_status("translation", "ready", "")
        pump()
        self.assertTrue(w.update_bar.isVisible())

    def test_bars_do_not_move_the_older_lines_that_are_read(self):
        w = self.make()
        self.fill(w, 40)
        view = w.view
        view.verticalScrollBar().setValue(view.verticalScrollBar().value() - 300)
        pump()
        reading = next(line for line in view._lines if view._y(line) >= 100)

        def place() -> float:
            pump()
            return view.viewport().mapTo(w, QPoint()).y() + view._y(reading)
        before = place()
        w.show_update(self.news("available"))
        self.assertAlmostEqual(place(), before, delta=1)
        w.set_status("audio", "error", "The sound stopped.")
        self.assertAlmostEqual(place(), before, delta=1)
        w._update_pressed("ignore")
        self.ready(w)
        self.assertAlmostEqual(place(), before, delta=1)
        self.assertFalse(view.following)


class SettingsPages(WindowCase):
    def test_live_translation_is_dimmed_when_it_does_nothing(self):
        for language, live, words in (("fr", True, "graphics card"), ("en", True, "Not needed"),
                                      ("km", True, "too slow"), ("fr", False, "First turn on")):
            with self.subTest(language, live=live):
                w = self.make(caption_language=language, live=live)
                row = w.settings_page.switches["live_translate"]
                self.assertEqual(row.isEnabled(), words == "graphics card")
                self.assertIn(words, row.note)
        w = self.make(caption_language="fr")
        w.settings_page.switches["live_translate"].click()
        self.assertTrue(w.settings.live_translate)

    def test_every_switch_changes_its_setting_at_once(self):
        w = self.make()
        w.open_settings()
        for name, row in w.settings_page.switches.items():
            if name in ("live_translate", "speak_send", "vrchat_live", "vrchat_second"):
                continue   # dimmed now, see the tests for them
            before = getattr(w.settings, name)
            count = len(w.changes)
            row.click()
            self.assertEqual(getattr(w.settings, name), not before, name)
            self.assertEqual(len(w.changes), count + 1, name)
            self.assertIs(w.changes[-1], w.settings)
            # English and English says nothing new, so this one also asks for the language.
            asks = name == "caption_second"
            self.assertIs(w.pages.currentWidget(), w.caption_language_pages["caption_second_language"] if asks else
                          w.settings_page, name)
            w.pages.setCurrentWidget(w.settings_page)
            row.click()
            self.assertEqual(getattr(w.settings, name), before, name)
            self.assertIs(w.pages.currentWidget(), w.settings_page, name)
        self.assertEqual(set(w.settings_page.switches), {"voice", "voice_slow", "vr_panel", "caption_second", "live", "safe_graphics", "on_top", "show_language", "vrchat", "vrchat_captions",
            "vrchat_live", "vrchat_second", "vrchat_sounds", "sounds", "xs_sounds", "xs_captions", "xs_trouble", "live_translate", "check_updates",
            "captions", "speak", "speak_send", "retry_unclear"})

    def test_second_caption_language(self):
        w = self.make()
        w.open_settings()
        page, picker = w.settings_page, w.caption_language_pages["caption_second_language"]
        self.assertFalse(page.switches["caption_second"].isChecked())
        self.assertFalse(page.second.isEnabled())
        page.switches["caption_second"].click()
        self.assertIs(w.pages.currentWidget(), picker)
        QTest.keyClick(w, Qt.Key.Key_Escape)            # the same language twice makes no sense, and the row says so
        self.assertIs(w.pages.currentWidget(), page)
        self.assertEqual(page.second.note, "English. You chose this language above too, so it is shown once.")
        self.assertEqual(w.settings.caption_languages(), ["en"])
        page.second.click()
        self.assertTrue(picker.rows["en"].isChecked())
        self.click(picker.rows["ko"])
        self.assertIs(w.pages.currentWidget(), page)
        self.assertEqual((page.second.note, page.caption_language.note), ("Korean", "English"))
        self.assertEqual(w.settings.caption_languages(), ["en", "ko"])
        for name, code in (("caption_language", "fr"), ("caption_second_language", "en")):
            w._change(name, code)
        for _ in range(2):                              # French and English: off and on asks nothing
            page.switches["caption_second"].click()
            self.assertIs(w.pages.currentWidget(), page)
        self.assertEqual(w.settings.caption_languages(), ["fr", "en"])

    def test_the_warning_names_the_languages_that_are_sent(self):
        note = "VRChat may not show this language well."
        out = "is left out when it comes late or when people talk fast."
        english = "If translation fails, English stays out of the chatbox."
        w = self.make(source="app:VRChat.exe")
        for first, second, words in (
                ("en", "", ""), ("fr", "", f" Sends French. {english}"), ("ar", "", f" Sends Arabic. {note} {english}"),
                ("fr", "en", f" Sends French and English. English {out}"),
                ("fr", "ko", f" Sends French and Korean. Korean {out} {english}"),
                ("en", "ur", f" Sends English and Urdu. Urdu: {note} Urdu {out}")):
            for name, value in (("caption_language", first), ("caption_second", bool(second)),
                                ("caption_second_language", second or "ko")):
                w._change(name, value)
            self.assertEqual(w.settings_page.switches["vrchat_captions"].note,
                             f"Everyone near you can read this.{words}")

    def test_every_row_shows_all_its_words(self):
        w = self.make(400, 600, caption_language="ar", caption_second=True, caption_second_language="ar",
                      reply_translate=True, reply_language="ur", reply_second=True, reply_second_language="ur",
                      reply_third=True, reply_third_language="ur")
        for page in (w.settings_page, w.replies_page, *w.reply_language_pages.values(),
                     *w.caption_language_pages.values()):
            w.pages.setCurrentWidget(page)
            for width in (400, 900, 400):
                w.resize(width, 600)
                pump(0.05)
                self.assertLessEqual(page.content.width(), page.area.viewport().width())
                # As high as its words need at this width, or there is empty room at the end after a resize.
                self.assertEqual(page.content.height(), max(page.column.heightForWidth(page.content.width()),
                                                            page.area.viewport().height()), (width, page))
                for row in page.content.findChildren(ui.Row):
                    if row.isVisible():
                        self.assertGreaterEqual(row.height(), row.heightForWidth(row.width()), (width, row.title))

    def test_the_words_are_in_the_middle_of_their_row(self):
        w = self.make(400, 600, reply_translate=True, reply_language="ru")
        w._pick_reply_language("reply_language")    # the row of the chosen language has a frame, this one has none
        pump(0.05)
        row = w.reply_language_pages["reply_language"].rows["ar"]
        image = row.grab().toImage()
        drawn = [y for y in range(image.height()) if any(image.pixelColor(x, y).lightness() > 120
                                                         for x in range(sum(row._sides()), image.width() - 20))]
        self.assertAlmostEqual(drawn[0], image.height() - 1 - drawn[-1], delta=6 * image.devicePixelRatio())

    def test_sound_categories(self):
        w = self.make(sounds_off=["dog"])
        self.assertFalse(w.settings_page.categories["dog"].isChecked())
        w.settings_page.categories["burp"].click()
        self.assertEqual(w.settings.sounds_off, ["burp", "dog"])
        w.settings_page.categories["dog"].click()
        self.assertEqual(w.settings.sounds_off, ["burp"])

    def test_model(self):
        w = self.make()
        w.settings_page.models["fast"].click()
        self.assertEqual(w.settings.model, "fast")
        w.settings_page.models["fast"].click()  # again: stays chosen, no second signal
        self.assertEqual(len(w.changes), 1)
        self.assertEqual([row.isChecked() for row in w.settings_page.models.values()], [False, True])

    def test_pc_info_for_a_report(self):
        w = self.make()
        w.set_status("pc", "ok", "Voice Captions 1.1\nGraphics card: X")
        w.set_status("engine", "ok", "Speech AI: Fast")
        for number, delay in enumerate((0.4, 0.6, 3.0)):
            w.show_caption(Caption(number, "secret words", "German", True, 100.0, 2.0, delay))
        info = "Voice Captions 1.1\nGraphics card: X\nSpeech AI: Fast\nUsual delay: 0.6 seconds"
        self.assertEqual(self.copied(w.settings_page.copy_pc), info)
        self.assertEqual(w.settings_page.copy_pc.text(), "Copied")
        for speech in ("0.52", "0.42"):                             # the newest numbers count
            times = f"Usual times: speech {speech} s, translation 0.11 s. Second language missing in 3 of 120 lines."
            w.set_status("times", "ok", times)
        self.assertEqual(self.copied(w.settings_page.copy_pc), f"{info}\n{times}")
        self.assertEqual(w.status.words.text(), "Starting")         # it is no news for the main page
        self.assertEqual(w.banner.text(), "")

    def test_text_size(self):
        w = self.make(font_size=26)
        w.show_caption(caption(1, "Hi"))
        height = w.view._lines[0].height
        w.open_settings()
        pump()
        size = w.settings_page.text_size
        place = size.plus.mapTo(w, QPoint(0, 0))
        for _ in range(5):
            self.click(size.plus)
        self.assertEqual(w.settings.font_size, 36)
        self.assertEqual(size.plus.mapTo(w, QPoint(0, 0)), place)  # the button stays under the pointer
        self.assertGreater(w.view._lines[0].height, height)
        for _ in range(40):
            size.plus.click()
        self.assertEqual(w.settings.font_size, 72)
        self.assertFalse(size.plus.isEnabled())

    def test_language_page(self):
        w = self.make()
        w._open_languages()
        page = w.language_page
        titles = [row.title for row in page.rows.values()]
        self.assertEqual(titles, ["Auto", "Arabic", "English", "French", "German", "Japanese", "Russian"])
        page.search.setText("germ")
        self.assertEqual([r.title for r in page.rows.values() if r.isVisible()], ["German"])
        page.search.setText("zzz")
        self.assertTrue(page._none.isVisible())
        page.search.setText("")
        self.click(page.rows["de"])
        self.assertEqual(w.settings.language, "de")
        self.assertIs(w.pages.currentWidget(), w.settings_page)
        self.assertEqual(w.settings_page.language.note, "German")

    def test_source_page(self):
        found = list(SOURCES)
        w = self.make(list_sources=lambda: found)
        w._open_sources()
        self.assertEqual(set(w.source_page.rows), {s.id for s in SOURCES})
        found.append(Source("app:chrome.exe", "Google Chrome", "app"))
        self.click(w.source_page.refresh_button)
        w.source_page.rows["app:chrome.exe"].click()
        self.assertEqual(w.settings.source, "app:chrome.exe")
        self.assertEqual(w.status.source.text(), "Google Chrome")
        found.pop()
        w._open_sources()
        self.assertEqual(w.source_page.rows["app:chrome.exe"].note, "Not found right now")
        self.assertTrue(w.source_page.rows["app:chrome.exe"].isChecked())

    def test_source_list_can_fail(self):
        def broken():
            raise OSError("no audio service")
        w = self.make(list_sources=broken, source="app:VRChat.exe")
        with self.assertLogs("voicecaptions.ui", "ERROR"):
            w._open_sources()
        self.assertEqual(list(w.source_page.rows), ["app:VRChat.exe"])
        self.assertEqual(w.status.source.text(), "VRChat")

    def test_slow_source_list_does_not_freeze_the_window(self):
        go = threading.Event()

        def slow():
            go.wait(5)
            return SOURCES
        w = self.make(list_sources=slow, source="app:VRChat.exe")
        page = w.source_page
        start = time.perf_counter()
        w._open_sources()
        self.assertLess(time.perf_counter() - start, 0.5)
        self.assertIn("Please wait", [label.text() for label in page.content.findChildren(QLabel) if label.isVisible()])
        self.assertEqual({id: row.note for id, row in page.rows.items()}, {"app:VRChat.exe": ""})
        self.assertFalse(page.refresh_button.isEnabled())
        go.set()
        pump(0.2)
        self.assertEqual(set(page.rows), {s.id for s in SOURCES})
        self.assertTrue(page.rows["app:VRChat.exe"].isChecked())
        self.assertTrue(page.refresh_button.isEnabled())

    def test_pages_are_in_one_window_and_escape_goes_back(self):
        w = self.make()
        before = {id(x) for x in app.topLevelWidgets()}
        self.click(w.status.settings)
        self.click(w.settings_page.source)
        self.assertIs(w.pages.currentWidget(), w.source_page)
        QTest.keyClick(w, Qt.Key.Key_Escape)
        self.click(w.settings_page.language)
        QTest.keyClick(w, Qt.Key.Key_Escape)
        self.assertIs(w.pages.currentWidget(), w.settings_page)
        QTest.keyClick(w, Qt.Key.Key_Escape)
        self.assertIs(w.pages.currentWidget(), w._main)
        self.assertFalse({id(x) for x in app.topLevelWidgets() if x.isVisible()} - before)
        for kind in (QComboBox, QDialog):
            self.assertEqual(w.findChildren(kind), [])

    def test_drag_that_starts_on_a_switch_scrolls_only(self):
        w = self.make()
        w.open_settings()
        pump()
        row, bar = w.settings_page.switches["live"], w.settings_page.area.verticalScrollBar()

        def send(kind, y, buttons):
            place = QPointF(50, y)
            app.sendEvent(row, QMouseEvent(kind, place, row.mapToGlobal(place), Qt.MouseButton.LeftButton, buttons,
                                           Qt.KeyboardModifier.NoModifier))
        send(QEvent.Type.MouseButtonPress, 30, Qt.MouseButton.LeftButton)
        for y in (10, -20, -50):
            send(QEvent.Type.MouseMove, y, Qt.MouseButton.LeftButton)
        send(QEvent.Type.MouseButtonRelease, -50, Qt.MouseButton.NoButton)
        self.assertGreater(bar.value(), 20)
        self.assertTrue(w.settings.live)
        self.click(row)
        self.assertFalse(w.settings.live)


class QuickLanguages(WindowCase):
    """The button in the main window that changes the language of the captions."""

    def open(self, **settings):
        w = self.make(**settings)
        self.click(w.status.language)
        self.assertIs(w.pages.currentWidget(), w.quick_page)
        w.quick_page._shown = 0.0   # the person has looked at it
        return w

    def shown(self, w) -> list[str]:
        return [code for row in w.quick_page._grid._rows for code, each in w.quick_page.rows.items()
                if each is row and not row.isHidden()]

    def test_two_presses_change_the_language(self):
        w = self.open()
        self.assertEqual([code for code, row in w.quick_page.rows.items() if row.isChecked()], ["en"])
        before = self.shown(w)
        self.assertEqual(before, list(QUICK_LANGUAGES))
        self.click(w.quick_page.rows["fr"])
        self.assertIs(w.pages.currentWidget(), w._main)
        self.assertEqual((w.settings.caption_language, len(w.changes)), ("fr", 1))
        self.assertEqual(w.status.language.text(), "French")
        self.assertIn("French", w.translation_notice.text())    # it says that files are checked or missing
        self.assertEqual(w.settings_page.caption_language.note, "French")
        self.assertEqual(self.shown(w), before, "each one keeps its place")

    def test_the_same_one_again_changes_nothing(self):
        w = self.open()
        self.click(w.quick_page.rows["en"])
        self.assertIs(w.pages.currentWidget(), w._main)
        self.assertEqual(w.changes, [])
        self.assertTrue(w.quick_page.rows["en"].isChecked())

    def test_a_double_click_on_the_button_chooses_nothing(self):
        w = self.make()
        self.click(w.status.language)
        self.click(w.quick_page.rows["ko"])
        self.assertIs(w.pages.currentWidget(), w.quick_page)
        self.assertEqual((w.settings.caption_language, w.changes), ("en", []))
        self.assertEqual([code for code, row in w.quick_page.rows.items() if row.isChecked()], ["en"])

    def test_the_second_language_changes_places(self):
        w = self.open(caption_second=True, caption_second_language="ko")
        self.assertEqual((w.status.language.text(), w.quick_page.rows["ko"].note), ("English\n+ Korean", "Second language"))
        self.click(w.quick_page.rows["ko"])
        self.assertEqual((w.settings.caption_languages(), len(w.changes)), (["ko", "en"], 1))
        self.assertEqual(w.status.language.text(), "Korean\n+ English")

    def test_a_language_from_the_long_list_stays_in_reach(self):
        w = self.open()
        self.click(w.quick_page.more)
        self.assertIs(w.pages.currentWidget(), w.caption_language_page)
        w.caption_language_page.back.emit()
        self.assertIs(w.pages.currentWidget(), w.quick_page)
        self.click(w.quick_page.more)
        self.click(w.caption_language_page.rows["cy"])
        self.assertIs(w.pages.currentWidget(), w._main)
        self.assertEqual((self.shown(w)[0], len(self.shown(w))), ("cy", len(QUICK_LANGUAGES)))
        w._picked_quick_language("en")
        self.assertIn("cy", self.shown(w))
        self.assertEqual(w.settings.quick_languages, self.shown(w))

    def test_the_second_language_can_be_turned_on_here(self):
        w = self.open()
        self.assertFalse(w.quick_page.second.isEnabled())
        self.click(w.quick_page.second_on)      # it is English too, so a language is asked for
        page = w.caption_language_pages["caption_second_language"]
        self.assertIs(w.pages.currentWidget(), page)
        self.click(page.rows["ja"])
        self.assertIs(w.pages.currentWidget(), w._main)
        self.assertEqual(w.settings.caption_languages(), ["en", "ja"])

    def test_the_long_list_still_leads_back_to_settings(self):
        w = self.open()
        self.click(w.quick_page.more)
        w.caption_language_page.back.emit()
        w.open_settings()
        for act in (lambda page: page.back.emit(), lambda page: page.picked.emit("de")):
            w.settings_page.open_caption_languages.emit("caption_language")
            act(w.caption_language_page)
            self.assertIs(w.pages.currentWidget(), w.settings_page)
        self.assertEqual(w.status.language.text(), "German")

    def test_it_says_when_other_people_see_it_and_waits_while_captions_are_off(self):
        for settings, seen in ((dict(vrchat_captions=True), True), (dict(), False), (dict(vrchat=False, vrchat_captions=True), False)):
            self.assertEqual(self.open(**settings).quick_page.public.isVisible(), seen, settings)
        self.assertFalse(self.make(captions=False).status.language.isEnabled())

    def test_every_word_in_the_bar_and_the_list_fits(self):
        for codes in (dict(), dict(caption_language="zh-TR", caption_second=True, caption_second_language="nn")):
            w = self.make(400, 440, **codes)
            self.ready(w)
            for width in (400, 480, 739, 740, 780, 820, 900, 1200):
                w.resize(width, 440)
                for paused in (True, False):
                    w._set_paused(paused)
                    w.set_talking(True)
                    pump()
                    self.assertTrue(w.status.room_for("Listening"), width)
                    for part in (w.status.language, w.status.pause, w.status.clear, w.status.settings):
                        self.assertGreaterEqual(part.width(), part.sizeHint().width(), (width, part.text()))
                        self.assertLessEqual(part.geometry().right(), w.status.width())
                w.pages.setCurrentWidget(w.quick_page)
                pump()
                for code in self.shown(w):
                    row = w.quick_page.rows[code]
                    self.assertGreaterEqual(row.width(), row.title_width(), (width, code))
                w.pages.setCurrentWidget(w._main)
                pump()


class QuickChoices(unittest.TestCase):
    def test_at_first_the_languages_of_the_replies_are_there_too(self):
        codes = Settings(vrchat=True, reply_translate=True, reply_language="pl").quick_choices()
        self.assertEqual((codes[:2], len(codes)), (["en", "pl"], len(QUICK_LANGUAGES)))

    def test_those_in_use_never_leave(self):
        s = Settings(caption_language="cy", caption_second=True, caption_second_language="is",
                     quick_languages=["en", "ja", "ko", "es", "fr", "de", "pt", "ru", "is"])
        self.assertEqual(s.quick_choices(), ["cy", "en", "ja", "ko", "es", "fr", "de", "pt", "is"])

    def test_a_damaged_list_in_the_file(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "settings.json"
            for saved, wanted in ((["xx", "ko", "ko"], ["en", "ko"]), ([1], list(QUICK_LANGUAGES)), ("ko", list(QUICK_LANGUAGES)),
                                  (list(CAPTION_LANGUAGES), None)):
                file.write_text(json.dumps({"quick_languages": saved}), "utf-8")
                codes = Settings.load(file).quick_choices()
                self.assertLessEqual(len(codes), len(QUICK_LANGUAGES))
                self.assertEqual(codes, wanted or codes)


class Window(WindowCase):
    def test_title_and_on_top_without_a_new_native_window(self):
        w = self.make(on_top=True)
        user32 = ctypes.WinDLL("user32")
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.IsWindowVisible.argtypes = [ctypes.c_void_p]

        def state():
            style = user32.GetWindowLongPtrW(int(w.winId()), -20)
            return int(w.winId()), bool(style & 0x8), bool(style & 0x80)  # WS_EX_TOPMOST, WS_EX_TOOLWINDOW
        handle, top, tool = state()
        self.assertEqual(w.windowTitle(), f"Voice Captions {__version__}")
        self.assertFalse(w.windowIcon().isNull())
        self.assertEqual((top, tool), (True, False))  # not a tool window: it is in the taskbar and in XSOverlay
        w.settings_page.switches["on_top"].click()
        self.assertEqual(state(), (handle, False, False))
        w.settings_page.switches["on_top"].click()
        self.assertEqual(state(), (handle, True, False))
        self.assertTrue(w.isVisible())
        self.assertFalse(user32.IsWindowVisible(handle))  # the test itself shows nothing

    def test_geometry(self):
        area = QGuiApplication.primaryScreen().availableGeometry()
        wanted = [area.x() + 60, area.y() + 70, 640, 480]
        w = self.make(geometry=wanted)
        w = ui.CaptionWindow(Settings(geometry=wanted, on_top=False), LANGUAGES, CATEGORIES, lambda: SOURCES)
        self.assertEqual(w.geometry().getRect(), tuple(wanted))
        w.setGeometry(area.x() + 90, area.y() + 80, 700, 500)
        closed = []
        w.closing.connect(lambda: closed.append(list(w.settings.geometry)))
        w.close()
        self.assertEqual(closed, [[area.x() + 90, area.y() + 80, 700, 500]])
        for lost in ([90000, 90000, 800, 600], [-90000, 10, 800, 600], [area.x() + 50, area.y() - 4000, 800, 600],
                     [0, 0, 0, 0], [0, 0, -5, 10], [10**12, 0, 900, 600], [0, 0, 10**10, 600]):
            w = ui.CaptionWindow(Settings(geometry=lost, on_top=False), LANGUAGES, CATEGORIES, lambda: SOURCES)
            self.assertTrue(area.contains(w.geometry()), lost)

    def test_everything_to_click_is_large_enough(self):
        for size in ((420, 700), (900, 600), (400, 440)):
            w = self.make(*size, reply_translate=True, reply_language="mn", reply_second=True,
                          reply_second_language="nn", reply_third=True, reply_third_language="ar",
                          caption_second=True, caption_second_language="ko")
            self.fill(w, 30)
            w.view.verticalScrollBar().setValue(0)
            w.set_status("translation", "missing", "Files are missing.")
            w.show_update(SimpleNamespace(state="available", version="10.20.30-dev", notes="New.", size=1, percent=0,
                                          message="", asked=False))
            for page in (w._main, w.settings_page, w.source_page, w.language_page, w.replies_page, w.notes_page,
                         w.reply_language_pages["reply_language"], w.caption_language_pages["caption_second_language"]):
                if page is w.source_page:
                    w._open_sources()
                w.pages.setCurrentWidget(page)
                pump(0.02)
                for button in page.findChildren(QAbstractButton):
                    if button.isVisible():
                        name = button.accessibleName()
                        self.assertGreaterEqual(min(button.width(), button.height()), 44, name)
                        self.assertTrue(name)
                        corner = button.mapTo(w, QPoint(button.width(), 0)).x()
                        self.assertLessEqual(corner, w.width(), name)
                        self.assertEqual(button.toolTip(), "")
                        self.assertGreaterEqual(button.width(), button.minimumSizeHint().width(), name)

    def test_contrast(self):
        def light(color: str) -> float:
            parts = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
                     for c in QColor(color).getRgbF()[:3]]
            return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]

        def contrast(a: str, b: str) -> float:
            high, low = sorted((light(a), light(b)), reverse=True)
            return (high + 0.05) / (low + 0.05)
        pairs = [(c, ui.BACKGROUND) for c in (ui.TEXT, ui.LIVE, ui.ACCENT, ui.YOU, ui.DIM, ui.GOOD, ui.WARN,
                                              ui.SECOND)]
        pairs += [(ui.TEXT, ui.BAD_BACK), (ui.TEXT, ui.WARN_BACK), ("#FFDC8A", ui.WARN_BACK), (ui.TEXT, ui.RAISED),
                  (ui.SECOND, ui.RAISED),
                  (ui.TEXT, ui.NEWS_BACK),
                  (ui.DIM, ui.SURFACE), (ui.WARN, ui.SURFACE), (ui.ON_ACCENT, ui.ACCENT)]
        for front, back in pairs:
            self.assertGreaterEqual(contrast(front, back), 7, (front, back))

    def test_the_newest_live_words_are_darker(self):
        def colours(**more) -> set[str]:
            w = self.make(caption_language="fr", show_language=False)
            w.show_caption(Caption(1, "Bonjour tout le monde", "German", False, 1.0, 1.0, 0.5, **more))
            pump()
            picture = w.view.viewport().grab().toImage()
            return {picture.pixelColor(x, y).name() for x in range(picture.width()) for y in range(picture.height())}
        newest = ui.NEWEST.lower()
        self.assertNotIn(ui.SECOND.lower(), colours(second="Hello everyone"))   # white only when it is done
        self.assertNotIn(newest, colours())
        self.assertIn(newest, colours(tail=8))
        w = self.make(caption_language="fr")
        w.show_caption(Caption(1, "Bonjour", "German", False, 1.0, 1.0, 0.5, tail=99))   # never more than the text
        self.assertEqual(w.view._lines[-1].tail, 7)
        w.show_caption(Caption(1, "Bonjour", "German", True, 1.0, 1.0, 0.5, tail=3))
        self.assertEqual(w.view._lines[-1].tail, 0)

    def test_the_notice_of_a_busy_graphics_card(self):
        w = self.make(caption_language="fr", live_translate=True)
        w.set_status("translation", "ready", "")
        w.set_status("live", "waiting", "")
        self.assertIn("graphics card is busy", w.translation_notice.text())
        w.set_status("translation", "error", "")
        self.assertIn("unavailable", w.translation_notice.text())   # the bigger trouble is what counts
        w.set_status("translation", "ready", "")
        w.set_status("live", "ok", "")
        self.assertEqual(w.translation_notice.text(), "")

    def test_only_allowed_imports(self):
        source = (ROOT / "voicecaptions" / "ui.py").read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r"^from (PySide6\.\w+|\.\w+) import", source, re.M)),
                         {"PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets", ".events", ".languages",
                          ".settings", ".my_words", ".worded", ".words"})
        self.assertIn("if TYPE_CHECKING:\n    from .updater import", source.replace("\r\n", "\n"))


if __name__ == "__main__":
    unittest.main()
