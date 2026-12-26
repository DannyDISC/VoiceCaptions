"""Tests for the caption window. No window ever appears on the screen."""

from __future__ import annotations

import ctypes
import re
import sys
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

from voicecaptions import ui  # noqa: E402
from voicecaptions.events import Caption, SoundEvent, Source  # noqa: E402
from voicecaptions.settings import Settings  # noqa: E402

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


def caption(id: int, text: str, final: bool = True, language: str = "German", started: float = 100.0) -> Caption:
    return Caption(id, text, language, final, started, 2.0, 0.5)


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
        window.said = []
        window.say.connect(window.said.append)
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
        copied = []
        clipboard = SimpleNamespace(setText=copied.append)  # never touch the person's own clipboard
        original, ui.QGuiApplication = ui.QGuiApplication, SimpleNamespace(clipboard=lambda: clipboard)
        try:
            self.click(view.copy)
        finally:
            ui.QGuiApplication = original
        self.assertEqual(copied, [line.text])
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

    def test_a_reply_that_did_not_arrive_stays_marked(self):
        w = self.make()
        answer = ["ok"]
        w.say.connect(lambda _: w.set_status("notice", answer[0], "VRChat did not get your message."))
        w._send_reply("first")
        answer[0] = "error"
        w._send_reply("second")
        w.set_status("notice", "ok", "")    # the red bar goes away after some seconds
        self.assertEqual([(line.text, line.tag) for line in w.view._lines], [("first", "You"), ("second", "Not sent")])
        w.set_status("notice", "error", "VRChat does not get your captions.")   # not about a reply
        self.assertEqual(w.view._lines[0].tag, "You")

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

    def test_hidden_without_vrchat(self):
        w = self.make(vrchat=False)
        self.assertFalse(w.reply.isVisible())
        w.open_settings()
        self.assertFalse(w.settings_page.switches["vrchat_captions"].isEnabled())
        w.settings_page.switches["vrchat"].click()
        w.settings_page.back.emit()
        self.assertTrue(w.reply.isVisible())
        self.assertTrue(w.settings_page.switches["vrchat_captions"].isEnabled())


class SettingsPages(WindowCase):
    def test_every_switch_changes_its_setting_at_once(self):
        w = self.make()
        w.open_settings()
        for name, row in w.settings_page.switches.items():
            before = getattr(w.settings, name)
            count = len(w.changes)
            row.click()
            self.assertEqual(getattr(w.settings, name), not before, name)
            self.assertEqual(len(w.changes), count + 1, name)
            self.assertIs(w.changes[-1], w.settings)
            row.click()
            self.assertEqual(getattr(w.settings, name), before, name)
        self.assertEqual(set(w.settings_page.switches), {
            "live", "safe_graphics", "on_top", "show_language", "vrchat", "vrchat_captions", "vrchat_sounds", "sounds",
            "xs_sounds", "xs_captions"})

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
        copied = []
        clipboard = SimpleNamespace(setText=copied.append)  # never touch the person's own clipboard
        with mock.patch.object(ui, "QGuiApplication", SimpleNamespace(clipboard=lambda: clipboard)):
            w.settings_page.copy_pc.click()
        self.assertEqual(copied, ["Voice Captions 1.1\nGraphics card: X\nSpeech AI: Fast\nUsual delay: 0.6 seconds"])
        self.assertEqual(w.settings_page.copy_pc.text(), "Copied")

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
        self.assertEqual(w.windowTitle(), "Voice Captions (dev)")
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
            w = self.make(*size)
            self.fill(w, 30)
            w.view.verticalScrollBar().setValue(0)
            for page in (w._main, w.settings_page, w.source_page, w.language_page):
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
        pairs = [(c, ui.BACKGROUND) for c in (ui.TEXT, ui.LIVE, ui.ACCENT, ui.YOU, ui.DIM, ui.GOOD, ui.WARN)]
        pairs += [(ui.TEXT, ui.BAD_BACK), (ui.TEXT, ui.WARN_BACK), ("#FFDC8A", ui.WARN_BACK), (ui.TEXT, ui.RAISED),
                  (ui.DIM, ui.SURFACE), (ui.WARN, ui.SURFACE), (ui.ON_ACCENT, ui.ACCENT)]
        for front, back in pairs:
            self.assertGreaterEqual(contrast(front, back), 7, (front, back))

    def test_only_allowed_imports(self):
        source = (ROOT / "voicecaptions" / "ui.py").read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r"^from (PySide6\.\w+|\.\w+) import", source, re.M)),
                         {"PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets", ".events", ".settings"})


if __name__ == "__main__":
    unittest.main()
