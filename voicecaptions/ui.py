"""The caption window.

It is read by a deaf person, often inside a VR headset through XSOverlay. That decides
most of what is unusual here:
  - Everything happens in one native window. No dialogs, drop-down lists or tooltips: those
    are separate windows, and XSOverlay shows only the one that was pinned.
  - Buttons are large and never need hovering, right-clicking or precise dragging.
  - Every state has words or a shape, never only a colour, and never a sound.
  - Text from other people and from the AI is always drawn as plain text.
"""

from __future__ import annotations

import logging
import math
import re
import statistics
import threading
import time
import unicodedata
from collections import deque
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QEvent, QLocale, QMargins, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent, QColor, QFont, QFontMetrics, QGuiApplication, QIcon, QKeyEvent, QMouseEvent, QPainter,
    QPaintEvent, QPalette, QPen, QPixmap, QResizeEvent, QShowEvent, QTextLayout, QTextOption,
)
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractScrollArea, QBoxLayout, QFrame, QGridLayout, QHBoxLayout, QLayout, QLayoutItem, QProgressBar,
    QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from . import __version__, words as program_words
from .my_words import MAX_LETTERS, MAX_WORDS, MyWords, entry
from .events import (
    AiVoiceState, Caption, FoundVoice, FoundVoices, LogNews, Reply, SoundEvent, Source, Spoken, Voice, VoiceState,
    MISSED, UNCLEAR, UNSURE,
)
from .languages import (
    AI_VOICES, ARABIC_LETTERS, CAPTION_LANGUAGES, FINISHED_ONLY, GRAPHICS_ENGINES, LIVE_CHAT, WINDOWS_LANGUAGES, choose,
    PHRASES, code_of, has_ready_phrases, voices_for,
)
from .settings import (
    CAPTION_CHOICES, MAX_PHRASES, PHRASE_LETTERS, REPLY_CHOICES, VR_LIMITS, Settings, tidy_phrases,
)
from .worded import QLabel, QLineEdit, QPlainTextEdit, QPushButton, Worded
from .words import FONTS, PROGRAM_LANGUAGES, Raw, own, tr

if TYPE_CHECKING:
    from .updater import UpdateStatus

log = logging.getLogger("voicecaptions.ui")

TITLE = "Voice Captions"
SPEECH_NOTES = (MISSED, UNCLEAR)
CHAT_LIMIT = 144      # characters in one VRChat chatbox message
REPLY_LIMIT = 1000    # longest reply we send, in several messages
MAX_LINES = 300       # captions kept in memory
SAME_SOUND = 10.0     # seconds in which the same sound again only counts up
STALE = 20.0          # seconds after which live text that never became final stops looking live
SAME_START = 5.0      # captions with one id but starts further apart than this are different sentences
SMALLEST = 400        # width of the smallest window
TARGET = 48           # smallest height of anything to click
COMING = "…"          # stands in the place of the second language until it is there
MIN_FONT, MAX_FONT = 14, 72

BACKGROUND = "#0A0D13"
SURFACE = "#141A25"
RAISED = "#222C3D"
BORDER = "#34415A"
TEXT = "#FFFFFF"
LIVE = "#9DB2D0"
DIM = "#B3BFD2"
NEWEST = "#8494B2"    # live words that came only once: they can still change
SECOND = "#DCE5F2"    # the same words in a second language: calmer than the first one, but not dim as live words
ACCENT = "#6CB4FF"
ON_ACCENT = "#04111F"
GOOD = "#4ADE80"
YOU = "#7CE8C3"
DOUBLE_PRESS = 0.5  # seconds: the longest time between the two presses of a double click, as in Windows
WARN = "#FFC94D"
WARN_BACK = "#33270B"
BAD = "#FF8080"
BAD_BACK = "#5E131D"
NEWS_BACK = "#122B47"

FONT = ["Segoe UI", "Segoe UI Emoji"]
EMOJI_FONT = ["Segoe UI Emoji"]
ICON_FONT = ["Segoe Fluent Icons", "Segoe MDL2 Assets"]
ICONS = {
    "pause": "\ue769", "play": "\ue768", "clear": "\ue74d", "settings": "\ue713", "back": "\ue72b",
    "refresh": "\ue72c", "check": "\ue73e", "copy": "\ue8c8", "send": "\ue724", "down": "\ue74b",
    "next": "\ue76c", "plus": "\ue710", "minus": "\ue738", "close": "\ue711",
    "undo": "\ue7a7", "message": "\ue8bd", "language": "\ue774", "microphone": "\ue720", "edit": "\ue70f", "eye": "\ue890",
}

STYLE = f"""
CaptionWindow, QStackedWidget, #page {{ background: {BACKGROUND}; }}
QLabel {{ color: {TEXT}; background: transparent; }}
QPushButton {{
    color: {TEXT}; background: {RAISED}; border: 2px solid {RAISED}; border-radius: 12px;
    padding: 0 16px; min-height: {TARGET - 4}px; font-size: 17px; font-weight: 600;
}}
QPushButton:pressed {{ background: {BORDER}; }}
QPushButton:focus {{ border-color: {ACCENT}; }}
QPushButton:disabled {{ color: #8490A6; background: {SURFACE}; border-color: {BORDER}; }}
QPushButton[primary="true"] {{ color: {ON_ACCENT}; background: {ACCENT}; border-color: {ACCENT}; }}
QPushButton[primary="true"]:pressed {{ background: #A5D1FF; }}
QPushButton[primary="true"]:focus {{ border-color: {TEXT}; }}
QPushButton[primary="true"]:disabled {{ color: #8490A6; background: {SURFACE}; border-color: {BORDER}; }}
QPushButton#choice {{ font-size: 16px; padding: 0 12px; text-align: left; }}
QPushButton#quiet {{ background: transparent; border-color: #5B6F92; font-size: 16px; padding: 0 12px; }}
QPushButton#quiet:pressed {{ background: {BORDER}; }}
QPushButton#quiet:focus {{ border-color: {TEXT}; }}
QLineEdit, QPlainTextEdit {{
    color: {TEXT}; background: {SURFACE}; border: 2px solid {BORDER}; border-radius: 12px;
    padding: 0 12px; font-size: 19px; selection-background-color: {ACCENT}; selection-color: {ON_ACCENT};
}}
QLineEdit {{ min-height: {TARGET - 4}px; }}
QLineEdit:focus, QPlainTextEdit:focus {{ border-color: {ACCENT}; }}
QScrollArea, #scrolled {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 22px; margin: 4px 4px 4px 2px; }}
QScrollBar::handle:vertical {{ background: #4A5A78; border-radius: 8px; min-height: 64px; }}
QScrollBar::handle:vertical:pressed {{ background: {ACCENT}; }}
QScrollBar::handle:vertical:disabled {{ background: transparent; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{
    background: transparent; border: none; height: 0;
}}
QProgressBar {{ background: {BORDER}; border: none; border-radius: 5px; min-height: 10px; max-height: 10px; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 5px; }}
#bar {{ background: {SURFACE}; }}
#news {{ background: {NEWS_BACK}; border-left: 6px solid {ACCENT}; }}
#news[problem="true"] {{ background: {WARN_BACK}; border-color: {WARN}; }}
#news QPushButton[primary="false"] {{ border-color: #5B6F92; }}
UpdatePanel QLabel {{ font-size: 17px; font-weight: 600; }}
#card {{ background: {SURFACE}; border-radius: 16px; }}
#heading {{ font-size: 24px; font-weight: 700; }}
#section {{ font-size: 18px; font-weight: 700; color: {ACCENT}; }}
#note {{ font-size: 16px; color: {DIM}; }}
#pc, #text {{ font-size: 16px; }}
#counter {{ font-size: 16px; font-weight: 600; color: {DIM}; }}
#counter[over="true"] {{ color: {WARN}; }}
"""


# ---------------------------------------------------------------- helpers

def _font(pixels: float, weight: QFont.Weight = QFont.Weight.DemiBold, families: Sequence[str] = FONT) -> QFont:
    font = QFont()
    font.setFamilies([*families, *FONTS.get(program_words.current(), ())])
    font.setPixelSize(max(1, round(pixels)))
    font.setWeight(weight)
    return font


def _icon_font(pixels: float) -> QFont:
    return _font(pixels, QFont.Weight.Normal, ICON_FONT)


def _icon(name: str, color: str, off: str = "#8490A6", size: int = 20, space: int = 0) -> QIcon:
    """An icon from the font that comes with Windows, sharp at every display scale.

    `space` is empty room on the right: a button otherwise puts its words right against the icon.
    """
    icon = QIcon()
    for mode, tint in ((QIcon.Mode.Normal, color), (QIcon.Mode.Disabled, off)):
        for scale in (1, 2, 3):
            pixmap = QPixmap((size + space) * scale, size * scale)
            pixmap.setDevicePixelRatio(scale)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            painter.setFont(_icon_font(size))
            painter.setPen(QColor(tint))
            painter.drawText(QRect(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, ICONS[name])
            painter.end()
            icon.addPixmap(pixmap, mode)
    return icon


def _paint_warning(painter: QPainter, area: QRectF, color: str) -> None:
    """A filled triangle with an exclamation mark, to be recognised without its colour."""
    painter.save()
    painter.translate(area.center())
    painter.scale(area.width() / 28, area.width() / 28)
    painter.setPen(QPen(QColor(color), 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.setBrush(QColor(color))
    painter.drawPolygon([QPointF(0, -10), QPointF(11, 9), QPointF(-11, 9)])
    painter.setPen(QPen(QColor(BACKGROUND), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawLine(QPointF(0, -4), QPointF(0, 2))
    painter.drawPoint(QPointF(0, 7))
    painter.restore()


def _reads_right_to_left(text: str) -> bool:
    for character in text:
        direction = unicodedata.bidirectional(character)
        if direction in ("L", "R", "AL"):
            return direction != "L"
    return False


def _app_icon() -> QIcon:
    """A blue speech bubble with caption lines."""
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(size / 64, size / 64)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(ACCENT))
        painter.drawRoundedRect(QRectF(3, 7, 58, 42), 12, 12)
        painter.drawPolygon([QPointF(16, 46), QPointF(34, 46), QPointF(16, 61)])
        painter.setBrush(QColor(ON_ACCENT))
        painter.drawRoundedRect(QRectF(13, 18, 38, 7), 3.5, 3.5)
        painter.drawRoundedRect(QRectF(13, 31, 25, 7), 3.5, 3.5)
        painter.end()
        icon.addPixmap(pixmap)
    return icon


def _clean(text: str) -> str:
    """One line of plain text: no line breaks, control characters or characters that reorder text."""
    text = "".join(" " if c.isspace() else c for c in text)
    text = "".join(c for c in text if unicodedata.category(c) != "Cc" and c not in "\u202a\u202b\u202c\u202d\u202e")
    return " ".join(text.split())


def _names(codes: Sequence[str]) -> list[str]:
    return [CAPTION_LANGUAGES[code] for code in codes]


def _button(text: str, icon: str = "", primary: bool = False) -> QPushButton:
    button = QPushButton(text)
    button.setAccessibleName(text)
    button.setProperty("primary", primary)
    button.setFocusPolicy(Qt.FocusPolicy.TabFocus)  # a click must not take the cursor out of the reply box
    if icon:
        _set_button_icon(button, icon)
    return button


def _set_button_icon(button: QPushButton, icon: str) -> None:
    space = 6 if button.text() else 0
    button.setIcon(_icon(icon, ON_ACCENT if button.property("primary") else TEXT, space=space))
    button.setIconSize(QSize(20 + space, 20))


class Buttons(QLayout):
    """Buttons beside each other, in more rows when the window is narrow or the words are long."""

    GAP = 8

    def __init__(self, *buttons: QWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self.setContentsMargins(16, 4, 16, 8)
        for button in buttons:
            self.addWidget(button)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._place(QRect(0, 0, width, 0), move=False)

    def setGeometry(self, place: QRect) -> None:
        super().setGeometry(place)
        self._place(place, move=True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        sizes = [item.sizeHint() for item in self._items if not item.isEmpty()]
        edge = self.contentsMargins()
        return QSize(max((size.width() for size in sizes), default=0) + edge.left() + edge.right(),
                     max((size.height() for size in sizes), default=0) + edge.top() + edge.bottom())

    def _place(self, place: QRect, move: bool) -> int:
        """Put the buttons there, or only say how high they are together."""
        room = place.marginsRemoved(self.contentsMargins())
        x, y, high = room.left(), room.top(), 0
        for item in self._items:
            if item.isEmpty():      # hidden
                continue
            size = item.sizeHint()
            if x > room.left() and x + size.width() > room.left() + room.width():
                x, y, high = room.left(), y + high + self.GAP, 0
            if move:
                item.setGeometry(QRect(QPoint(x, y), size))
            x, high = x + size.width() + self.GAP, max(high, size.height())
        return y + high - place.top() + self.contentsMargins().bottom()


def _label(text: str, name: str, wrap: bool = False) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setObjectName(name)
    label.setWordWrap(wrap)
    return label


def _scroll_area(content: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
    area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    _hide_idle_bar(area)
    content.setObjectName("scrolled")
    area.setWidget(content)
    area.viewport().setObjectName("scrolled")
    return area


def _hide_idle_bar(area: QAbstractScrollArea) -> None:
    """The scroll bar always keeps its space, so text never wraps anew, but is invisible when not needed."""
    bar = area.verticalScrollBar()
    bar.rangeChanged.connect(lambda _low, high: bar.setEnabled(high > 0))
    bar.setEnabled(bar.maximum() > 0)
    bar.setSingleStep(24)


# ---------------------------------------------------------------- captions

@dataclass(eq=False)
class _Line:
    kind: str                      # "speech", "sound" or "you"
    key: Any                       # caption id or sound key
    text: str
    tag: str = ""                  # language, or "You"
    emoji: str = ""
    alert: bool = False
    original: str = ""             # what the speech AI wrote before corrections or translation
    live: bool = False
    tail: int = 0                  # letters at the end of live words that are the newest
    count: int = 1                 # how many times a sound was heard
    size: int = 0                  # letter size of a sound label
    started: float = 0.0           # when the person began to speak
    updated: float = 0.0
    unseen: bool = False           # came in while the person was reading older lines
    top: float = 0.0
    height: float = 0.0
    layout: QTextLayout | None = field(default=None, repr=False)
    notes: list[tuple[str, str]] = field(default_factory=list)  # smaller lines under the text, each with its role
    voice: tuple[str, str] | None = None  # what the computer voice did, a note like the others
    small: list[tuple[QTextLayout, float]] = field(default_factory=list, repr=False)  # the notes and their places

    def copied(self) -> str:
        """The words in every language, without what the program says about them."""
        return "\n".join([self.plain(), *(text for text, role in self.notes if role == "second")])

    def plain(self) -> str:
        times = f" ×{self.count}" if self.count > 1 else ""
        return f"{self.emoji} {self.text}{times}".strip()


class CaptionView(Worded, QAbstractScrollArea):
    answer_in = Signal(str)  # code of a language
    fix_word = Signal(str)
    listening = Signal()

    """The list of captions, drawn by hand so that live text can change without flicker or jumps."""

    MARGIN = 20
    GAP = 0.5   # space between lines, in font sizes
    DOCK = 68   # height of the strip with the big buttons
    # "second": the same words in another language. "wait": what stands in that place instead.
    HELP = ("Captions will show up here",
            "Play a video or join a VRChat world. Choose your caption language in Settings.",
            "The green bars at the top move when sound comes in. (?) after a caption means: this may be wrong.")
    HELP_OFF = ("Captions are off", "Your own words show up here when you send them.",
                "To see what other people say, open Settings and turn on: Show captions of other people.")
    ROLES = {"second": SECOND, "wait": DIM, "note": DIM, "problem": WARN}

    def __init__(self) -> None:
        super().__init__()
        self.font_px = 26
        self.show_language = True
        self.captions = True   # False: the person only speaks or types
        self.can_answer: Callable[[str], str] = lambda name: ""  # the code of a language that a reply can go to
        self.following = True
        self._lines: list[_Line] = []
        self._closed: deque[tuple[int, float]] = deque(maxlen=200)  # finished captions: id and start
        self._cleared: list[_Line] = []
        self._selected: _Line | None = None
        self._copied = False
        self._anchor: tuple[_Line, float] | None = None  # what stays in place while not following
        self._placing = False
        self._top = 0       # place of this list in the window
        self._offset = 0.0
        self._press: int | None = None  # height of the pointer at the press, then at the last move of a drag
        self._dragging = False

        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        _hide_idle_bar(self)
        self.viewport().setAutoFillBackground(False)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)  # a tap must not take the cursor out of the reply box
        self.setAccessibleName("Captions")
        self.setMinimumHeight(1)  # in a very low window it gives way, and nothing covers the reply box

        self.newest = _button("Newest", "down", primary=True)
        self.newest.setParent(self)
        self.newest.clicked.connect(self.follow)
        self.copy = _button("Copy this line", "copy", primary=True)
        self.copy.setParent(self)
        self.copy.clicked.connect(self._copy)
        self.answer = _button("Reply", "language", primary=True)
        self.answer.setParent(self)
        self.answer.clicked.connect(self._answer)
        self.fix = _button("Fix a word", "edit")
        self.fix.setParent(self)
        self.fix.clicked.connect(self._fix)
        self.undo = _button("Undo clear", "undo")
        self.undo.setParent(self)
        self.undo.clicked.connect(self._undo_clear)
        for button in (self.newest, self.copy, self.answer, self.fix, self.undo):
            button.setMinimumHeight(self.DOCK - 16)
            button.hide()

        self._deselect_timer = self._timer(8000, lambda: self._select(None))
        self._undo_timer = self._timer(8000, self._forget_cleared)
        self._stale_timer = QTimer(self, interval=2000)
        self._stale_timer.timeout.connect(self._settle_stale)

    def _timer(self, milliseconds: int, action: Callable[[], None]) -> QTimer:
        timer = QTimer(self, interval=milliseconds, singleShot=True)
        timer.timeout.connect(action)
        return timer

    # ---- content

    def lines(self) -> list[str]:
        return [line.plain() for line in self._lines]

    def reword(self) -> None:
        super().reword()
        self._place(self._lines, fresh=True)
        self.viewport().update()

    def set_style(self, font_px: int, show_language: bool) -> None:
        if (font_px, show_language) != (self.font_px, self.show_language):
            self.font_px, self.show_language = font_px, show_language
            self._place(self._lines, fresh=True)

    def show_caption(self, caption: Caption) -> bool:
        """True when this finishes a sentence. A finished line can come again, with its second language."""
        def same(key: Any, started: float) -> bool:
            # The ids may start again at 1 when the speech part is restarted.
            return key == caption.id and abs(started - caption.started) < SAME_START

        def find(lines: list[_Line]) -> _Line | None:
            return next((l for l in reversed(lines) if l.kind == "speech" and same(l.key, l.started)), None)

        finished = any(same(*closed) for closed in self._closed)
        if not caption.final and finished:
            return False  # a late guess for a sentence that is already finished
        if caption.final and not finished:
            self._closed.append((caption.id, caption.started))
        text, tag = _clean(caption.text), _clean(caption.language)
        original = _clean(caption.original) or text.removesuffix(UNSURE)
        for note in SPEECH_NOTES:
            original = original.replace(note, "").strip()
        notes = [(_clean(words), role) for words, role in ((caption.second, "second"), (caption.second_note, "wait"))
                 if words]
        tail = 0 if caption.final else min(caption.tail, len(text))
        line = find(self._lines)
        if finished and not line:  # cleared, or very old: it does not come back, but "Undo clear" has the newest words
            if line := find(self._cleared):
                line.text, line.notes, line.live = text, notes, False
                line.original, line.alert = original, caption.called
            return False
        if not text:
            if line and caption.final:
                self._remove(line)
            elif caption.final and (gone := find(self._cleared)):
                self._cleared.remove(gone)  # it was not speech, so "Undo clear" must not bring it back
        elif line:
            line.text, line.tag, line.live, line.updated = text, tag, not caption.final, time.monotonic()
            line.notes, line.tail = notes, tail
            line.original, line.alert = original, caption.called
            self._place([line])
        else:
            self._add(_Line("speech", caption.id, text, tag, live=not caption.final, tail=tail, started=caption.started,
                            notes=notes, original=original, alert=caption.called))
        if (not caption.final or caption.second_note == COMING) and not self._stale_timer.isActive():
            self._stale_timer.start()
        return caption.final and not finished

    def show_sound(self, sound: SoundEvent, alert: bool) -> None:
        last = self._lines[-1] if self._lines else None
        now = time.monotonic()
        if last and last.kind == "sound" and last.key == sound.key and now - last.updated < SAME_SOUND:
            last.count += 1
            last.updated = now
            self._place([last])
        else:
            self._add(_Line("sound", sound.key, _clean(sound.label), emoji=_clean(sound.emoji), alert=alert))

    def add_reply(self, reply: Reply) -> None:
        line = _Line("you", reply.id, "")
        self._tell(line, reply)
        self._add(line)

    def show_reply_news(self, reply: Reply) -> None:
        """Change the line of this reply in its place. A line that is gone does not come back."""
        for lines in (self._lines, self._cleared):
            line = next((l for l in reversed(lines) if l.kind == "you" and l.key == reply.id), None)
            if line:
                self._tell(line, reply)
                self._place([line] if lines is self._lines else [])

    def show_voice_news(self, news: Spoken) -> None:
        """What the computer voice did with this reply, as its last note."""
        for lines in (self._lines, self._cleared):
            line = next((l for l in reversed(lines) if l.kind == "you" and l.key == news.id), None)
            if line:
                notes = [note for note in line.notes if note is not line.voice]
                line.voice = (news.text, "problem" if news.state == "problem" else "note")
                line.notes = [*notes, line.voice]
                self._place([line] if lines is self._lines else [])

    @staticmethod
    def _tell(line: _Line, reply: Reply) -> None:
        def bare(text: str) -> str:
            return "".join(text.split())

        def rows(text: str) -> str:
            return "\u2028".join(_clean(part) for part in text.splitlines())

        sent, typed = reply.sent or reply.typed, bare(reply.typed)
        line.text = rows(sent)
        line.live = not reply.sent and reply.delivered and not reply.failed  # the translator still works on it
        line.alert = not reply.delivered
        line.tag = ("Waiting" if reply.waits else "Translating" if line.live else "You" if reply.delivered else "Partly sent" if reply.unsent
                    else "Not sent")
        line.notes = [(rows(text), "second") for text in reply.more]
        if reply.unsent:
            line.notes.append((f"VRChat was turned off here. It got {reply.parts - reply.unsent} of {reply.parts} "
                               "parts.", "problem"))
        if reply.failed and reply.delivered:
            line.notes.append(("The first language did not work. Your own words were sent in its place."
                               if reply.more else "Not translated. Your own words were sent.", "problem"))
        if reply.missing and reply.delivered and not (reply.failed and not reply.more):
            line.notes.append((f"{' and '.join(reply.missing)} did not work. The rest was sent.", "problem"))
        if typed not in map(bare, (sent, *reply.more)):  # one of the languages can be the person's own
            line.notes.append((f"You typed: {own(_clean(reply.typed))}", "note"))
        if reply.meaning:
            line.notes.append((f"It means: {own(_clean(reply.meaning))}", "note"))
        if reply.delivered and reply.parts > 1:
            line.notes.append((f"Sent in {reply.parts} parts", "note"))
        if line.voice:
            line.notes.append(line.voice)

    def clear(self) -> None:
        if not self._lines:
            return
        self._cleared = self._lines
        self._lines = []
        self._select(None)
        self._anchor = None
        self.following = True
        self._undo_timer.start()
        self._place([])

    def _undo_clear(self) -> None:
        now = {(line.key, line.started) for line in self._lines if line.kind == "speech"}
        old = [line for line in self._cleared if line.kind != "speech" or (line.key, line.started) not in now]
        for line in old:
            line.live = line.live and line.kind == "you"  # a reply can still wait for the translator
            self._measure(line, fresh=True)  # the window or the text size may have changed since
        self._lines = (old + self._lines)[-MAX_LINES:]
        self._stale_timer.start()  # nothing may come any more for a line that was still live
        self._forget_cleared()

    def _forget_cleared(self) -> None:
        self._cleared = []
        self._undo_timer.stop()
        self._place([])

    def _add(self, line: _Line) -> None:
        line.updated = time.monotonic()
        line.unseen = not self.following
        self._lines.append(line)
        while len(self._lines) > MAX_LINES:
            self._forget(self._lines.pop(0))
        self._place([line])

    def _remove(self, line: _Line) -> None:
        index = self._lines.index(line)
        self._lines.pop(index)
        if self._anchor and self._anchor[0] is line and self._lines:
            self._anchor = (self._lines[min(index, len(self._lines) - 1)], 0.0)
        self._forget(line)
        self._place([])

    def _forget(self, line: _Line) -> None:
        if self._selected is line:
            self._select(None)
        if self._anchor and self._anchor[0] is line:
            self._anchor = (self._lines[0], 0.0) if self._lines else None

    def _settle_stale(self) -> None:
        """Live text whose final version never came (paused, AI restarted) becomes normal text, and the dots for a
        second language that never came go away."""
        coming = (COMING, "wait")
        live = [line for line in self._lines if line.kind == "speech" and (line.live or coming in line.notes)]
        old = [line for line in live if time.monotonic() - line.updated > STALE]
        for line in old:
            line.live = False
            line.notes = [note for note in line.notes if note != coming]
        if old:
            self._place(old)
        if len(live) == len(old):
            self._stale_timer.stop()

    # ---- geometry

    def _tag_font(self) -> QFont:
        return _font(min(max(self.font_px * 0.65, 15), 28))

    def _note_font(self, role: str = "note") -> QFont:
        size = 0.8 if role in ("second", "wait") else 0.68
        return _font(max(self.font_px * size, min(self.font_px, 16)))

    def _column(self) -> tuple[float, float, float]:
        """Width of the language column (0: tags go above the text), then left edge and width of the text."""
        width = self.viewport().width()
        margin = self.MARGIN if width > 500 else 16
        gutter = 0.0
        if self.show_language and width >= max(680, self.font_px * 24):
            tag = QFontMetrics(self._tag_font())
            gutter = max(tag.horizontalAdvance(tr(words)) for words in ("Portuguese", "Partly sent", "Not sent")) + 44
        left = margin + gutter
        # Very long rows are hard to read, so wide windows keep some empty space on the right.
        return gutter, left, max(60.0, min(width - left - 6, self.font_px * 46))

    def _measure(self, line: _Line, fresh: bool = False) -> None:
        font = _font(self.font_px)
        gutter, _, width = self._column()
        if line.kind == "sound":
            # In a narrow window the letters get smaller, because a label such as "Gun..." says nothing.
            line.size, room = self.font_px, width - 32
            needed = sum(self._sound_widths(line, line.size))
            if needed > room:
                line.size = max(MIN_FONT, int(line.size * (room - 10) / (needed - 10)))
                while line.size > MIN_FONT and sum(self._sound_widths(line, line.size)) > room:
                    line.size -= 1
            line.height = QFontMetrics(_font(line.size)).height() + 14
            return
        words = line.text
        for note in SPEECH_NOTES if line.kind == "speech" and not line.live else ():
            words = words.replace(note, tr(note))
        if line.kind == "speech" and line.alert:
            words = "★  " + words
        line.layout, height = self._lay_out(words, font, width)
        line.small = []
        for text, role in line.notes:
            layout, more = self._lay_out(text if role == "second" else tr(text), self._note_font(role), width)
            line.small.append((layout, height + 3))
            height += more + 3
        height += self._tag_height(line, gutter)
        # While someone talks, the text may get shorter for a moment. Keep the space, so nothing bounces.
        line.height = max(height, line.height) if line.live and not fresh else height

    @staticmethod
    def _lay_out(text: str, font: QFont, width: float) -> tuple[QTextLayout, float]:
        """The text in rows, and their height."""
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        option.setTextDirection(Qt.LayoutDirection.LayoutDirectionAuto)
        rtl = _reads_right_to_left(text)
        if "\u2028" in text:  # every part has its own direction, as with Arabic words and (English words) under them
            text = "\u2028".join(f"\u2068{part}\u2069" for part in text.split("\u2028"))
        layout = QTextLayout(text, font)
        layout.setTextOption(option)
        layout.beginLayout()
        y, step = 0.0, QFontMetrics(font).height() * 1.04
        while (row := layout.createLine()).isValid():
            row.setLineWidth(width)
            row.setPosition(QPointF(0, y))
            y += max(step, row.height())
        layout.endLayout()
        if rtl:  # keep the rows even on the right, but near the language tag
            rows = [layout.lineAt(index) for index in range(layout.lineCount())]
            widest = max(row.naturalTextWidth() for row in rows)
            for row in rows:
                row.setPosition(QPointF(widest - row.naturalTextWidth(), row.y()))
        return layout, y

    @staticmethod
    def _sound_words(line: _Line) -> str:
        return tr(line.text) + (f"  ×{line.count}" if line.count > 1 else "")

    def _sound_widths(self, line: _Line, size: int) -> tuple[int, int]:
        """Width of the emoji with the space after it, and of the words."""
        emoji = QFontMetrics(_font(size, families=EMOJI_FONT)).horizontalAdvance(line.emoji) + 10 if line.emoji else 0
        return emoji, QFontMetrics(_font(size, QFont.Weight.Bold)).horizontalAdvance(self._sound_words(line))

    def _tag_text(self, line: _Line) -> str:
        return tr(line.tag) if line.kind == "you" or self.show_language else ""

    def _tag_height(self, line: _Line, gutter: float) -> float:
        return 0.0 if gutter or not self._tag_text(line) else QFontMetrics(self._tag_font()).height() + 2

    def _place(self, changed: Sequence[_Line], fresh: bool = False) -> None:
        """Measure the changed lines, then put everything in its place."""
        for line in changed:
            self._measure(line, fresh)
        self._make_dock()
        gap, pad = self.font_px * self.GAP, 14.0
        y = pad
        for line in self._lines:
            line.top = y
            y += line.height + gap
        content = y - gap + pad if self._lines else 0
        room = self.viewport().height()
        highest = max(0, math.ceil(content - room))
        if highest == 0 and not self.following:
            self.follow()
            return
        value = highest
        if not self.following and self._anchor:
            value = round(self._anchor[0].top + self._anchor[1])
        bar = self.verticalScrollBar()
        self._placing = True
        bar.setPageStep(room)
        bar.setRange(0, highest)
        bar.setValue(value)
        self._placing = False
        # With few lines the newest one still sits at the bottom, where the eyes already are.
        self._offset = max(0.0, room - content)
        self._place_buttons()
        self.viewport().update()

    def _make_dock(self) -> None:
        """Make room for the buttons on the side where that moves no text: following keeps the
        bottom edge in place, reading older lines keeps the top edge."""
        top = self.following and bool(self._selected or self._cleared)
        margins = QMargins(0, self.DOCK if top else 0, 0, 0 if self.following else self.DOCK)
        if margins != self.viewportMargins():
            self.setViewportMargins(margins)

    def _y(self, line: _Line) -> float:
        return line.top + self._offset - self.verticalScrollBar().value()

    def _place_buttons(self) -> None:
        unseen = sum(line.unseen for line in self._lines)
        line = self._selected
        language = line.tag if line and self._answer_code() else ""
        fix = "Listening" if line and line.text == UNCLEAR else "Fix a word"
        if self.fix.accessibleName() != tr(fix):
            self.fix.setAccessibleName(fix)
            _set_button_icon(self.fix, "settings" if fix == "Listening" else "edit")
        shown = {self.newest: not self.following, self.copy: line is not None, self.answer: bool(language),
                 self.fix: bool(line and line.kind == "speech" and (line.original or line.text == UNCLEAR)),
                 self.undo: bool(self._cleared) and line is None}
        buttons = [button for button, on in shown.items() if on]
        reply = f"Reply in {language}" if language else ""
        self.answer.setAccessibleName(reply)
        newest, copy = "Newest" + (f"  ·  {unseen} new" if unseen else ""), "Copied" if self._copied else "Copy this line"
        # Shorter words, one button after the other, until all of them fit.
        for least, *texts in ((180, newest, copy, reply, fix),
                              (0, newest, copy, reply, fix),
                              (0, "Newest", copy.split()[0], reply, fix),
                              (0, "Newest", copy.split()[0], "Reply", fix),
                              (0, "Newest", copy.split()[0], "Reply", ""),
                              (0, "", "", "Reply", ""),
                              (0, "", "", "", "")):
            for button, text in zip((self.newest, self.copy, self.answer, self.fix), texts):
                button.setText(text)
            for button in shown:
                button.resize(max(button.sizeHint().width(), least), self.DOCK - 16)
            width = sum(button.width() for button in buttons) + 12 * (len(buttons) - 1)
            if width <= self.width() - 16:
                break
        for button, on in shown.items():
            button.setVisible(on)
        x = (self.width() - width) // 2
        y = 8 if self.following else self.height() - self.DOCK + 8
        for button in buttons:
            button.move(x, y)
            x += button.width() + 12

    def resizeEvent(self, event: QResizeEvent) -> None:
        moved, self._top = self.y() - self._top, self.y()
        if event.size().width() != event.oldSize().width():
            self._place(self._lines, fresh=True)
            return
        if moved and self._anchor:  # a bar came or went above the captions: the words being read stay where they are
            self._anchor = (self._anchor[0], self._anchor[1] + moved)
        self._place([])

    # ---- scrolling and tapping

    def follow(self) -> None:
        self.following = True
        self._anchor = None
        for line in self._lines:
            line.unseen = False
        self._place([])

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        self.viewport().update()
        if self._placing:
            return
        bar = self.verticalScrollBar()
        if bar.value() >= bar.maximum() - 4:
            self.follow()
            return
        first = next((l for l in self._lines if l.top + l.height > bar.value()), None)
        self._anchor = (first, bar.value() - first.top) if first else None
        self.following = False
        self._place([])

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = event.position().toPoint().y()
            self._dragging = False

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._press is not None:
            y, bar = event.position().toPoint().y(), self.verticalScrollBar()
            self._dragging = self._dragging or abs(y - self._press) > DragScroll.SLACK
            if self._dragging:
                # Step by step: the bar also moves by itself when captions come in or old ones are dropped.
                moved, self._press = y - self._press, y
                bar.setValue(bar.value() - moved)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._press is not None and not self._dragging:
            y = event.position().y()
            hit = next((l for l in self._lines if self._y(l) - 6 <= y <= self._y(l) + l.height + 6), None)
            self._select(None if hit is self._selected else hit)
        self._press = None

    def _select(self, line: _Line | None) -> None:
        self._selected, self._copied = line, False
        if line:
            self._deselect_timer.start()
        else:
            self._deselect_timer.stop()
        self._place([])

    def _copy(self) -> None:
        if self._selected:
            QGuiApplication.clipboard().setText(self._selected.copied().replace("\u2028", "\n"))
            self._copied = True
            self._place_buttons()
            self._deselect_timer.start(1500)

    def _answer_code(self) -> str:
        line = self._selected
        return self.can_answer(line.tag) if line and line.kind == "speech" else ""

    def _fix(self) -> None:
        if line := self._selected:
            self._select(None)
            if line.original:
                self.fix_word.emit(line.original)
            else:
                self.listening.emit()

    def _answer(self) -> None:
        code = self._answer_code()
        self._select(None)
        if code:
            self.answer_in.emit(code)

    # ---- drawing

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self.viewport())
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        painter.fillRect(event.rect(), QColor(BACKGROUND))
        if not self._lines:
            self._paint_help(painter)
        for line in self._lines:
            y = self._y(line)
            if y + line.height >= event.rect().top() and y <= event.rect().bottom():
                self._paint_line(painter, line, y)
        painter.end()

    def _paint_line(self, painter: QPainter, line: _Line, y: float) -> None:
        gutter, left, width = self._column()
        called = line.kind == "speech" and line.alert
        if called:
            painter.fillRect(QRectF(0, y - 4, self.viewport().width(), line.height + 8), QColor(WARN_BACK))
        if line is self._selected:
            painter.setPen(QPen(QColor(ACCENT), 2))
            painter.setBrush(QColor(RAISED))
            painter.drawRoundedRect(QRectF(5, y - 5, self.viewport().width() - 8, line.height + 10), 12, 12)
        if line.kind == "sound":
            self._paint_sound(painter, line, left, y, width)
            return
        if line.live or called:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(WARN if called else ACCENT))
            painter.drawRoundedRect(QRectF(4, y + 3, 4, line.height - 6), 2, 2)
        you = WARN if line.alert else YOU
        color = WARN if called else LIVE if line.live else you if line.kind == "you" else TEXT
        tag, above = self._tag_text(line), self._tag_height(line, gutter)
        if tag:
            font = self._tag_font()
            metrics = QFontMetrics(font)
            painter.setFont(font)
            painter.setPen(QColor(you if line.kind == "you" else ACCENT))
            if above:
                box = QRectF(left, y, width, above)
            else:
                box = QRectF(left - gutter, y, gutter - 14, QFontMetrics(_font(self.font_px)).height())
            tag = metrics.elidedText(tag, Qt.TextElideMode.ElideRight, int(box.width()))
            painter.drawText(box, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, tag)
        painter.setPen(QColor(color))
        if line.layout:
            newest = QTextLayout.FormatRange()
            newest.start, newest.length = len(line.layout.text()) - line.tail, line.tail
            newest.format.setForeground(QColor(NEWEST))
            line.layout.draw(painter, QPointF(left, y + above), [newest] if line.live and line.tail else [])
        for (layout, place), (_, role) in zip(line.small, line.notes):
            second = you if line.kind == "you" else LIVE if line.live else self.ROLES["second"]
            painter.setPen(QColor(second if role == "second" else self.ROLES[role]))
            layout.draw(painter, QPointF(left, y + above + place))

    def _paint_sound(self, painter: QPainter, line: _Line, left: float, y: float, width: float) -> None:
        font, emoji_font = _font(line.size, QFont.Weight.Bold), _font(line.size, families=EMOJI_FONT)
        emoji_width, _ = self._sound_widths(line, line.size)
        words = QFontMetrics(font).elidedText(self._sound_words(line), Qt.TextElideMode.ElideRight,
                                              int(width - emoji_width - 32))
        box = QRectF(left, y, emoji_width + QFontMetrics(font).horizontalAdvance(words) + 32, line.height)
        painter.setPen(QPen(QColor(BAD if line.alert else WARN), 2))
        painter.setBrush(QColor(BAD_BACK if line.alert else WARN_BACK))
        painter.drawRoundedRect(box.adjusted(1, 1, -1, -1), box.height() / 2 - 1, box.height() / 2 - 1)
        painter.setFont(emoji_font)
        painter.setPen(QColor(TEXT))
        middle = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        painter.drawText(box.adjusted(16, 0, 0, 0), middle, line.emoji)
        painter.setFont(font)
        painter.setPen(QColor(TEXT if line.alert else "#FFDC8A"))
        painter.drawText(box.adjusted(16 + emoji_width, 0, 0, 0), middle, words)

    def _paint_help(self, painter: QPainter) -> None:
        area = QRectF(self.viewport().rect()).adjusted(24, 16, -24, -16)
        title, first, second = map(tr, self.HELP if self.captions else self.HELP_OFF)
        parts = [
            (ICONS["message"], _icon_font(52), ACCENT, 18.0),
            (title, _font(min(self.font_px, 32) * 1.05, QFont.Weight.Bold), TEXT, 10.0),
            (first,
             _font(min(self.font_px, 28) * 0.8, QFont.Weight.Normal), DIM, 10.0),
            (second,
             _font(min(self.font_px, 28) * 0.8, QFont.Weight.Normal), DIM, 0.0),
        ]
        flags = Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap
        width = min(area.width(), 640.0)
        sizes = [QFontMetrics(font).boundingRect(QRect(0, 0, int(width), 4000), flags.value, text).height()
                 for text, font, _, _ in parts]
        while len(parts) > 1 and sum(sizes) + sum(part[3] for part in parts) > area.height():
            drop = 0 if len(parts) == 4 else -1  # first the picture, then the extra sentences
            parts.pop(drop)
            sizes.pop(drop)
        y = area.center().y() - (sum(sizes) + sum(part[3] for part in parts)) / 2
        for (text, font, color, gap), height in zip(parts, sizes):
            painter.setFont(font)
            painter.setPen(QColor(color))
            painter.drawText(QRectF(area.center().x() - width / 2, y, width, height + 4), flags.value, text)
            y += height + gap


# ---------------------------------------------------------------- status

class LevelMeter(Worded, QWidget):
    """The last seconds of sound as moving bars, so the rhythm of a voice can be seen."""

    STEP = 7     # pixels for one bar
    HOLD = 0.3   # seconds that a level counts when no newer one comes

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(40)
        self.setMinimumWidth(84)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Sound level")
        self._bars: deque[float] = deque([0.0] * 60, maxlen=60)
        self._level = 0.0
        self._heard = 0.0
        self.muted = False
        self._timer = QTimer(self, interval=60)
        self._timer.timeout.connect(self._tick)

    def set_level(self, level: float) -> None:
        """`level` is how much of the meter to fill, 0..1, so it is best based on decibels."""
        if self.muted or math.isnan(level):
            return
        self._level = min(max(level, 0.0), 1.0)
        self._heard = time.monotonic()
        if self._level > 0 and not self._timer.isActive():
            self._timer.start()

    def set_muted(self, muted: bool) -> None:
        self.muted = muted
        self._level = 0.0
        self._bars.extend([0.0] * 60)
        self.update()

    def shown(self) -> list[float]:
        return list(self._bars)

    def _tick(self) -> None:
        if time.monotonic() - self._heard > self.HOLD:
            self._level = 0.0  # no more levels come in: the bars run out instead of freezing
        self._bars.append(self._level)
        if not any(self._bars):
            self._timer.stop()
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        count = min(self.width() // self.STEP, len(self._bars))
        middle = self.height() / 2
        for index, level in enumerate(list(self._bars)[-count:]):
            height = 4 + level * (self.height() - 8)
            painter.setBrush(QColor(GOOD if level > 0.02 else "#4A5A78"))
            painter.drawRoundedRect(QRectF(index * self.STEP, middle - height / 2, 4, height), 2, 2)
        painter.end()


class StatusLight(QWidget):
    """The dot. Its shape changes too, not only its colour."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(28, 40)
        self.state = "waiting"

    def set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        middle = QPointF(self.width() / 2, self.height() / 2)
        if self.state == "error":
            _paint_warning(painter, QRectF(0, 0, self.width(), self.height()), BAD)
        elif self.state == "paused":
            painter.setPen(QPen(QColor(WARN), 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            for x in (middle.x() - 5, middle.x() + 5):
                painter.drawLine(QPointF(x, middle.y() - 7), QPointF(x, middle.y() + 7))
        elif self.state in ("waiting", "off"):
            painter.setPen(QPen(QColor(WARN if self.state == "waiting" else DIM), 4))
            painter.drawEllipse(middle, 7, 7)
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            if self.state == "talking":
                painter.setBrush(QColor(74, 222, 128, 90))
                painter.drawEllipse(middle, 14, 14)
            painter.setBrush(QColor(GOOD))
            painter.drawEllipse(middle, 8, 8)
        painter.end()


class FitLabel(QLabel):
    """One row of text that never makes the window wider, ends in "…" when it does not fit,
    and tells when its own width changes."""

    resized = Signal()

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setMinimumWidth(1)
        self.newest = False  # True: a text that does not fit loses its start, not its end
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.resized.emit()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setFont(self.font())
        painter.setPen(self.palette().color(self.foregroundRole()))
        side = Qt.TextElideMode.ElideLeft if self.newest else Qt.TextElideMode.ElideRight
        words = self.fontMetrics().elidedText(self.text(), side, self.width())
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, words)
        painter.end()


class StatusBar(QFrame):
    arranged = Signal()  # it has more or fewer rows now

    STATES = ("Someone is talking", "Captions are off")  # the longest words that stand there often

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("bar")
        self.light = StatusLight()
        self.words = FitLabel("Starting")
        self.words.setStyleSheet("font-size: 19px; font-weight: 600;")
        self.source = FitLabel("")
        self.source.setStyleSheet(f"font-size: 15px; color: {DIM};")
        self.meter = LevelMeter()
        self.language = _button("English")  # of the captions
        self.language.setObjectName("choice")
        self.language.setAccessibleName("Caption language")
        self._codes: list[str] = []
        self._narrow = self._two_rows = False
        self.pause = _button("Pause", "pause")
        self.pause.setCheckable(True)
        self.clear = _button("Clear", "clear")
        self.settings = _button("Settings", "settings")

        texts = QVBoxLayout()
        texts.setSpacing(0)
        texts.addWidget(self.words)
        texts.addWidget(self.source)
        status = QHBoxLayout()
        status.setSpacing(10)
        status.addWidget(self.light)
        status.addLayout(texts, 3)
        status.addWidget(self.meter, 2)
        status.addWidget(self.language)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        for button in (self.pause, self.clear, self.settings):
            buttons.addWidget(button, 1)
        self._box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._box.setContentsMargins(14, 8, 10, 8)
        self._box.setSpacing(12)
        self._box.addLayout(status, 1)
        self._box.addLayout(buttons)

    def set_languages(self, codes: list[str]) -> None:
        """The languages of the captions now, for the button that changes them."""
        self._codes = codes
        self.language.setAccessibleDescription(" + ".join(_names(codes)))
        self._arrange()

    def set_narrow(self, narrow: bool) -> None:
        self._narrow = narrow
        self._arrange()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._arrange()

    def _arrange(self) -> None:
        """One row when everything fits in it, else the three buttons get a row of their own."""
        buttons = self.pause, self.clear, self.settings
        state = max(QFontMetrics(_font(19)).horizontalAdvance(tr(words)) for words in self.STATES) + 1
        for button in buttons:
            button.setIconSize(QSize(26, 20))
        beside = sum(button.sizeHint().width() for button in buttons) + 2 * 8 + 12  # the buttons and the gaps
        room = self.width() - 24 - self.light.width() - 3 * 10  # for the words, the sound bars and the languages
        self.language.setText(self._signs())
        self.language.setIcon(QIcon())
        narrow = self._narrow or room - beside < state + 84 + self.language.sizeHint().width()
        directions = QBoxLayout.Direction
        self._box.setDirection(directions.TopToBottom if narrow else directions.LeftToRight)
        self._box.setSpacing(6 if narrow else 12)
        # The words of some languages are long. Then the smallest window has no room for the signs beside them.
        if narrow and sum(button.sizeHint().width() for button in buttons) > SMALLEST - 40:
            for button in buttons:
                button.setIconSize(QSize(0, 0))
        self.meter.setMinimumWidth(56 if narrow else 84)
        room -= self.meter.minimumWidth() + (0 if narrow else beside)
        self._show_languages(room - state)
        self.words.setMinimumWidth(max(1, min(state, room - self.language.sizeHint().width())))  # before the sound bars
        if narrow != self._two_rows:
            self._two_rows = narrow
            self.arranged.emit()

    def _signs(self) -> str:
        return Raw("\n+ ".join(code.upper() for code in self._codes))

    def _show_languages(self, room: int) -> None:
        """Their names, or "EN" when the words beside the button need the room."""
        names = "\n+ ".join(_names(self._codes))
        for text, icon in ((names, "language"), (names, ""), (self._signs(), "")):
            self.language.setText(text)
            self.language.setIcon(_icon(icon, TEXT, space=6) if icon else QIcon())
            if self.language.sizeHint().width() <= room:
                break

    def room_for(self, text: str) -> bool:
        return QFontMetrics(_font(19)).horizontalAdvance(tr(text)) <= self.words.width()


class WarningIcon(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(32, 32)
        self.color = BAD

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        _paint_warning(painter, QRectF(self.rect()), self.color)
        painter.end()


class Banner(QFrame):
    """A problem, or something to wait for that needs a whole sentence."""

    def __init__(self) -> None:
        super().__init__()
        self._icon = WarningIcon()
        self._text = _label("", "", wrap=True)
        box = QHBoxLayout(self)
        box.setContentsMargins(12, 10, 16, 10)
        box.setSpacing(12)
        box.addWidget(self._icon)
        box.addWidget(self._text, 1)
        self.hide()

    def text(self) -> str:
        return self._text.text() if not self.isHidden() else ""

    def show_message(self, text: str, error: bool) -> None:
        edge, back = (BAD, BAD_BACK) if error else (WARN, WARN_BACK)
        self.setStyleSheet(f"Banner {{ background: {back}; border-left: 6px solid {edge}; }}"
                           f"QLabel {{ font-size: 18px; font-weight: 600; }}")
        self._icon.color = edge
        self._text.setText(text)
        self.setVisible(bool(text))


@dataclass(frozen=True)
class _Update:
    """What the window shows about a new version."""

    state: str = ""  # as in updater.UpdateStatus, "" when there is nothing to say
    version: str = ""
    notes: str = ""
    percent: int = 0
    message: str = ""
    size: int = 0    # bytes to download


class UpdatePanel(QFrame):
    """What is known about a new version, with the buttons for it. The main page, the page
    "What is new" and the settings have one each."""

    pressed = Signal(str)  # name of the button

    GAP = 8
    SETTLE = 1000  # milliseconds in which new buttons do nothing
    NAMES = {"update": "Update", "restart": "Restart now", "cancel": "Cancel", "ignore": "Ignore", "later": "Later",
             "close": "Close", "notes": "What is new"}

    def __init__(self) -> None:
        super().__init__()
        self.words = _label("", "", wrap=True)
        self.icon = WarningIcon()
        self.icon.color = WARN
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)  # the words have the number
        self.buttons: dict[str, QPushButton] = {}
        self._texts = QWidget()
        texts = QVBoxLayout(self._texts)
        texts.setContentsMargins(0, 0, 0, 0)
        texts.setSpacing(8)
        texts.addWidget(self.words)
        texts.addWidget(self.progress)
        self._row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._row.setSpacing(self.GAP)
        for name, text in self.NAMES.items():
            button = self.buttons[name] = _button(text, primary=name in ("update", "restart"))
            if name == "notes":
                button.setObjectName("quiet")
            button.clicked.connect(lambda _=False, name=name: self.pressed.emit(name))
            self._row.addWidget(button, 1)
        # In a very low window one button stands for everything, or no caption would fit.
        self.more = _button("", "next")
        self.more.setLayoutDirection(Qt.LayoutDirection.RightToLeft)  # the arrow comes after the words
        self.more.clicked.connect(lambda: self.pressed.emit("notes"))
        self._box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._box.setContentsMargins(16, 8, 12, 8)
        self._box.setSpacing(self.GAP)
        top = QHBoxLayout()
        top.setSpacing(12)
        top.addWidget(self.icon)
        top.addWidget(self._texts, 1)
        self._box.addLayout(top, 1)
        self._box.addLayout(self._row)
        self._box.addWidget(self.more, 1)
        self._settle = QTimer(self, interval=self.SETTLE, singleShot=True)
        self._settle.timeout.connect(self._ready)
        self._names: Sequence[str] = ()
        self.small = self._problem = False
        self.tell("", "", ())

    def tell(self, words: str, short: str, names: Sequence[str], percent: int | None = None,
             problem: bool = False) -> None:
        new = [name for name in names if name not in self._names]
        if new and self._names and self.isVisible():
            # "Restart now" can come where "Cancel" was, and a click for the old button can be on its way.
            for name in new:
                self.buttons[name].setEnabled(False)
            if self.window().focusWidget() in self.buttons.values():
                self.setFocus()  # keeps the place of the keyboard until then
            self._settle.start()
        self._names = names
        if problem != self._problem:
            self._problem = problem
            self.setProperty("problem", problem)
            self.style().polish(self)
        self.words.setText(words)
        self.more.setText(short + "  ")
        self.more.setAccessibleName(short)
        self.progress.setValue(percent or 0)
        self.progress.setVisible(percent is not None)
        self._arrange()

    def _ready(self) -> None:
        for button in self.buttons.values():
            button.setEnabled(True)
        if self._names and self.window().focusWidget() is self:
            self.buttons[self._names[0]].setFocus()

    def fit(self, width: int, small: bool) -> None:
        """Get ready for this width before it is shown, so that it appears in its final place."""
        self.small = small
        self._arrange(width)

    def full_height(self, width: int) -> int:
        """Height at this width when nothing is left out."""
        margins = self._box.contentsMargins()
        room = width - margins.left() - margins.right()
        across, stacked, side = self._ways(room)
        words = self.words.heightForWidth((room - side - 2 * self.GAP if across else room) - 44 * self._problem)
        words += 0 if self.progress.isHidden() else self.progress.sizeHint().height() + 8
        buttons = (TARGET + self.GAP) * (len(self._names) if stacked else bool(self._names)) - self.GAP
        return (max(words, buttons) if across else words + self.GAP + buttons) + margins.top() + margins.bottom()

    def _ways(self, room: int) -> tuple[bool, bool, int]:
        """Are the buttons beside the words, are they under each other, and how wide are they together?"""
        side = sum(self.buttons[name].sizeHint().width() + self.GAP for name in self._names) - self.GAP
        words = min(self.words.fontMetrics().horizontalAdvance(self.words.text()) + 2, 240)
        return room - side - 2 * self.GAP >= words, side > room, side

    def _arrange(self, width: int = 0) -> None:
        directions = QBoxLayout.Direction
        margins = self._box.contentsMargins()
        across, stacked, _ = self._ways((width or self.width()) - margins.left() - margins.right())
        self._box.setDirection(directions.LeftToRight if across else directions.TopToBottom)
        self._box.setSpacing(2 * self.GAP if across else self.GAP)
        self._row.setDirection(directions.TopToBottom if stacked else directions.LeftToRight)
        self._texts.setVisible(not self.small)
        self.icon.setVisible(self._problem and not self.small)
        self.more.setVisible(self.small)
        for name, button in self.buttons.items():
            button.setVisible(name in self._names and not self.small)

    def resizeEvent(self, event: QResizeEvent) -> None:
        if event.size().width() != event.oldSize().width():
            self._arrange()


# ---------------------------------------------------------------- reply box

class SpeakBar(QFrame):
    """The microphone button, and what the program hears from the person who uses it."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("bar")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.button = _button("Speak", "microphone")
        self.button.setCheckable(True)
        self.words = FitLabel("")
        self.meter = LevelMeter()
        self.meter.setAccessibleName("Sound level of your microphone")
        self.meter.setMaximumWidth(120)
        self._box = QGridLayout(self)
        self._box.setContentsMargins(12, 10, 14, 0)
        self._box.setHorizontalSpacing(12)
        self._box.setVerticalSpacing(4)
        self.set_narrow(False)
        self.show_on(False)

    def set_narrow(self, narrow: bool) -> None:
        """In a narrow window the words get a row of their own."""
        places = ((0, 0, 1), (1, 0, 2), (0, 1, 1)) if narrow else ((0, 0, 1), (0, 1, 1), (0, 2, 1))
        for widget, (row, column, columns) in zip((self.button, self.words, self.meter), places):
            self._box.removeWidget(widget)
            self._box.addWidget(widget, row, column, 1, columns)
        for column in range(3):
            self._box.setColumnStretch(column, column == 1)
        self.meter.setMinimumWidth(84 if narrow else 120)

    def show_on(self, on: bool) -> None:
        self.button.setText("Microphone on" if on else "Speak")
        self.button.setAccessibleName("Turn the microphone off" if on else "Turn the microphone on")
        self.button.setProperty("primary", on)
        _set_button_icon(self.button, "microphone")
        self.button.style().polish(self.button)
        self.meter.set_muted(not on)
        self.meter.setVisible(on)

    def tell(self, words: str, color: str, newest: bool = False) -> None:
        self.words.newest = newest
        self.words.setStyleSheet(f"font-size: 17px; font-weight: 600; color: {color};")
        self.words.setText(words)
        self.words.setAccessibleName(words)


class ReplyEdit(QPlainTextEdit):
    """Grows from one to three rows. Enter sends, Shift+Enter starts a new row."""

    send = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setFont(_font(19, QFont.Weight.Normal))
        self.setPlaceholderText("Type a reply")
        self.setAccessibleName("Reply")
        self.setTabChangesFocus(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # A space at the end of a full row counts as too wide. Without this the text would slip to the left.
        sideways = self.horizontalScrollBar()
        sideways.rangeChanged.connect(lambda: sideways.setRange(0, 0))
        self.document().setDocumentMargin(0)
        self.document().documentLayout().documentSizeChanged.connect(self._fit)
        self._fit()

    def _fit(self, *_: object) -> None:
        rows = min(max(int(self.document().size().height()), 1), 3)
        row = QFontMetrics(_font(19, QFont.Weight.Normal)).lineSpacing()
        # The style sheet has no top padding, so the text is centred here.
        space = max(TARGET + 4 - 4 - row, 0) // 2
        self.setViewportMargins(0, space, 0, space if self.document().size().height() > rows else 0)
        self.setFixedHeight(rows * row + 2 * space + 4)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        shift = event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not shift:
            self.send.emit()
        else:
            super().keyPressEvent(event)


class ReplyBar(QFrame):
    say = Signal(str)
    typing = Signal(bool)
    arranged = Signal()  # it has more or fewer rows now

    BEFORE = "before translation"

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("bar")
        self.edit = ReplyEdit()
        self.counter = _label("", "counter")
        self.button = _button("Send to VRChat", "send", primary=True)
        self.phrases = _button("Phrases", "message")
        self.phrases.setMinimumHeight(TARGET + 4)
        self._words = QWidget()  # the reply box and the button for ready sentences
        words = QHBoxLayout(self._words)
        words.setContentsMargins(0, 0, 0, 0)
        words.setSpacing(12)
        words.addWidget(self.edit, 1)
        words.addWidget(self.phrases)
        self.language = _button("Translate: off", "language")
        self.language.setObjectName("choice")
        for button in (self.button, self.language):
            button.setMinimumHeight(TARGET + 4)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)  # a low window takes nothing from it
        self._names: list[str] = []  # of the languages that the words go to
        self._once = False           # only the next reply goes there
        self._limit = CHAT_LIMIT
        self._rows = 0
        self._typing = False
        self._idle = QTimer(self, interval=5000, singleShot=True)
        self._idle.timeout.connect(lambda: self._set_typing(False))
        self.edit.textChanged.connect(self._changed)
        self.edit.send.connect(self._send)
        self.came = 0.0  # when the person came back from the page with the sentences
        self.button.clicked.connect(lambda: self._send() if time.monotonic() - self.came >= DOUBLE_PRESS else None)

        self._box = QGridLayout(self)
        self._box.setContentsMargins(12, 10, 10, 10)
        self._box.setHorizontalSpacing(12)
        self._box.setVerticalSpacing(6)
        self._arrange()
        self._changed()
        QWidget.setTabOrder(self.edit, self.button)
        QWidget.setTabOrder(self.button, self.phrases)
        QWidget.setTabOrder(self.phrases, self.language)

    def set_languages(self, names: list[str], once: bool = False, broken: bool = False) -> None:
        """Show what happens to the words. Without names they are sent as they are.

        `once`: only the next reply goes there. `broken`: VRChat does not show these letters well.
        """
        self._names, self._once = names, once
        self.edit.setPlaceholderText("May break in VRChat" if once and broken else
                                     f"Reply in {names[0]}" if once else "Type a reply")
        count = max(len(names), 1)
        self._limit = (CHAT_LIMIT - 3 * (count - 1)) // count  # each one after the first needs a new row and brackets
        self.language.setAccessibleName((f"To {' + '.join(names)}" if names else "Translate: off")
                                        + ", only the next reply. Press to cancel" * once)
        self._arrange()
        self._changed()

    def _arrange(self) -> None:
        """One row while the reply box keeps a good width in it, else two, and three in a narrow window."""
        def width(text: str, pixels: int) -> int:
            return QFontMetrics(_font(pixels)).horizontalAdvance(tr(text))

        room, gap = self.width() - 22, self._box.horizontalSpacing()
        choice, others = f"To {self._names[0]}" if self._names else "Translate: off", self._names[1:]
        # Two rows, so that the longest names fit.
        self.language.setText(choice + ("\nOnce  ·  Cancel" if self._once else
                                        "\n+ " + " + ".join(others) if others else ""))
        if len(others) > 1 and self.language.sizeHint().width() > room - gap - width("Send", 17) - 66:
            self.language.setText(f"{choice}\n+ {len(others)} languages")
        language, send = self.language.sizeHint().width(), width("Send to VRChat", 17) + 66  # icon, padding, border
        counter = max(width(text, 16) for text in (
            f"{REPLY_LIMIT} / {self._limit}", "Too long", *((self.BEFORE, "May be split") if self._names else ("Will be split",)))) + 4
        together = language + send + counter + 2 * gap
        spare = room - together - 2 * gap - self.phrases.sizeHint().width()
        saved = width("Send to VRChat", 17) - width("Send", 17)
        rows = 1 if spare + saved >= 300 else 2 if room >= together else 3
        if rows == 3 and room < language + width("Send", 17) + 66 + gap:
            rows = 4    # the languages have a row of their own
        beside = {3: language, 4: counter}.get(rows, 0)
        short = rows == 1 and spare < 300 or rows > 2 and room < beside + send + gap
        self.button.setText("Send" if short else "Send to VRChat")
        self.counter.setMinimumWidth(counter if self._names else 0)
        if rows == self._rows:
            self._changed()
            return
        self._rows = rows
        places = {1: ((0, 1, 1), (0, 0, 1), (0, 2, 1), (0, 3, 1)),   # row, column, columns of each part
                  2: ((0, 0, 3), (1, 0, 1), (1, 1, 1), (1, 2, 1)),
                  3: ((0, 0, 2), (2, 0, 1), (1, 0, 2), (2, 1, 1)),
                  4: ((0, 0, 2), (2, 0, 2), (1, 0, 1), (1, 1, 1))}[rows]
        for widget, (row, column, columns) in zip((self._words, self.language, self.counter, self.button), places):
            self._box.removeWidget(widget)
            self._box.addWidget(widget, row, column, 1, columns)
        for column in range(4):
            self._box.setColumnStretch(column, column == (0 if rows > 2 else 1))
        self._changed()
        self.arranged.emit()

    def resizeEvent(self, event: QResizeEvent) -> None:
        if event.size().width() != event.oldSize().width():
            self._arrange()

    def add(self, words: str) -> None:
        """Put spoken words behind the ones that are there, so that the person can change them before sending."""
        cursor = self.edit.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertText(" " * bool(self._text()) + words)
        self.edit.setTextCursor(cursor)

    def _text(self) -> str:
        return self.edit.toPlainText().strip()

    def _changed(self) -> None:
        length = len(self._text().encode("utf-16-le", "surrogatepass")) // 2  # as VRChat counts: an emoji is two
        over = length > self._limit
        self._too_long = length > REPLY_LIMIT  # it would fill the chatbox for minutes
        # A translation can be shorter or longer than the words here.
        split = "" if not over else "May be split" if self._names else "Will be split"
        notes = [f"{length} / {self._limit}", self.BEFORE if self._names else "",
                 "Too long" if self._too_long else split]
        line = "  ·  ".join(filter(None, notes))
        beside = (self.button,) if self._rows == 4 else (self.language, self.button)
        room = self.width() - 52 - sum(button.sizeHint().width() for button in beside)
        flat = self._rows == 3 or self._rows > 1 and QFontMetrics(_font(16)).horizontalAdvance(tr(line)) <= room
        self.counter.setText(line if flat else "\n".join(filter(None, notes)))
        if self.counter.property("over") != over:
            self.counter.setProperty("over", over)
            self.counter.style().polish(self.counter)
        self.button.setEnabled(length > 0 and not self._too_long)
        self._set_typing(length > 0)

    def _set_typing(self, on: bool) -> None:
        if on:
            self._idle.start()
        else:
            self._idle.stop()
        if on != self._typing:
            self._typing = on
            self.typing.emit(on)

    def _send(self) -> None:
        QGuiApplication.inputMethod().commit()  # a Korean or Japanese word that is still being put together
        text = self._text()
        if text and not self._too_long:
            self.edit.clear()
            self.say.emit(text)
        self.edit.setFocus()


# ---------------------------------------------------------------- settings

class Row(Worded, QAbstractButton):
    """A whole row to click: a switch, one of several choices, or a link to another page."""

    PAD = 16

    def __init__(self, kind: str, title: str, note: str = "", emoji: str = "", warning: bool = False) -> None:
        super().__init__()
        self.kind = kind  # "switch", "choice", "link" or "send", a button that sends its title
        self.title, self.note, self.emoji, self.warning = title, note, emoji, warning
        self.setCheckable(kind in ("switch", "choice"))
        self.setAccessibleName(title)
        self.setAccessibleDescription(note)
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def set_note(self, note: str) -> None:
        if note != self.note:
            self.note = note
            self.setAccessibleDescription(note)
            self.updateGeometry()
            self.update()

    def reword(self) -> None:
        super().reword()
        self.updateGeometry()
        self.update()

    def title_width(self) -> int:
        """How wide it is when the title stands in one line."""
        return QFontMetrics(_font(18)).horizontalAdvance(tr(self.title)) + sum(self._sides()) + 4

    def fits(self, wanted: str) -> bool:
        """Whether the title has these letters, in English or as it is shown."""
        return wanted in self.title.casefold() or wanted in tr(self.title).casefold()

    def _heights(self, width: int) -> tuple[int, int]:
        left, right = self._sides()
        box = QRect(0, 0, max(60, width - left - right), 4000)
        wrap = Qt.TextFlag.TextWordWrap.value
        title = QFontMetrics(_font(18)).boundingRect(box, wrap, tr(self.title)).height()
        note = QFontMetrics(self._note_font()).boundingRect(box, wrap, tr(self.note)).height() if self.note else 0
        return title, note

    def _note_font(self) -> QFont:
        return _font(16, QFont.Weight.DemiBold if self.warning else QFont.Weight.Normal)

    def _sides(self) -> tuple[int, int]:
        left = self.PAD + (40 if self.emoji else 0) + (40 if self.kind == "choice" else 0)
        return left, self.PAD + {"switch": 74 + self._state_width(), "choice": 0, "link": 34, "send": 34}[self.kind]

    @staticmethod
    def _state_width() -> int:
        """Room for "On" or "Off" beside the switch."""
        return max(38, *(QFontMetrics(_font(16)).horizontalAdvance(tr(state)) + 2 for state in ("On", "Off")))

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return max(sum(self._heights(width)) + 22, TARGET + 6)

    def sizeHint(self) -> QSize:
        return QSize(260, self.heightForWidth(self.width() if self.width() > 100 else 400))

    def minimumSizeHint(self) -> QSize:
        return QSize(160, TARGET + 6)

    def resizeEvent(self, event: QResizeEvent) -> None:
        if event.size().width() != event.oldSize().width():
            self.updateGeometry()  # the page forgets the height for the old width, or it ends with empty room

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            painter.setOpacity(0.45)
        frame = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        chosen = self.kind == "choice" and self.isChecked()
        solid = self.kind == "send"  # it looks like a button, because it is not a way to another page
        if chosen or solid or self.isDown() or self.hasFocus():
            edge = QColor(ACCENT) if chosen or self.hasFocus() else QColor(RAISED)
            painter.setPen(QPen(edge, 2))
            painter.setBrush(QColor(BORDER) if solid and self.isDown() else
                             QColor(RAISED) if chosen or solid or self.isDown() else Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(frame, 12, 12)

        left, right = self._sides()
        title_height, note_height = self._heights(self.width())
        y = (self.height() - title_height - note_height) // 2
        width = self.width() - left - right
        wrap = Qt.TextFlag.TextWordWrap.value
        painter.setFont(_font(18))
        painter.setPen(QColor(TEXT))
        painter.drawText(QRect(left, y, width, title_height + 2), wrap, tr(self.title))
        if self.note:
            painter.setFont(self._note_font())
            painter.setPen(QColor(WARN if self.warning else DIM))
            painter.drawText(QRect(left, y + title_height, width, note_height + 2), wrap, tr(self.note))
        middle = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        if self.emoji:
            painter.setPen(QColor(TEXT))
            painter.setFont(_font(24, families=EMOJI_FONT))
            painter.drawText(QRect(left - 40, 0, 40, self.height()), middle, self.emoji)
        if self.kind == "switch":
            self._paint_switch(painter)
        elif self.kind == "choice":
            self._paint_choice(painter)
        else:
            painter.setPen(QColor(ACCENT if solid else DIM))
            painter.setFont(_icon_font(20))
            painter.drawText(QRect(self.width() - self.PAD - 20, 0, 24, self.height()), middle,
                             ICONS["send" if solid else "next"])
        painter.end()

    def _paint_switch(self, painter: QPainter) -> None:
        on = self.isChecked()
        track = QRectF(self.width() - self.PAD - 56, self.height() / 2 - 15, 56, 30)
        painter.setPen(QPen(QColor(GOOD if on else "#7F8DA6"), 2))
        painter.setBrush(QColor(GOOD) if on else QColor(BACKGROUND))
        painter.drawRoundedRect(track, 15, 15)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(ON_ACCENT if on else "#C4CEDF"))
        painter.drawEllipse(QPointF(track.right() - 15 if on else track.left() + 15, track.center().y()), 9.5, 9.5)
        painter.setFont(_font(16))
        painter.setPen(QColor(GOOD if on else DIM))
        painter.drawText(QRectF(track.left() - 8 - self._state_width(), 0, self._state_width(), self.height()),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, tr("On" if on else "Off"))

    def _paint_choice(self, painter: QPainter) -> None:
        middle = QPointF(self.PAD + 13, self.height() / 2)
        painter.setPen(QPen(QColor(ACCENT if self.isChecked() else "#7F8DA6"), 2))
        painter.setBrush(QColor(ACCENT) if self.isChecked() else Qt.BrushStyle.NoBrush)
        painter.drawEllipse(middle, 13, 13)
        if self.isChecked():
            painter.setPen(QColor(ON_ACCENT))
            painter.setFont(_icon_font(16))
            painter.drawText(QRectF(middle.x() - 13, middle.y() - 13, 26, 26), Qt.AlignmentFlag.AlignCenter,
                             ICONS["check"])


class RowGrid(QWidget):
    """Rows side by side, in as many columns as fit."""

    def __init__(self, rows: Sequence[Row], column: int | None = 270) -> None:
        """`column`: how wide each one is at least, None for as wide as the longest title."""
        super().__init__()
        self._rows, self._column, self._columns = list(rows), column, 1
        self.sorted = False
        self._hidden: set[Row] = set()
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(4)
        self._arrange()

    def reword(self) -> None:
        """Names that stand in the order of the alphabet have another order in another language."""
        if self.sorted:
            self._rows.sort(key=lambda row: tr(row.title).casefold())
            self._arrange()
        elif self._column is None:
            self._fit()

    def show_these(self, rows: Sequence[Row]) -> None:
        """These rows in this order, and no others."""
        others = [row for row in self._rows if row not in rows]
        if [*rows, *others] != self._rows or set(others) != self._hidden:
            self._rows, self._hidden = [*rows, *others], set(others)
            self._arrange()
            self._fit()

    def show_only(self, rows: Sequence[Row]) -> None:
        self._hidden = set(self._rows) - set(rows)
        self._arrange()

    def _arrange(self) -> None:
        for row in self._rows:
            self._grid.removeWidget(row)
        for index, row in enumerate(row for row in self._rows if row not in self._hidden):
            self._grid.addWidget(row, index // self._columns, index % self._columns)
        for row in self._rows:
            row.setVisible(row not in self._hidden)
        # Empty columns count too, so that all grids on a page line up.
        for column in range(max(self._columns, self._grid.columnCount())):
            self._grid.setColumnStretch(column, 1 if column < self._columns else 0)

    def resizeEvent(self, event: QResizeEvent) -> None:
        self._fit()

    def _fit(self) -> None:
        column = self._column or max((row.title_width() for row in self._rows if row not in self._hidden), default=1)
        columns = max(1, (self.width() + self._grid.spacing()) // (column + self._grid.spacing()) if self._column is None
                      else self.width() // column)
        if columns != self._columns:
            self._columns = columns
            self._arrange()


class DragScroll(QObject):
    """Lets a page be dragged up and down like on a phone, also when the drag starts on a button."""

    SLACK = 14  # pixels: a VR laser pointer always shakes a little during a click

    def __init__(self, area: QScrollArea) -> None:
        super().__init__(area)
        self._bar = area.verticalScrollBar()
        self._start: tuple[float, int] | None = None
        self._dragging = False

    def watch(self, widget: QWidget) -> None:
        for each in (widget, *widget.findChildren(QWidget)):
            if not isinstance(each, QLineEdit):
                each.installEventFilter(self)

    def eventFilter(self, target: QObject, event: QEvent) -> bool:
        if not isinstance(event, QMouseEvent):
            return False
        y = event.globalPosition().y()
        if event.type() == QEvent.Type.MouseButtonPress:
            self._start, self._dragging = (y, self._bar.value()), False
        elif event.type() == QEvent.Type.MouseMove and self._start:
            if not self._dragging and abs(y - self._start[0]) > self.SLACK:
                self._dragging = True
                if isinstance(target, QAbstractButton):
                    target.setDown(False)
            if self._dragging:
                self._bar.setValue(round(self._start[1] + self._start[0] - y))
                return True
        elif event.type() == QEvent.Type.MouseButtonRelease:
            self._start = None
            if self._dragging:
                self._dragging = False
                return True
        return False


class Page(QWidget):
    """A page with a Back button, a title and a scrolling column of cards."""

    back = Signal()

    def __init__(self, title: str) -> None:
        super().__init__()
        self.setObjectName("page")
        self.header = QFrame()
        self.header.setObjectName("bar")
        self.header_box = QHBoxLayout(self.header)
        self.header_box.setContentsMargins(10, 8, 14, 8)
        self.header_box.setSpacing(14)
        button = _button("Back", "back", primary=True)
        button.clicked.connect(self.back)
        self.header_box.addWidget(button)
        self.header_box.addWidget(_label(title, "heading", wrap=True), 1)

        self.content = QWidget()
        self.column = QVBoxLayout(self.content)
        self.column.setContentsMargins(14, 14, 0, 20)
        self.column.setSpacing(14)
        self.area = _scroll_area(self.content)
        self._drag = DragScroll(self.area)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        box.addWidget(self.header)
        box.addWidget(self.area, 1)

    def card(self, title: str, note: str = "") -> QVBoxLayout:
        frame = QFrame()
        frame.setObjectName("card")
        box = QVBoxLayout(frame)
        box.setContentsMargins(6, 14, 6, 8)
        box.setSpacing(4)
        for text, name in ((title, "section"), (note, "note")):
            if text:
                label = _label(text, name, wrap=True)
                label.setContentsMargins(16, 0, 16, 4)
                box.addWidget(label)
        self.column.addWidget(frame)
        return box

    def finish(self) -> None:
        self.column.addStretch(1)
        self._drag.watch(self.content)

    def resizeEvent(self, event: QResizeEvent) -> None:
        # On a wide window the column stays a comfortable width, in the middle.
        side = max(14, (event.size().width() - 980) // 2)
        self.column.setContentsMargins(side, 14, max(0, side - 22), 20)


NOT_WELL = "VRChat may not show this language well."  # its chatbox breaks Arabic letters apart
AGAIN = "You chose this language above too, so it is shown once."


def _about(code: str, *notes: str) -> str:
    """The language of a row that opens a list, and what the person must know about it."""
    notes = tuple(filter(None, notes))
    return " ".join([CAPTION_LANGUAGES.get(code, "Not chosen yet") + "." * bool(notes), *notes])


class LanguagePage(Page):
    picked = Signal(str)

    def __init__(self, languages: dict[str, str], title: str = "Spoken language", *, first: str = "auto",
                 note: str = "Finds the language by itself", not_well: Collection[str] = ()) -> None:
        super().__init__(title)
        self._default = first  # its row stands above the others
        names = sorted(((name, code) for code, name in languages.items() if code not in ("auto", first)),
                       key=lambda pair: pair[0].casefold())
        self.rows = {first: Row("choice", "Auto" if first == "auto" else languages[first], note)}
        self.rows |= {code: Row("choice", name[:1].upper() + name[1:], NOT_WELL if code in not_well else "")
                      for name, code in names}
        for code, row in self.rows.items():
            row.clicked.connect(lambda _=False, code=code: self.picked.emit(code))
        self.search = QLineEdit()
        self.search.setPlaceholderText("Find a language")
        self.search.setAccessibleName("Find a language")
        self.search.textChanged.connect(self._filter)
        if first != "auto":
            # Keep search in reach even when the selected language is far down the list.
            search_bar = QHBoxLayout()
            search_bar.setContentsMargins(14, 12, 22, 8)
            search_bar.addWidget(self.search)
            self.layout().insertLayout(1, search_bar)
        else:
            self.column.addWidget(self.search)
        self.column.addWidget(self.rows[self._default])
        self._grid = RowGrid([row for code, row in self.rows.items() if code != self._default], 210)
        self._grid.sorted = True
        self._grid.reword()
        self.column.addWidget(self._grid)
        self._none = _label("No language with that name.", "note")
        self._none.hide()
        self.column.addWidget(self._none)
        self.finish()

    def open(self, current: str) -> None:
        """`current` is "" when nothing was chosen yet."""
        self.search.clear()
        selected = self.rows.get(current, self.rows[self._default])
        for row in self.rows.values():
            row.setChecked(row is selected and bool(current))
        QTimer.singleShot(0, lambda: self.area.ensureWidgetVisible(selected, 0, 80))

    def _filter(self, text: str) -> None:
        wanted = text.strip().casefold()
        found = [row for row in self.rows.values() if row.fits(wanted)]
        self.rows[self._default].setVisible(self.rows[self._default] in found)
        self._grid.show_only(found)
        self._none.setVisible(not found)
        self.area.verticalScrollBar().setValue(0)  # the first one that fits must be in view


class QuickLanguagePage(Page):
    """One press changes the language of the captions. It is a page and not a menu, because a program that shows this
    window in VR does not show a menu."""

    picked = Signal(str)
    changed = Signal(str, object)  # name of the setting, new value
    open_list = Signal(str)        # name of the setting that gets its language from the long list

    PUBLIC = "Other people in VRChat read your captions too. This changes the language for them."

    def __init__(self) -> None:
        super().__init__("Caption language")
        self.box = self.card("", "One press changes it. New captions come in that language.")
        self.public = _label(self.PUBLIC, "note", wrap=True)
        self.public.setContentsMargins(16, 0, 16, 4)
        self.box.addWidget(self.public)
        self.rows = {code: Row("choice", name) for code, name in CAPTION_LANGUAGES.items()}
        for code, row in self.rows.items():
            row.clicked.connect(lambda _=False, code=code: self._press(code))
        self._grid = RowGrid(list(self.rows.values()), None)
        self.box.addWidget(self._grid)
        self.more = Row("link", "All languages")
        self.more.clicked.connect(lambda: self.open_list.emit("caption_language"))
        self.box.addWidget(self.more)
        box = self.card("")
        self.second_on = Row("switch", "Also show a second language", "Under each finished line, a little smaller")
        self.second_on.clicked.connect(lambda on: self.changed.emit("caption_second", on))
        self.second = Row("link", "Second language")
        self.second.clicked.connect(lambda: self.open_list.emit("caption_second_language"))
        box.addWidget(self.second_on)
        box.addWidget(self.second)
        self._settings: Settings | None = None
        self._shown = 0.0  # when the page came
        self.finish()

    def open(self) -> None:
        self.area.verticalScrollBar().setValue(0)
        self._shown = time.monotonic()

    def _press(self, code: str) -> None:
        """The second press of a double click on the button in the main window must not choose a language."""
        if time.monotonic() - self._shown >= DOUBLE_PRESS:
            self.picked.emit(code)
        elif self._settings:
            self.refresh(self._settings)  # the row has checked itself

    def refresh(self, settings: Settings) -> None:
        self._settings = settings
        codes, second = settings.quick_choices(), settings.caption_second and settings.caption_second_language
        self._grid.show_these([self.rows[code] for code in codes])
        for code, row in self.rows.items():
            row.setChecked(code == settings.caption_language)
            row.set_note("Second language" if code == second and code != settings.caption_language else "")
        self.public.setVisible(settings.vrchat and settings.vrchat_captions)
        self.second_on.setChecked(settings.caption_second)
        self.second.setEnabled(settings.caption_second)
        self.second.set_note(_about(settings.caption_second_language, AGAIN if second == settings.caption_language else ""))


class RepliesPage(Page):
    """In which languages the typed replies go to VRChat."""

    changed = Signal(str, object)  # name of the setting, new value
    pick = Signal(str)             # name of the setting that needs a language
    open_translator = Signal()

    SHORT = "Best for short messages, up to about 45 letters"

    def __init__(self) -> None:
        super().__init__("Replies")
        box = self.card("", "You type in your own language. VRChat shows your words in the language that you choose "
                            "here. If the first language does not work, your own words are sent in its place. A "
                            "translation can be wrong. \"It means\" under your message shows what other people "
                            "read in the first language.")
        self.rows: list[tuple[Row, Row]] = []  # a switch and its language, as in REPLY_CHOICES
        for (switch, language), (title, name, note) in zip(REPLY_CHOICES, (
                ("Translate my replies", "Translate to", ""),
                ("Also show a second language", "Second language", "In brackets, so more people understand"),
                ("Also show a third language", "Third language", self.SHORT))):
            on, link = Row("switch", title, note), Row("link", name)
            on.clicked.connect(lambda value, switch=switch: self.changed.emit(switch, value))
            link.clicked.connect(lambda _=False, language=language: self.pick.emit(language))
            self.rows.append((on, link))
            box.addWidget(on)
            box.addWidget(link)
        (self.on, self.first), (self.second_on, self.second), (self.third_on, self.third) = self.rows
        self.translator = Row("link", "Translator", warning=True)
        self.translator_box = self.card("")
        self.translator_box.addWidget(self.translator)
        self.set_translator("")
        self.translator.clicked.connect(self.open_translator)
        self.finish()

    def refresh(self, settings: Settings) -> None:
        above, before = True, set()  # whether all the choices above are on, and their languages
        for (switch, name), (on, link) in zip(REPLY_CHOICES, self.rows):
            code = getattr(settings, name)
            wanted = getattr(settings, switch) and bool(code)  # without a language it counts as off, so it says so
            on.setChecked(wanted)
            on.setEnabled(above)
            above = above and wanted
            link.setEnabled(above)
            if on is self.third_on:
                on.set_note(self.SHORT if on.isEnabled() else "First turn on the second language")
            link.set_note(_about(code, NOT_WELL if code in ARABIC_LETTERS else "",
                                 AGAIN if above and code in before else ""))
            before.add(code)

    def set_translator(self, notice: str) -> None:
        """Why the replies are not translated now, or "" when all is well."""
        self.translator.set_note(notice)
        self.translator_box.parentWidget().setVisible(bool(notice))


class PhrasesPage(Page):
    """Ready sentences: one press sends one. "Change" turns them into boxes to write in."""

    send = Signal(str)
    changed = Signal(object)  # the new list

    def __init__(self) -> None:
        super().__init__("Phrases")
        self.change = _button("Change", "edit")
        self.change.clicked.connect(lambda: self.finish_changes() if self.editing else self._edit())
        self.header_box.addWidget(self.change)
        self.where = _label("", "note", wrap=True)
        self.column.addWidget(self.where)
        self.rows: list[Row] = []
        self.boxes: list[QLineEdit] = []  # while the person changes the sentences
        self.deletes: list[QPushButton] = []
        self.editing = False
        self._phrases: list[str] = []
        self._to, self._fixed = "", False
        self._shown = 0.0  # when the buttons came
        self._part = QWidget()
        self.column.addWidget(self._part)
        self.add = _button("Add a phrase", "plus")
        self.add.clicked.connect(lambda: self._edit([*self._typed(), ""]))
        self.column.addWidget(self.add)
        self.finish()

    def tell(self, codes: list[str], notice: str) -> None:
        """`codes`: the languages that they go to, none for the words as they are. `notice`: why not now."""
        self._fixed = bool(codes and notice) and has_ready_phrases(codes)
        self._to = (notice if codes and notice else
                    f"The words go out {'in ' + ' + '.join(_names(codes)) if codes else 'as they stand here'}.")
        self._show_where()

    def _show_where(self) -> None:
        self.where.setText(
            "Write your sentences. Short ones are best." if self.editing else
            f"One press sends the sentence to VRChat. {self._to}" + (
                " The sentences from the start have a ready translation." if self._fixed and
                not set(PHRASES).isdisjoint(self._phrases) else "") if self._phrases else
            "No phrases. Press \"Add a phrase\" to write your own.")

    def open(self, phrases: list[str]) -> None:
        self.editing, self._phrases = False, list(phrases)
        self._show()
        self.area.verticalScrollBar().setValue(0)
        self._shown = time.monotonic()  # also when a hidden page is slow to come

    def finish_changes(self) -> None:
        """Keep what was written. Also when the person leaves the page or closes the program."""
        if not self.editing:
            return
        new, self.editing = tidy_phrases(self._typed()), False
        if new != self._phrases:
            self._phrases = new
            self.changed.emit(list(new))
        self._show()

    def _press(self, act: Callable[[], object]) -> None:
        """The second press of a double click must not hit the new button that is now at the same place."""
        if time.monotonic() - self._shown >= DOUBLE_PRESS:
            act()

    def _typed(self) -> list[str]:
        QGuiApplication.inputMethod().commit()  # a Korean or Japanese word that is still being put together
        return [box.text() for box in self.boxes] if self.editing else list(self._phrases)

    def _edit(self, phrases: list[str] | None = None) -> None:
        phrases = self._typed() if phrases is None else phrases
        self.editing = True
        self._show(phrases or [""])
        if self.boxes and not self.boxes[-1].text():
            self.boxes[-1].setFocus()
            QTimer.singleShot(0, lambda: self.area.verticalScrollBar().setValue(self.area.verticalScrollBar().maximum()))

    def _show(self, phrases: Sequence[str] = ()) -> None:
        """Make the list new: buttons that send, or boxes with these words."""
        old, self._part = self._part, QWidget()
        self.rows, self.boxes, self.deletes = [], [], []
        if self.editing:
            box = QGridLayout(self._part)
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(8)
            for number, phrase in enumerate(phrases):
                edit, delete = QLineEdit(phrase), _button("Delete", "clear")
                edit.setMaxLength(PHRASE_LETTERS)
                edit.setPlaceholderText("Write a sentence")
                edit.setAccessibleName(f"Phrase {number + 1}")
                edit.setCursorPosition(0)
                edit.returnPressed.connect(self.finish_changes)
                delete.setAccessibleName(f"Delete phrase {number + 1}")
                delete.clicked.connect(lambda _=False, number=number: self._press(lambda: self._delete(number)))
                box.addWidget(edit, number, 0)
                box.addWidget(delete, number, 1)
                self.boxes.append(edit)
                self.deletes.append(delete)
        else:
            self.rows = [Row("send", Raw(phrase)) for phrase in self._phrases]
            for row in self.rows:
                row.clicked.connect(lambda _=False, phrase=row.title: self._press(lambda: self.send.emit(phrase)))
            box = QVBoxLayout(self._part)
            box.setContentsMargins(0, 0, 0, 0)
            box.addWidget(RowGrid(self.rows, 340))
        self.column.replaceWidget(old, self._part)
        old.hide()
        old.deleteLater()  # not at once: the press on one of its buttons is still going on
        self._shown = time.monotonic()
        self._drag.watch(self._part)
        self._show_where()
        self.change.setText("Done" if self.editing else "Change")
        self.change.setAccessibleName(self.change.text())
        _set_button_icon(self.change, "check" if self.editing else "edit")
        self.change.setVisible(self.editing or bool(self._phrases))
        self.add.setVisible(len(self.boxes if self.editing else self._phrases) < MAX_PHRASES)

    def _delete(self, number: int) -> None:
        phrases = self._typed()
        del phrases[number]
        self._show(phrases)


class MyWordsPage(Page):
    """Two local lists. Only an explicit press saves a spelling, never the example sentence."""

    changed = Signal(str, object)

    def __init__(self, settings: Settings) -> None:
        super().__init__("My words")
        self.settings = settings
        box = self.card("Fix a word", "Use the English caption before translation. Only whole words change. "
                        "Shared captions include your corrections.")
        self.hint = _label("Select the wrong word below or type it in the first box.", "note", True)
        self.hint.setContentsMargins(16, 4, 16, 2)
        self.sample = QPlainTextEdit()
        self.sample.setReadOnly(True)
        self.sample.setAccessibleName("Original caption")
        self.sample.setFixedHeight(100)
        box.addWidget(self.hint)
        box.addWidget(self.sample)
        self.wrong = self._field(box, "The AI writes")
        self.right = self._field(box, "Correct spelling")
        self.preview = _label("", "text", True)
        self.preview.setContentsMargins(16, 6, 16, 6)
        self.preview.setMinimumWidth(1)
        box.addWidget(self.preview)
        self.save = _button("Save correction", "check", True)
        self.save.clicked.connect(self._save)
        box.addWidget(self.save)
        self.fixes = QVBoxLayout()
        box.addLayout(self.fixes)

        box = self.card("Names that call me", "Add one spelling at a time. A gold star marks the line here and in VR. "
                        "It can miss calls or mark the wrong person.")
        self.name = self._field(box, "Your name or nickname")
        self.add = _button("Add name", "plus", True)
        self.add.clicked.connect(self._add_name)
        box.addWidget(self.add)
        self.names = QVBoxLayout()
        box.addLayout(self.names)
        self.limit = _label("This list is full. Delete an entry to add another.", "note", True)
        self.column.addWidget(self.limit)
        self.finish()
        self.sample.viewport().removeEventFilter(self._drag)
        self.sample.selectionChanged.connect(self._selected)
        self.wrong.textChanged.connect(self._preview)
        self.right.textChanged.connect(self._preview)
        self.name.textChanged.connect(self._preview)
        self.wrong.returnPressed.connect(self.right.setFocus)
        self.right.returnPressed.connect(self.save.click)
        self.name.returnPressed.connect(self.add.click)
        self.back.connect(self._clear)
        self._clear()

    @staticmethod
    def _field(box: QVBoxLayout, title: str) -> QLineEdit:
        label, edit = _label(title, "note", True), QLineEdit()
        label.setContentsMargins(16, 8, 16, 0)
        edit.setMaxLength(MAX_LETTERS)
        edit.setAccessibleName(title)
        label.setBuddy(edit)
        box.addWidget(label)
        box.addWidget(edit)
        return edit

    def open(self, sample: str = "") -> None:
        self._clear()
        self.sample.setPlainText(sample)
        self.sample.setVisible(bool(sample))
        self.hint.setVisible(bool(sample))
        self._rows()
        self.area.verticalScrollBar().setValue(0)

    def _clear(self) -> None:
        self.sample.clear()
        self.sample.hide()
        self.hint.hide()
        self.wrong.clear()
        self.right.clear()
        self.name.clear()
        self._preview()

    def _selected(self) -> None:
        if word := entry(self.sample.textCursor().selectedText()):
            self.wrong.setText(word)

    def _preview(self) -> None:
        wrong, right, name = (entry(field.text()) for field in (self.wrong, self.right, self.name))
        pairs, names = self.settings.corrections, self.settings.call_names
        exists = wrong.casefold() in map(str.casefold, pairs)
        self.limit.setVisible(len(pairs) >= MAX_WORDS or len(names) >= MAX_WORDS)
        self.add.setEnabled(bool(name and name.casefold() not in map(str.casefold, names) and len(names) < MAX_WORDS))
        valid = bool(wrong and right and (exists or len(pairs) < MAX_WORDS))
        sample = self.sample.toPlainText()
        if valid and sample and not MyWords({}, [wrong]).called(sample):
            self.preview.setText("Select a whole word from the original caption.")
            valid = False
        elif valid:
            example = f"{wrong}  →  {right}"
            if sample:
                example += "\n" + MyWords(self._draft(), []).correct(sample)
            self.preview.setText(Raw(example))
        else:
            self.preview.setText("")
        self.preview.setVisible(bool(self.preview.text()))
        self.save.setEnabled(valid)

    def _draft(self) -> dict[str, str]:
        wrong, right = entry(self.wrong.text()), entry(self.right.text())
        pairs = {key: value for key, value in self.settings.corrections.items() if key.casefold() != wrong.casefold()}
        return {**pairs, wrong: right}

    def _save(self) -> None:
        self.changed.emit("corrections", self._draft())
        self.wrong.clear()
        self.right.clear()
        self._rows()

    def _add_name(self) -> None:
        self.changed.emit("call_names", [*self.settings.call_names, entry(self.name.text())])
        self.name.clear()
        self._rows()

    def _delete(self, key: str, correction: bool) -> None:
        if correction:
            self.changed.emit("corrections", {k: v for k, v in self.settings.corrections.items() if k != key})
        else:
            self.changed.emit("call_names", [name for name in self.settings.call_names if name != key])
        self._rows()

    def _edit(self, key: str) -> None:
        self.sample.clear()
        self.sample.hide()
        self.hint.hide()
        self.wrong.setText(key)
        self.right.setText(self.settings.corrections[key])
        self.right.setFocus()
        self.right.selectAll()
        self.area.ensureWidgetVisible(self.right)

    def _rows(self) -> None:
        for box, keys in ((self.fixes, self.settings.corrections), (self.names, self.settings.call_names)):
            while box.count():
                old = box.takeAt(0).widget()
                old.hide()
                old.deleteLater()
            for key in reversed(keys):
                row = QWidget()
                layout = QHBoxLayout(row)
                layout.setContentsMargins(4, 4, 4, 4)
                fix = box is self.fixes
                text = f"{key}  →  {keys[key]}" if fix else f"★  {key}"
                label = _label(Raw(text), "text", True)
                label.setMinimumWidth(1)
                layout.addWidget(label, 1)
                if fix:
                    edit = _button("", "edit")
                    edit.setAccessibleName(Raw(f"{tr('Change')} {key}"))
                    edit.clicked.connect(lambda _=False, key=key: self._edit(key))
                    layout.addWidget(edit)
                delete = _button("", "clear")
                delete.setAccessibleName(Raw(f"{tr('Delete')} {key}"))
                delete.clicked.connect(lambda _=False, key=key, fix=fix: self._delete(key, fix))
                layout.addWidget(delete)
                box.addWidget(row)
                self._drag.watch(row)
        self._preview()


class NotesPage(Page):
    """What is new in a version, as it is written on GitHub, with the buttons to take it."""

    def __init__(self) -> None:
        super().__init__("What is new")
        self.panel = UpdatePanel()
        self.card("").addWidget(self.panel)
        box = self.card("Version")
        self.version = box.itemAt(0).widget()
        self.notes = _label("", "text", wrap=True)
        self.notes.setMinimumWidth(1)  # a long word must not make the page wider than the window
        self.notes.setContentsMargins(16, 0, 16, 8)
        box.addWidget(self.notes)
        self.finish()

    def show_notes(self, version: str, notes: str, size: int) -> None:
        self.version.setText(f"Version {version}" + (f" ({size / 1e6:.0f} MB to download)" if size >= 1e6 else ""))
        text = "\n".join(_clean(line) for line in notes.splitlines()).strip()
        text = re.sub(r"\S{20}(?=\S)", "\\g<0>\u200b", text)  # places where a long word may go to the next line
        self.notes.setText(Raw(text) if text else "There is no text about this version.")
        self.notes.parentWidget().setVisible(bool(version))


class LogPage(Page):
    """Sending problems to the developer: what it means, yes or no, what is sent, and delete it again."""

    changed = Signal(bool)
    look = Signal()
    delete = Signal()

    def __init__(self) -> None:
        super().__init__("Problem logs")
        box = self.card("Help to repair problems", "This is off until you turn it on. Then the program sends its problems "
                        "to the developer (DannyDISC on GitHub), so you do not need to write a report.")
        self.on = Row("switch", "Send problem logs")
        self.on.clicked.connect(self.changed)
        box.addWidget(self.on)
        self.state = _label("", "note", wrap=True)
        self.state.setContentsMargins(16, 4, 16, 8)
        box.addWidget(self.state)
        for title, note in (
                ("What is sent", "Problems since the program was opened, the date, times in seconds, the version of this program, "
                                 "Windows, your processor, your graphics card and its driver, and which parts of this "
                                 "program are on and ready."),
                ("What is never sent", "Captions, your typed words, your phrases, sound, your name, folders, languages, and "
                                       "the names of your headset and microphone."),
                ("Who reads it", "The developer, and Claude, an AI of Anthropic that helps to repair the program. The log is "
                                 "locked on your PC, and only the developer has the key. It is stored at Cloudflare, which "
                                 "cannot open it. Cloudflare sees your internet address, as every website does. We do not "
                                 "save it, only a scrambled number of it, so that nobody can send too much. It is deleted "
                                 "after about one day. Only if somebody sends far too much, or attacks the server, "
                                 "Cloudflare blocks them and notes their address for some time."),
                ("How long", "Each log is deleted after 30 days. You can turn this off or delete your logs at any time. "
                             "Cloudflare can keep a backup for up to 30 more days, also of the scrambled numbers.")):
            self.card(title, note)
        box = self.card("Your logs")
        self.show_text = _button("Show what is sent", "eye")
        self.show_text.clicked.connect(self._show_text)
        self.remove = _button("Delete my logs", "clear")
        self.remove.clicked.connect(self.delete)
        line = QVBoxLayout()   # one under the other: both do not fit into a narrow window
        line.setContentsMargins(16, 4, 16, 8)
        for button in (self.show_text, self.remove):
            line.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
        box.addLayout(line)
        self.text = _label("", "pc", wrap=True)
        self.text.setMinimumWidth(1)
        self.text.setContentsMargins(16, 4, 16, 8)
        self.text.hide()
        box.addWidget(self.text)
        self.finish()

    def open(self) -> None:
        self.text.hide()
        self.show_text.setText("Show what is sent")
        self.area.verticalScrollBar().setValue(0)
        self.look.emit()

    def _show_text(self) -> None:
        self.text.setVisible(self.text.isHidden())
        self.show_text.setText("Show what is sent" if self.text.isHidden() else "Hide it")
        self.look.emit()

    def tell(self, news: LogNews) -> None:
        self.state.setText(news.state)
        self.remove.setEnabled(news.sent > 0 and not news.deleting)
        rows = news.text.splitlines()
        first = "This is the text of this start of the program" + (", the newest 200 lines" if len(rows) > 200 else "")
        words = "\n".join([tr(first + ":"), *map(_clean, rows[-200:])]) if rows else "Nothing yet."
        self.text.setText(Raw(re.sub(r"\S{20}(?=\S)", "\\g<0>\u200b", words)))


class SourcePage(Page):
    picked = Signal(str)
    _listed = Signal(int, object)  # number of the question, then the sources, or None when it failed

    PATIENCE = 0.1  # seconds the window waits for the list, so that a quick answer needs no "Please wait"
    GROUPS = (("default", "Everything", "Hears the speaker or headset that Windows uses now. "
                                        "An app that is set to another one is not heard."),
              ("app", "Only one app", "If an app is missing: open it, play a sound in it, then press Refresh."),
              ("device", "One speaker or headset", ""))
    EVERYTHING = "All PC sound"

    def __init__(self, list_sources: Callable[[], list[Source]], title: str = "Listen to") -> None:
        super().__init__(title)
        self._list_sources = list_sources
        self._current = "default"
        self.sources: list[Source] = []
        self.rows: dict[str, Row] = {}
        self._question = 0
        self._listed.connect(self._received)
        self.refresh_button = _button("Refresh", "refresh")
        self.refresh_button.clicked.connect(self.refresh)
        self.header_box.addWidget(self.refresh_button)
        self._own_row = QHBoxLayout()   # for the button, when the title needs the room
        self.layout().insertLayout(1, self._own_row)

    def open(self, current: str) -> None:
        self._current = current
        self.refresh()

    def refresh(self) -> None:
        """Windows mostly answers in 20 ms, but it can take seconds while a device comes or goes.
        So another thread asks, and the window stays alive."""
        self._question += 1
        question, answer = self._question, []

        def ask() -> None:
            try:
                answer.append(list(self._list_sources()))
            except Exception:
                log.exception("Could not list the sound sources")
                answer.append(None)
            try:
                self._listed.emit(question, answer[0])
            except RuntimeError:
                pass  # the window was closed in the meantime

        thread = threading.Thread(target=ask, name="list sources", daemon=True)
        thread.start()
        thread.join(self.PATIENCE)
        if answer:
            self._received(question, answer[0])
        else:
            self.refresh_button.setEnabled(False)
            self._show("Please wait", "Reading the list from Windows.", waiting=True)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._place_refresh()   # the words can be longer than the last time

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._place_refresh()

    def _place_refresh(self) -> None:
        parts = [self.header_box.itemAt(index).widget() for index in range(2)] + [self.refresh_button]
        edge = self.header_box.contentsMargins()
        need = sum(part.minimumSizeHint().width() for part in parts) + 2 * self.header_box.spacing() + edge.left() + edge.right()
        place, other = self.header_box, self._own_row
        if need > self.width():
            place, other = other, place
        if place.indexOf(self.refresh_button) < 0:
            other.removeWidget(self.refresh_button)
            place.addWidget(self.refresh_button)
            row = place is self._own_row
            self._own_row.setContentsMargins(14 * row, 12 * row, 14 * row, 0)

    def _received(self, question: int, sources: list[Source] | None) -> None:
        if question != self._question:
            return  # already shown, or there is a newer question
        self._question += 1
        self.refresh_button.setEnabled(True)
        if sources is None:
            self._show("Something went wrong", "Could not read the list from Windows. Press Refresh to try again.")
        else:
            self.sources = sources
            self._show()

    def _show(self, title: str = "", note: str = "", waiting: bool = False) -> None:
        self.rows = {}
        while item := self.column.takeAt(0):
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        if title:
            self.card(title, note)
        sources = self.sources
        if self._current not in [source.id for source in sources]:
            missing = Source(self._current, self.name_of(self._current), self._current.partition(":")[0])
            sources = [missing, *sources]
        for kind, title, note in self.GROUPS:
            group = [source for source in sources if source.kind == kind]
            if not group:
                continue
            box = self.card(title, note)
            for source in group:
                known = waiting or source in self.sources
                row = Row("choice", source.name if kind in ("default", "voice") else Raw(source.name), "" if known else "Not found right now")
                row.setChecked(source.id == self._current)
                row.clicked.connect(lambda _=False, id=source.id: self.picked.emit(id))
                self.rows[source.id] = row
                box.addWidget(row)
        self.finish()

    def name_of(self, source_id: str) -> str:
        for source in self.sources:
            if source.id == source_id:
                return source.name if source.kind == "default" else Raw(source.name)
        kind, _, name = source_id.partition(":")
        if kind == "default" or not name:
            return self.EVERYTHING
        return Raw(name.removesuffix(".exe") if kind == "app" else name)


class MicPage(SourcePage):
    GROUPS = (("default", "Windows decides", "The microphone that Windows uses now. In VR that is mostly the one of "
                                             "your headset."),
              ("mic", "One microphone", "If yours is missing: connect it, then press Refresh."))
    EVERYTHING = "Windows microphone"


class Stepper(QWidget):
    """A number with a minus and a plus button."""

    changed = Signal(int)

    def __init__(self, title: str, value: int, limits: tuple[int, int], step: int, unit: str,
                 less: str, more: str) -> None:
        super().__init__()
        self.value, self._limits, self._unit = value, limits, unit
        self.minus, self.plus = _button("", "minus"), _button("", "plus")
        for button, by, name in ((self.minus, -step, less), (self.plus, step, more)):
            button.setAccessibleName(name)
            button.setFixedWidth(52)
            button.setAutoRepeat(True)
            button.setAutoRepeatDelay(500)
            button.setAutoRepeatInterval(150)
            button.clicked.connect(lambda _=False, by=by: self._change(by))
        self.number = _label("", "heading")
        self.number.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.number.setFixedWidth(94)
        name = _label(title, "", wrap=True)
        name.setStyleSheet("font-size: 18px; font-weight: 600;")
        bar = QHBoxLayout(self)
        bar.setContentsMargins(16, 4, 16, 4)
        bar.setSpacing(6)
        bar.addWidget(name, 1)
        for widget in (self.minus, self.number, self.plus):
            bar.addWidget(widget)
        self._show()

    def _change(self, by: int) -> None:
        low, high = self._limits
        value = min(max(self.value + by, low), high)
        if value != self.value:
            self.value = value
            self._show()
            self.changed.emit(value)

    def _show(self) -> None:
        self.number.setText(f"{self.value}{self._unit}")
        self.minus.setEnabled(self.value > self._limits[0])
        self.plus.setEnabled(self.value < self._limits[1])


class TextSize(QWidget):
    """Minus and plus buttons with an example. The buttons stay in place while the example grows."""

    changed = Signal(int)

    def __init__(self, size: int) -> None:
        super().__init__()
        self.size_px = size
        self.minus, self.plus = _button("", "minus"), _button("", "plus")
        self.minus.setAccessibleName("Smaller text")
        self.plus.setAccessibleName("Bigger text")
        for button, step in ((self.minus, -2), (self.plus, 2)):
            button.setFixedWidth(72)
            button.setAutoRepeat(True)
            button.setAutoRepeatDelay(500)
            button.setAutoRepeatInterval(120)
            button.clicked.connect(lambda _=False, step=step: self._change(step))
        self.number = _label("", "heading")
        self.number.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.number.setFixedWidth(64)
        name = _label("Text size", "", wrap=True)
        name.setStyleSheet("font-size: 18px; font-weight: 600;")
        self.example = _label("This is how captions look.", "", wrap=True)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(name, 1)
        for widget in (self.minus, self.number, self.plus):
            bar.addWidget(widget)
        box = QVBoxLayout(self)
        box.setContentsMargins(16, 4, 16, 8)
        box.setSpacing(8)
        box.addLayout(bar)
        box.addWidget(self.example)
        self._show()

    def _change(self, step: int) -> None:
        size = min(max(self.size_px + step, MIN_FONT), MAX_FONT)
        if size != self.size_px:
            self.size_px = size
            self._show()
            self.changed.emit(size)

    def _show(self) -> None:
        self.number.setText(str(self.size_px))
        self.minus.setEnabled(self.size_px > MIN_FONT)
        self.plus.setEnabled(self.size_px < MAX_FONT)
        self.example.setStyleSheet(f"font-size: {self.size_px}px; font-weight: 600; background: {BACKGROUND};"
                                   f"border-radius: 12px; padding: 10px 14px;")


class VoicePage(SourcePage):
    GROUPS = (("voice", "Voices for this language", "More voices: get an AI voice in Settings, or add a Windows voice."),)

    def __init__(self) -> None:
        super().__init__(lambda: self._voices, "Computer voice")
        self._voices: list[Source] = []
        self.refresh_button.hide()

    def open_for(self, voices: list[Voice], chosen: Voice) -> None:
        self._voices = [Source(voice.id, _voice_name(voice), "voice") for voice in voices]
        self.open(chosen.id)


def _voice_name(voice: Voice) -> str:
    if voice.id.startswith("hf:"):
        return f"{own(voice.name)}, {voice.ai}"
    if voice.ai:
        return f"{own(voice.name)}, {'woman' if voice.woman else 'man'}, {voice.ai}"
    country = QLocale.territoryToString(QLocale(voice.language).territory())
    return f"{own(voice.name)}, {'woman' if voice.woman else 'man'}, {country}"


class AiVoiceBox(QWidget):
    """One optional AI voice or graphics engine: what it is, what the download is, and one button."""

    pressed = Signal(str, str)      # key, "download", "stop" or "remove"

    def __init__(self, key: str) -> None:
        super().__init__()
        self._key, self._info, self._action = key, AI_VOICES.get(key) or GRAPHICS_ENGINES[key], "download"
        self._choose = "Voice" if key in AI_VOICES else self._info.name
        box = QVBoxLayout(self)
        box.setContentsMargins(16, 8, 16, 8)
        box.setSpacing(4)
        self.title = _label(self._info.name[0].upper() + self._info.name[1:], "text", wrap=True)
        self.about = _label(f"{self._info.about}\n{self._info.download}", "note", wrap=True)
        self.state = _label("", "text", wrap=True)
        self.button = _button("Download")
        self.button.clicked.connect(lambda: self.pressed.emit(self._key, self._action))
        for widget in (self.title, self.about, self.state):
            box.addWidget(widget)
        box.addWidget(self.button, 0, Qt.AlignmentFlag.AlignLeft)
        self.show_state(AiVoiceState(key))

    def show_state(self, state: AiVoiceState) -> None:
        self._action, text = {"downloading": ("stop", "Stop the download"), "ready": ("remove", "Delete these files")}.get(
            state.state, ("download", "Download"))
        self.button.setText(text)
        message = state.message or (
            f"It is on this PC. Press {self._choose} above to choose it." if state.state == "ready" else "")
        self.state.setText(message)
        self.state.setVisible(bool(message))


class FoundVoiceBox(QWidget):
    """One voice of the list "Find more voices"."""

    pressed = Signal(str, str)      # FoundVoice.id, "download", "stop", "remove" or "use"

    def __init__(self, voice: FoundVoice) -> None:
        super().__init__()
        self.found = voice
        self._action, self._used, self._news = "download", "", ""
        language = CAPTION_LANGUAGES[voice.code] + (f" ({voice.script.capitalize()} letters)" if voice.script else "")
        name = voice.id.removeprefix("hf:")
        licence = f"{voice.licence}: you may not earn money with it" if "NC" in voice.licence else voice.licence
        self.words = f"{language} {voice.title} {name}".casefold()      # for the search field
        box = QVBoxLayout(self)
        box.setContentsMargins(16, 8, 16, 8)
        box.setSpacing(4)
        box.addWidget(_label(f"{language}: {own(voice.title)}", "text", wrap=True))
        # A long name has no spaces, so it needs places where a line may end.
        box.addWidget(_label(f"{max(voice.size // 1_000_000, 1)} MB · {licence}\n" + re.sub(r"([/_.-])", "\\1\u200b", name),
                             "note", wrap=True))
        self.state = _label("", "text", wrap=True)
        box.addWidget(self.state)
        self.use, self.button = _button("Use this voice", primary=True), _button("Download")
        self.use.clicked.connect(lambda: self.pressed.emit(voice.id, "use"))
        self.button.clicked.connect(lambda: self.pressed.emit(voice.id, self._action))
        bar = Buttons(self.use, self.button)
        bar.setContentsMargins(0, 0, 0, 0)
        box.addLayout(bar)
        self.show_state(AiVoiceState(voice.id))

    def show_state(self, state: AiVoiceState) -> None:
        self._action, text = {"downloading": ("stop", "Stop the download"), "ready": ("remove", "Delete")}.get(
            state.state, ("download", "Download"))
        self.button.setText(text)
        self.use.setVisible(state.state == "ready")
        # The file is called model.onnx, which tells the person nothing.
        self._news = state.message.removeprefix("model.onnx\n").replace("Downloading model.onnx", "Downloading")
        self.show_used(self._used)

    def show_used(self, text: str) -> None:
        """Whether this voice speaks. News of a download are more important."""
        self._used = text
        self.state.setText(self._news or text)
        self.state.setVisible(bool(self._news or text))


class FindVoicesPage(Page):
    """Voices of other people. The list comes only after a press on the button."""

    look = Signal()
    pressed = Signal(str, str)      # as in FoundVoiceBox

    def __init__(self) -> None:
        super().__init__("Find more voices")
        self.boxes: dict[str, FoundVoiceBox] = {}
        self._states: dict[str, AiVoiceState] = {}
        self._news = FoundVoices()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Find a language or a voice")
        self.search.setAccessibleName("Find a language or a voice")
        self.search.textChanged.connect(self._filter)
        bar = QHBoxLayout()
        bar.setContentsMargins(14, 12, 22, 8)
        bar.addWidget(self.search)
        self.layout().insertLayout(1, bar)
        box = self.card("", "Other people made these voices and put them on the website huggingface.co. They are small, they "
                            "work without the graphics card, and your words stay on this PC. They sound simpler than the AI "
                            "voices in Settings and cannot read numbers. We did not check them.")
        self.button = _button("Show voices", primary=True)
        self.button.clicked.connect(self.look)
        row = QHBoxLayout()
        row.setContentsMargins(16, 4, 16, 8)
        row.addWidget(self.button)
        row.addStretch(1)
        box.addLayout(row)
        self.message = _label("", "text", wrap=True)
        self.message.setContentsMargins(16, 0, 16, 8)
        box.addWidget(self.message)
        self._cards = {name: self.card(title) for name, title in (("here", "On this PC"), ("found", "On Hugging Face"))}
        self.finish()
        self._show()

    def here(self) -> dict[str, Voice]:
        return {voice.id: Voice(voice.id, voice.title, voice.code, False, "found voice") for voice in self._news.here}

    def show_voices(self, news: FoundVoices) -> None:
        self._news = news
        self._show()

    def show_state(self, state: AiVoiceState) -> None:
        self._states[state.key] = state
        if box := self.boxes.get(state.key):
            box.show_state(state)

    def _show(self) -> None:
        news = self._news
        here = {voice.id: voice for voice in news.here}
        wanted = {"here": here, "found": {voice.id: voice for voice in news.found if voice.id not in here}}
        if [*wanted["here"], *wanted["found"]] != list(self.boxes):     # else the page would jump during a download
            for box in self.boxes.values():
                box.setParent(None)
                box.deleteLater()
            self.boxes = {}
            for name, voices in wanted.items():
                for id, voice in voices.items():
                    box = self.boxes[id] = FoundVoiceBox(voice)
                    box.pressed.connect(self.pressed)
                    self._cards[name].addWidget(box)
                    self._drag.watch(box)
        for id, box in self.boxes.items():
            state = self._states.get(id)
            box.show_state(state if state and state.state in ("downloading", "error") and id not in here else
                           AiVoiceState(id, "ready" if id in here else "missing"))
        self.button.setEnabled(news.state != "looking")
        self._filter()

    def _filter(self, _: str = "") -> None:
        wanted = self.search.text().casefold().split()
        shown = {"here": 0, "found": 0}
        for id, box in self.boxes.items():
            fits = all(word in box.words for word in wanted)
            box.setVisible(fits)
            shown["here" if any(voice.id == id for voice in self._news.here) else "found"] += fits
        for name, card in self._cards.items():
            card.parentWidget().setVisible(shown[name] > 0)
        text = self._news.message
        if self._news.state == "looking":
            text = "Looking on Hugging Face. This takes about 10 seconds."
        elif self._news.state == "ready":
            count = shown["found"]
            text = f"{count} {'voice' if count == 1 else 'voices'}. Write a language above to find yours." if count else (
                "This voice is already on your PC." if wanted and shown["here"] else
                "No voice fits these words. Try an English name, such as German." if wanted else
                "No more voices that work in this program.")
        self.message.setText(text)
        self.message.setVisible(bool(text))
        self.area.verticalScrollBar().setValue(0) if self.sender() is self.search else None


class SettingsPage(Page):
    vr_pin = Signal()     # the panel stays where the person looks in five seconds
    vr_test = Signal()
    voice_look = Signal()
    voice_test = Signal()
    ai_voice = Signal(str, str)     # key, "download", "stop" or "remove"
    open_link = Signal(str)
    open_voices = Signal()
    open_find_voices = Signal()
    open_logs = Signal()
    open_typed_language = Signal()
    changed = Signal(str, object)  # name of the setting, new value
    open_sources = Signal()
    open_languages = Signal()
    open_program_languages = Signal()
    open_caption_languages = Signal(str)  # name of the setting
    open_replies = Signal()
    open_mics = Signal()
    open_own_language = Signal()
    check = Signal()               # look for a new version now

    PUBLIC = "Everyone near you can read this."
    GROUP_TITLES = {"funny": "Funny", "people": "People", "alert": "Important", "other": "Other"}

    def __init__(self, settings: Settings, categories: Sequence[Any]) -> None:
        super().__init__("Settings")
        self._settings = settings
        self.switches: dict[str, Row] = {}
        self.categories: dict[str, Row] = {}

        box = self.card("")
        self.program_language = Row("link", "Language of the program", emoji="🌐")
        self.program_language.clicked.connect(self.open_program_languages)
        box.addWidget(self.program_language)

        box = self.card("Listening")
        self._switch(box, "captions", "Show captions of other people")
        self.source = Row("link", "What to listen to")
        self.source.clicked.connect(self.open_sources)
        self.language = Row("link", "Spoken language")
        self.language.clicked.connect(self.open_languages)
        box.addWidget(self.source)
        box.addWidget(self.language)
        self._switch(box, "retry_unclear", "Check unclear speech again",
                     "One more try on this PC when there is time. Words marked (?) may be wrong. "
                     "If speech is often unclear, choose one app and the language people speak.")

        box = self.card("Captions")
        self.caption_language = Row("link", "Caption language")
        self.caption_language.clicked.connect(lambda: self.open_caption_languages.emit("caption_language"))
        box.addWidget(self.caption_language)
        self._switch(box, "caption_second", "Also show a second language", "Under each finished line, a little smaller")
        self.second = Row("link", "Second language")
        self.second.clicked.connect(lambda: self.open_caption_languages.emit("caption_second_language"))
        box.addWidget(self.second)
        self._switch(box, "live", "Show words while people talk")
        self._switch(box, "live_translate", "Translate words while people talk")
        self.my_words = Row("link", "My words", "Fix names and mark your name in captions and VR.")
        box.addWidget(self.my_words)

        box = self.card("Translator", "Captions and replies in other languages need one download of 1.38 GB. It uses "
                                      "about 1.7 GB of graphics memory. It works on this PC, without the internet.")
        self.translator = box.parentWidget()
        self.translation = _label("", "text", wrap=True)
        self.translation.setContentsMargins(16, 0, 16, 8)
        self.translation.hide()
        box.addWidget(self.translation)
        self.repair = _button("Download and repair", primary=True)
        self.repair.hide()
        box.addWidget(self.repair)
        self.translator.hide()

        box = self.card("AI size")
        self.models = {"best": Row("choice", "Best", "The most correct words. Uses 2 GB of graphics memory."),
                       "fast": Row("choice", "Fast", "Use this when VR is slow. Uses 1 GB.")}
        for model, row in self.models.items():
            row.setChecked(settings.model == model)
            row.clicked.connect(lambda _=False, model=model: self._pick_model(model))
        box.addWidget(RowGrid(list(self.models.values()), 400))
        self._switch(box, "safe_graphics", "Safe graphics mode",
                     "A little slower. Use this when captions stop, repeat words or make no sense.")
        self.engine = _label("", "note", wrap=True)
        self.engine.setContentsMargins(16, 4, 16, 8)
        self.engine.hide()
        box.addWidget(self.engine)

        box = self.card("Graphics engine", "The translator and the AI voices can use another engine, when it is better for "
                                           "your graphics card. Captions always use Vulkan: it was faster for them on our "
                                           "AMD card. If an engine does not work, Vulkan does the work.")
        self.engines = {"vulkan": Row("choice", "Vulkan"),
                        **{key: Row("choice", f"{engine.name} for {engine.maker}") for key, engine in GRAPHICS_ENGINES.items()}}
        self.engines["vulkan"].set_note("Works with every graphics card. Nothing more to download. The best start for everyone.")
        for key, row in self.engines.items():
            row.clicked.connect(lambda _=False, key=key: self._pick_engine(key))
            box.addWidget(row)
        self.engine_files = {key: AiVoiceBox(key) for key in GRAPHICS_ENGINES}
        self._engine_states = dict.fromkeys(GRAPHICS_ENGINES, "")
        for part in self.engine_files.values():
            part.pressed.connect(self._engine_pressed)
            part.hide()
            box.addWidget(part)

        box = self.card("Caption window")
        self.text_size = TextSize(settings.font_size)
        self.text_size.changed.connect(lambda size: self.changed.emit("font_size", size))
        box.addWidget(self.text_size)
        self._switch(box, "on_top", "Always on top", "Keep this window in front of other windows")
        self._switch(box, "show_language", "Show the spoken language", "For example, German")

        box = self.card("Speak instead of typing", "For people who can speak. Your words become text, are translated "
                                                   "when you want that, and go to VRChat. No keyboard is needed.")
        self._switch(box, "speak", "Show the microphone button")
        self.mic = Row("link", "Microphone")
        self.mic.clicked.connect(self.open_mics)
        box.addWidget(self.mic)
        self.own_language = Row("link", "The language that I speak")
        self.own_language.clicked.connect(self.open_own_language)
        box.addWidget(self.own_language)
        self.own_replies = Row("link", "Translate my words")
        self.own_replies.clicked.connect(self.open_replies)
        box.addWidget(self.own_replies)
        self._switch(box, "speak_send", "Send each sentence at once", warning=True)

        box = self.card("VRChat chatbox", "In VRChat, turn on OSC first: Action Menu, Options, OSC, Enabled.")
        self._switch(box, "vrchat", "Type replies to VRChat", "Shows the reply box under the captions")
        self.replies = Row("link", "Translate my replies")
        self.replies.clicked.connect(self.open_replies)
        box.addWidget(self.replies)
        self._switch(box, "vrchat_captions", "Also send finished captions", self.PUBLIC, warning=True)
        self._switch(box, "vrchat_live", "Also send words while people talk", self.PUBLIC, warning=True)
        self._switch(box, "vrchat_second", "Both languages while people talk (experimental)", self.PUBLIC, warning=True)
        self._switch(box, "vrchat_sounds", "Also send sound labels", self.PUBLIC, warning=True)

        box = self.card("Computer voice", "A computer voice says your typed words, so people hear you in VRChat.")
        self._switch(box, "voice", "Say my words with a computer voice", warning=True)
        self.voice_text = _label("", "text", wrap=True)
        self.voice_text.setContentsMargins(16, 4, 16, 8)
        box.addWidget(self.voice_text)
        self.typed_language = Row("link", "The language that I type")
        self.typed_language.clicked.connect(self.open_typed_language)
        box.addWidget(self.typed_language)
        self.voice = Row("link", "Voice")
        self.voice.clicked.connect(self.open_voices)
        box.addWidget(self.voice)
        self._switch(box, "voice_slow", "Speak slower", "Only for the fast AI voice")
        self.voice_buttons = QWidget()
        buttons = Buttons(parent=self.voice_buttons)
        self.voice_cable, self.voice_add, self.voice_again, self.voice_try = (
            _button(text) for text in ("Get VB-CABLE", "Windows voices", "Look again", "Say a test"))
        for button, press in (      # the last one can be hidden
                (self.voice_try, self._try_voice), (self.voice_again, self.voice_look.emit),
                (self.voice_add, lambda: self.open_link.emit("ms-settings:speech")),
                (self.voice_cable, lambda: self.open_link.emit("https://vb-audio.com/Cable/"))):
            button.clicked.connect(lambda _=False, press=press: press())
            buttons.addWidget(button)
        box.addWidget(self.voice_buttons)
        self.voice_answer = _label("", "text", wrap=True)
        self.voice_answer.setContentsMargins(16, 0, 16, 8)
        box.addWidget(self.voice_answer)
        self.ai_voices = {key: AiVoiceBox(key) for key in AI_VOICES}
        for part in self.ai_voices.values():
            part.pressed.connect(self.ai_voice)
            box.addWidget(part)
        self.find_voices = Row("link", "Find more voices", "From Hugging Face, for more languages. Simple and small")
        self.find_voices.clicked.connect(self.open_find_voices)
        box.addWidget(self.find_voices)
        self.voice_state = VoiceState()

        box = self.card("Sound labels")
        self._switch(box, "sounds", "Show sounds", "Such as a burp or a laugh. A guess by the AI, not a safety alarm.")
        for group in dict.fromkeys(category.group for category in categories):
            label = _label(self.GROUP_TITLES.get(group, group.capitalize()), "note")
            label.setContentsMargins(16, 10, 16, 0)
            box.addWidget(label)
            rows = []
            for category in (c for c in categories if c.group == group):
                row = Row("switch", category.label, emoji=category.emoji)
                row.setChecked(category.key not in settings.sounds_off)
                row.toggled.connect(self._categories_changed)
                self.categories[category.key] = row
                rows.append(row)
            box.addWidget(RowGrid(rows))

        box = self.card("Captions in VR", "A panel inside SteamVR. You do not need XSOverlay for it.")
        self._switch(box, "vr_panel", "Show the caption panel in VR", "It hides after 15 quiet seconds")
        self.vr_state = _label("", "note", wrap=True)
        self.vr_state.setContentsMargins(16, 0, 16, 4)
        box.addWidget(self.vr_state)
        self.vr_places = {"face": Row("choice", "In front of me", "It moves with your head"),
                          "room": Row("choice", "In the room", "Pinned: it stays at one place"),
                          "left": Row("choice", "On my left hand"), "right": Row("choice", "On my right hand")}
        for place, row in self.vr_places.items():
            row.clicked.connect(lambda _=False, place=place: self._pick_vr_place(place))
        box.addWidget(RowGrid(list(self.vr_places.values())))
        self.vr_steps = {}
        for name, title, step, unit, less, more in (
                ("vr_size", "Size", 10, "%", "Smaller panel", "Bigger panel"),
                ("vr_distance", "Distance", 10, " cm", "Nearer", "Farther"),
                ("vr_height", "Height", 5, " cm", "Lower", "Higher"),
                ("vr_opacity", "Visibility", 10, "%", "More transparent", "Less transparent")):
            stepper = self.vr_steps[name] = Stepper(title, getattr(settings, name), VR_LIMITS[name], step, unit, less, more)
            stepper.changed.connect(lambda value, name=name: self.changed.emit(name, value))
            box.addWidget(stepper)
        self.vr_pin_button = _button("Pin it where I look")
        self.vr_pin_button.clicked.connect(self._pin_vr)
        self.vr_test_button = _button("Show test text")
        self.vr_test_button.clicked.connect(self.vr_test)
        box.addLayout(Buttons(self.vr_pin_button, self.vr_test_button))
        self._vr = ("off", "")

        box = self.card("XSOverlay pop-ups", "They are not shown while the caption panel above is in VR.")
        self.xsoverlay = _label("", "note", wrap=True)
        self.xsoverlay.setContentsMargins(16, 0, 16, 4)
        box.addWidget(self.xsoverlay)
        self.set_xsoverlay("waiting", "")
        self._switch(box, "xs_sounds", "Pop up for sounds", "A small message in VR")
        self._switch(box, "xs_captions", "Pop up for finished captions", "Useful when this window is not pinned in VR")
        self._switch(box, "xs_trouble", "Pop up when captions stop", "And when they work again")

        box = self.card("Updates", f"You have version {__version__}.")
        self._switch(box, "check_updates", "Look for updates",
                     "Once a day, and at each start while a new version waits. On GitHub. Nothing about you is sent.")
        self.check_now = _button("Check now", "refresh")
        self.check_now.clicked.connect(self.check)
        line = QHBoxLayout()
        line.setContentsMargins(16, 4, 16, 8)
        line.addWidget(self.check_now)
        line.addStretch(1)
        box.addLayout(line)
        self.update_panel = UpdatePanel()  # under the button, so that an answer does not move it
        self.update_panel.hide()
        box.addWidget(self.update_panel)

        box = self.card("Problem logs")
        self.logs = Row("link", "Send problem logs")
        self.logs.clicked.connect(self.open_logs)
        box.addWidget(self.logs)
        self.logs_card = box.parentWidget()
        self.logs_card.hide()   # until problem_log.py says that this version can send

        box = self.card("About", "This is a dev version, tested on very few PCs. If something is wrong, send this text "
                                 "with your report. It has no names and no captions.")
        self.delays: deque[float] = deque(maxlen=50)   # of the last captions, in seconds
        self.pc = _label("", "pc", wrap=True)
        self.pc.setContentsMargins(16, 4, 16, 8)
        box.addWidget(self.pc)
        self.copy_pc = _button("Copy PC info", "copy")
        self.copy_pc.clicked.connect(self._copy_pc)
        self._copied = QTimer(self, interval=2_000, singleShot=True)
        self._copied.timeout.connect(lambda: self.copy_pc.setText("Copy PC info"))
        line = QHBoxLayout()
        line.setContentsMargins(16, 0, 16, 8)
        line.addWidget(self.copy_pc)
        line.addStretch(1)
        box.addLayout(line)
        free = _label("Voice Captions is free (MIT licence). It uses Qt (LGPL 3) and other free parts. "
                      "Their licences are in THIRD-PARTY-NOTICES.md and the folder licenses.", "note", wrap=True)
        free.setContentsMargins(16, 0, 16, 8)
        box.addWidget(free)
        self.times = ""
        self.set_pc(f"Voice Captions {__version__}")
        self.finish()
        self.refresh()

    def set_pc(self, text: str) -> None:
        self.pc.setText(Raw(text))

    def set_engine(self, text: str) -> None:
        """What really runs: it can differ from the choice, for example when the memory was too small."""
        self.engine.setText(text)
        self.engine.show()

    def set_times(self, text: str) -> None:
        """How long the two AIs need, in one line. Only numbers, for a report."""
        self.times = text

    def _copy_pc(self) -> None:
        delay = f"Usual delay: {statistics.median(self.delays):.1f} seconds" if self.delays else ""
        chosen, engine = self._settings.graphics, ()
        if chosen in GRAPHICS_ENGINES:      # what these say is what really runs
            engine = f"Chosen engine: {GRAPHICS_ENGINES[chosen].name}", self.translation.english(), self.voice_state.ai
        text = "\n".join(filter(None, (self.pc.text(), self.engine.english(), *engine, delay, self.times)))
        QGuiApplication.clipboard().setText(text)
        self.copy_pc.setText("Copied")
        self._copied.start()

    def _switch(self, box: QVBoxLayout, name: str, title: str, note: str = "", warning: bool = False) -> None:
        row = Row("switch", title, note, warning=warning)
        row.setChecked(getattr(self._settings, name))
        row.toggled.connect(lambda on: self.changed.emit(name, on))
        self.switches[name] = row
        box.addWidget(row)

    def _pick_model(self, model: str) -> None:
        for name, row in self.models.items():
            row.setChecked(name == model)
        if model != self._settings.model:
            self.changed.emit("model", model)

    def _pick_engine(self, key: str) -> None:
        if key != self._settings.graphics:
            self.changed.emit("graphics", key)
        self._show_engines()

    def _engine_pressed(self, key: str, action: str) -> None:
        if action == "remove":
            self._pick_engine("vulkan") if self._settings.graphics == key else None
        self.ai_voice.emit(key, action)

    def show_engine(self, state: AiVoiceState) -> None:
        """What is on this PC of ROCm or CUDA. "unfit": there is no card for it."""
        self._engine_states[state.key] = state.state
        self.engine_files[state.key].show_state(state)
        self._show_engines()

    def _show_engines(self) -> None:
        chosen = self._settings.graphics
        for key, row in self.engines.items():
            row.setChecked(key == chosen)
        for key, engine in GRAPHICS_ENGINES.items():
            state, row = self._engine_states[key], self.engines[key]
            row.setEnabled(state == "ready" or key == chosen)
            row.set_note({"": "", "ready": "Ready to use.",
                          "unfit": f"This PC has no {engine.maker} graphics card."}.get(state, "First download it below.")
                         if state == "ready" or key != chosen else "Its files are not on this PC, so Vulkan does the work.")
            self.engine_files[key].setVisible(state not in ("", "unfit"))

    def _categories_changed(self) -> None:
        self.changed.emit("sounds_off", [key for key, row in self.categories.items() if not row.isChecked()])

    def refresh(self) -> None:
        """Switches that do nothing at the moment are dimmed."""
        s = self._settings
        codes, replies = s.caption_languages(), _names(s.reply_languages())
        self.logs.set_note("On" if s.send_logs else "Off")
        self.program_language.set_note(Raw(PROGRAM_LANGUAGES[s.program_language])
                                       if s.program_language in PROGRAM_LANGUAGES else "Auto: the language of Windows")
        self.switches["captions"].set_note(
            "Turn this off if you only want to speak or type. Then the AI for captions and sounds is not loaded, and "
            "your game has more memory." if s.captions else
            "Off: the AI for captions and sounds is not loaded. Turn this on to read what other people say.")
        for row in (self.source, self.language, self.caption_language, self.switches["caption_second"],
                    self.switches["sounds"], self.switches["retry_unclear"]):
            row.setEnabled(s.captions)
        speaks = s.speak and s.vrchat
        self.switches["speak"].setEnabled(s.vrchat)
        self.switches["speak"].set_note("The microphone is always off when the program starts." if s.vrchat else
                                        "First turn on: Type replies to VRChat")
        for row in (self.mic, self.own_language, self.own_replies, self.switches["speak_send"]):
            row.setEnabled(speaks)
        self.own_replies.set_note(f"To {' + '.join(replies)}" if replies else "Off: sent as you speak")
        self.switches["speak_send"].set_note(
            self.PUBLIC + " The AI can write a wrong word." if s.speak_send else
            "Off: your words come into the reply box. You read them, then press Send.")
        self.caption_language.set_note(_about(s.caption_language))
        same = s.caption_second and s.caption_second_language == s.caption_language
        self.second.set_note(_about(s.caption_second_language, AGAIN if same else ""))
        self.second.setEnabled(s.captions and s.caption_second)
        # The language that live translation is for: with English above, the one under it.
        language = codes[0] if codes[0] != "en" else codes[-1]
        translated = s.live and s.live_translate and codes[0] not in ("en", *FINISHED_ONLY)
        live = ("Dim words can still change, the darker ones most." if translated else
                "Dim words can still change." if s.caption_language == "en" else "Dim words stay in English.")
        self.switches["live"].set_note(live + " White words are done. (?) means the words may be wrong.")
        self.switches["live"].setEnabled(s.captions or speaks)
        row = self.switches["live_translate"]
        row.setEnabled(s.captions and s.live and language not in ("en", *FINISHED_ONLY))
        row.set_note("Not needed: your captions are in English." if language == "en" else
                     f"{CAPTION_LANGUAGES[language]} is too slow for this." if language in FINISHED_ONLY
                     else "First turn on the switch above." if not s.live else
                     "More work for the graphics card. If a game gets slow or VR stops, turn this off.")
        for name in ("vrchat_captions", "vrchat_sounds"):
            self.switches[name].setEnabled(s.vrchat and s.captions)
        row, language = self.switches["vrchat_live"], CAPTION_LANGUAGES[s.caption_language]
        good = s.caption_language in LIVE_CHAT
        row.setEnabled(s.vrchat and s.captions and s.vrchat_captions and good and s.live
                       and (s.live_translate or s.caption_language == "en"))
        row.set_note("First turn on the switch above." if not s.vrchat_captions else
                     f"Not for {language}: the end of a sentence can change its start too much. VRChat gets the finished "
                     "captions." if not good else
                     f"First turn on {'Show' if not s.live else 'Translate'} words while people talk." if not row.isEnabled()
                     and s.vrchat and s.captions else
                     f"{self.PUBLIC} Unfinished words can be wrong. The finished caption comes after them. Your typed "
                     "replies go first." + (f" {CAPTION_LANGUAGES[codes[1]]} comes only with the finished caption."
                                            if s.vrchat_second and codes[1:] and not (
                                                codes[1] in LIVE_CHAT and codes[1] in ("en", s.live_language())) else ""))
        row = self.switches["vrchat_second"]
        row.setEnabled(s.chats_live() and bool(codes[1:]))
        row.set_note("First turn on Also send finished captions." if not s.vrchat_captions else
                     "Not needed now: finished captions have both languages." if not s.chats_live() and codes[1:] else
                     "Only for two caption languages." if not codes[1:] else
                     f"This is a test. It is hard to read and changes quickly. Off: VRChat gets only {_names(codes)[0]}, and "
                     f"{_names(codes)[1]} stays in your window.")
        self.replies.set_note(f"To {' + '.join(replies)}" if replies else "Off")
        self.replies.setEnabled(s.vrchat)
        codes = codes if s.chats_both() else codes[:1]
        warning, names = [self.PUBLIC], _names(codes)
        if codes != ["en"]:
            warning.append(f"Sends {' and '.join(names)}.")
            warning += [f"{name}: {NOT_WELL}" if names[1:] else NOT_WELL
                        for code, name in zip(codes, names) if code in ARABIC_LETTERS]
            warning += [f"{name} is left out when it comes late or when people talk fast." for name in names[1:]]
            if "en" not in codes:
                warning.append("If translation fails, English stays out of the chatbox.")
        if s.source != "app:VRChat.exe":
            warning.append("Also words from Discord calls and videos! To stop that, choose VRChat under What to "
                           "listen to.")
        self.switches["vrchat_captions"].set_note(" ".join(warning))
        for row in self.categories.values():
            row.setEnabled(s.sounds and s.captions)
        self._show_engines()
        self._show_vr()
        self._show_voice()

    def _try_voice(self) -> None:
        self.voice_answer.setText("Please wait")
        self.voice_test.emit()

    def set_voice_state(self, state: VoiceState) -> None:
        self.voice_state = state
        self._show_voice()

    def current_voice(self) -> Voice | None:
        s = self._settings
        return choose(s.spoken_language(), self.voice_state.voices, s.voices)

    def _show_voice(self) -> None:
        s, state = self._settings, self.voice_state
        on = s.voice and s.vrchat
        self.switches["voice"].setEnabled(s.vrchat)
        self.switches["voice"].set_note("Everyone near you can hear it." if s.vrchat else
                                        "First turn on: Type replies to VRChat")
        for widget in (self.voice_text, self.typed_language, self.voice, self.voice_buttons, self.find_voices,
                       *self.ai_voices.values()):
            widget.setVisible(on)
        self.switches["voice_slow"].setVisible(False)
        self.voice_answer.setVisible(on and bool(self.voice_answer.text()))
        if not on:
            self.voice_answer.setText("")
            return
        code = s.spoken_language()
        language, voice = CAPTION_LANGUAGES[code], self.current_voice()
        if state.state == "off":
            lines = ["Looking for voices and for the virtual microphone."]
        else:
            lines = [state.problem] if state.problem else []
            if not state.microphone:
                lines.append("VRChat needs a virtual microphone to hear the voice. Press Get VB-CABLE. It is free "
                             "(donationware, from VB-Audio, www.vb-cable.com). Unzip it, run the setup as administrator, "
                             "and restart your PC.")
            else:
                lines.append(f"In VRChat, open Settings > Audio & Voice and choose the microphone “{state.microphone}”. "
                             "Then people hear this voice and not your real microphone. Do not forget to unmute.")
                if "Steam" in state.microphone:
                    lines.append("This one came with Steam. If people cannot hear the voice well, press Get VB-CABLE.")
            if not voice:
                more = [f"Press Windows voices, then Add voices, and choose {language}. Windows downloads it. "
                        "This can take 5 minutes."] if code in WINDOWS_LANGUAGES else []
                if any(code in info.languages for info in AI_VOICES.values()):
                    more.append("Or download an AI voice below." if more else "Download an AI voice below.")
                lines.append(f"There is no {language} voice yet. {' '.join(more)}" if more else
                             f"There is no {language} voice yet. Perhaps you find one under Find more voices below. "
                             "Without a voice, only your text is sent.")
            if state.ai:
                lines.append(state.ai)
        self.voice_text.setText("\n\n".join(lines))
        self.typed_language.set_note(CAPTION_LANGUAGES[s.voice_language] + (
            ". Used only when a translation does not work" if s.replies_translated() else ""))
        self.voice.set_note(f"{language}: {_voice_name(voice)}" if voice else f"{language}: no voice")
        self.voice.setEnabled(len(voices_for(code, state.voices)) > 1)
        self.switches["voice_slow"].setVisible(bool(voice and voice.ai == AI_VOICES["zonos"].name))
        self.voice_try.setEnabled(bool(voice and state.microphone and not state.problem))
        self.voice_cable.setVisible("VB-Audio" not in state.microphone)

    def show_voice_answer(self, text: str) -> None:
        self.voice_answer.setText(text)
        self._show_voice()

    def _pick_vr_place(self, place: str) -> None:
        for name, row in self.vr_places.items():
            row.setChecked(name == place)
        if place != self._settings.vr_place:
            self.changed.emit("vr_place", place)
            if place == "room":
                self.vr_pin.emit()

    def _pin_vr(self) -> None:
        self._pick_vr_place("room") if self._settings.vr_place != "room" else self.vr_pin.emit()

    def set_vr(self, state: str, message: str) -> None:
        self._vr = (state, message)
        self._show_vr()

    def _show_vr(self) -> None:
        s, (state, message) = self._settings, self._vr
        on = s.vr_panel
        for place, row in self.vr_places.items():
            row.setChecked(place == s.vr_place)
            row.setEnabled(on)
        in_hand = s.vr_place in ("left", "right")
        for name, stepper in self.vr_steps.items():
            stepper.setVisible(on and not (in_hand and name in ("vr_distance", "vr_height")))
        for button in (self.vr_pin_button, self.vr_test_button):
            button.setVisible(on)
        self.vr_state.setVisible(on)
        self.vr_state.setText({
            "ok": "The panel is on." + (" Is a controller off? Then it is in front of you." if in_hand else
                                        " Pin: you have 5 seconds to look at the right place."
                                        " Distance and height work at the next pin." if s.vr_place == "room"
                                        else ""),
            "error": message}.get(state, message or "Start SteamVR. The panel then comes by itself."))

    def set_xsoverlay(self, state: str, message: str) -> None:
        fallback = {"ok": "Connected to XSOverlay.", "error": "XSOverlay did not answer."}
        self.xsoverlay.setText(message or fallback.get(state, "XSOverlay is not open. That is fine."))


# ---------------------------------------------------------------- the window

class CaptionWindow(QWidget):
    settings_changed = Signal(object)
    repair_requested = Signal()
    delete_logs = Signal()
    look_logs = Signal()
    say = Signal(int, str)       # number of the reply, for show_reply_news
    say_in = Signal(int, str, str)  # the same, only in this language
    reply_in = Signal(str)       # the next reply goes to this language, "": the usual ones
    typing = Signal(bool)
    paused = Signal(bool)
    microphone = Signal(bool)    # the person turned it on or off
    vr_pin = Signal()
    vr_test = Signal()
    voice_look = Signal()
    voice_test = Signal()
    ai_voice = Signal(str, str)     # key, "download", "stop" or "remove"
    find_voices = Signal()          # look on Hugging Face
    open_link = Signal(str)      # a web page or a page of the Windows settings
    closing = Signal()
    update_check = Signal()
    update_wanted = Signal()
    update_cancelled = Signal()
    restart_wanted = Signal()

    def __init__(self, settings: Settings, languages: dict[str, str], categories: Sequence[Any],
                 list_sources: Callable[[], list[Source]],
                 list_microphones: Callable[[], list[Source]] = lambda: []) -> None:
        super().__init__()
        self.settings = settings
        self._languages = languages
        self._alerts = {category.key for category in categories if category.group == "alert"}
        self._status: dict[str, tuple[str, str]] = {}
        self._translation = ("checking", "")  # what the translator said last
        self._live_busy = False               # live translation pauses
        self._mic = ("waiting", "")           # what the microphone said last
        self._replies = 0                 # how many were typed
        self._reply_in = ""               # code of the language for the next reply only
        self._borrowed = False            # the translator was started for such a reply, so its news matters
        self._translator_notice = ""
        self._openers: dict[QWidget, QWidget] = {}  # where Back leads to, for pages that open from several places
        self._update = _Update()
        self._offer = self._update        # the newest version that was found
        self._update_closed: tuple[str, str] | None = None  # state and version of the bar that the person closed
        self._update_shown = False
        self._update_asked = False        # "Check now" was pressed and has no answer yet
        self._update_answer = False       # the bar shows the answer, because the person had left Settings
        self._update_stopped = False      # "Cancel" was pressed: news of that download can still be on its way
        self._paused = False
        self._talking = False
        self._notice_timer = QTimer(self, interval=12_000, singleShot=True)
        self._notice_timer.timeout.connect(lambda: self.set_status("notice", "ok", ""))

        self.setWindowTitle(f"{TITLE} {__version__}")
        self.setWindowIcon(_app_icon())
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, settings.on_top)
        QGuiApplication.styleHints().setColorScheme(Qt.ColorScheme.Dark)  # dark title bar and text menus
        palette = QPalette(QColor(RAISED), QColor(BACKGROUND))
        palette.setColor(QPalette.ColorRole.PlaceholderText, QColor("#93A1B8"))
        self.setPalette(palette)
        self.setFont(_font(17, QFont.Weight.Normal))
        self.setStyleSheet(STYLE)
        self.setMinimumSize(SMALLEST, 440)

        self.status = StatusBar()
        self.banner = Banner()
        self.translation_notice = _label("", "", wrap=True)
        self.translation_notice.setStyleSheet(f"font-size: 17px; font-weight: 600; color: {WARN}; background: {WARN_BACK};")
        self.translation_notice.setContentsMargins(16, 6, 16, 6)
        self.translation_notice.hide()
        self.update_bar = UpdatePanel()
        self.update_bar.setObjectName("news")
        self.update_bar.hide()
        self.view = CaptionView()
        self.speak = SpeakBar()
        self.reply = ReplyBar()
        main = QWidget()
        main.setObjectName("page")
        box = QVBoxLayout(main)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        box.addWidget(self.status)
        box.addWidget(self.banner)
        box.addWidget(self.translation_notice)
        box.addWidget(self.update_bar)
        box.addWidget(self.view, 1)
        box.addWidget(self.speak)
        box.addWidget(self.reply)

        self.settings_page = SettingsPage(settings, categories)
        self.source_page = SourcePage(list_sources)
        self.mic_page = MicPage(list_microphones, "Microphone")
        self.language_page = LanguagePage(languages)
        self.program_language_page = LanguagePage(PROGRAM_LANGUAGES, "Language of the program",
                                                  note="The language of Windows, when the program has it")
        for code, name in PROGRAM_LANGUAGES.items():
            self.program_language_page.rows[code].title = Raw(name)     # everybody finds the own one
        self.own_language_page = LanguagePage(
            languages, "My language",
            note="Finds the language by itself. For short sentences it is better to choose your language.")
        self.typed_language_page = LanguagePage(
            CAPTION_LANGUAGES, "The language that I type", first="en", note="")
        for code, row in self.typed_language_page.rows.items():
            if code not in WINDOWS_LANGUAGES:
                row.set_note("Only an AI voice speaks it" if any(code in info.languages for info in AI_VOICES.values())
                             else "Perhaps under Find more voices")
        self.voice_page = VoicePage()
        self.find_voices_page = FindVoicesPage()
        self.caption_language_pages = {
            name: LanguagePage(CAPTION_LANGUAGES, title, first="en", note="No extra files needed")
            for (_, name), title in zip(CAPTION_CHOICES, ("Caption language", "Second language"))}
        self.caption_language_page = self.caption_language_pages["caption_language"]
        self.quick_page = QuickLanguagePage()
        self.replies_page = RepliesPage()
        self.reply_language_pages = {
            name: LanguagePage(CAPTION_LANGUAGES, title, first="en", note="", not_well=ARABIC_LETTERS)
            for (_, name), title in zip(REPLY_CHOICES, ("Translate to", "Second language", "Third language"))}
        self.phrases_page = PhrasesPage()
        self.my_words_page = MyWordsPage(settings)
        self.notes_page = NotesPage()
        self.log_page = LogPage()
        self.pages = QStackedWidget(self)
        for page in (main, self.settings_page, self.source_page, self.language_page, self.program_language_page, self.replies_page, self.notes_page,
                     self.quick_page, *self.caption_language_pages.values(), *self.reply_language_pages.values(),
                     self.mic_page, self.own_language_page, self.typed_language_page, self.voice_page,
                     self.find_voices_page, self.phrases_page, self.my_words_page, self.log_page):
            self.pages.addWidget(page)
        self._main = main
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.pages)

        self.status.words.resized.connect(self._show_status)
        self.status.pause.toggled.connect(self._set_paused)
        self.status.clear.clicked.connect(self.view.clear)
        self.status.language.clicked.connect(self._open_quick_languages)
        self.quick_page.picked.connect(self._picked_quick_language)
        self.quick_page.changed.connect(self._change_setting)
        self.quick_page.open_list.connect(self._open_caption_languages)
        self.quick_page.back.connect(lambda: self.pages.setCurrentWidget(self._main))
        self.status.settings.clicked.connect(self.open_settings)
        self.speak.button.toggled.connect(self._set_microphone)
        self.reply.say.connect(self._send_reply)
        self.reply.typing.connect(self.typing)
        self.reply.language.clicked.connect(
            lambda: self._answer_in("") if self._reply_in else self._open_over(self.replies_page))
        self.reply.phrases.clicked.connect(self._open_phrases)
        self.view.can_answer = self._can_answer
        self.view.answer_in.connect(self._answer_in)
        self.view.fix_word.connect(self._open_my_words)
        self.view.listening.connect(self._open_listening)
        self.settings_page.my_words.clicked.connect(lambda: self._open_my_words())
        self.my_words_page.changed.connect(self._change)
        self.phrases_page.send.connect(self._send_phrase)
        self.phrases_page.changed.connect(lambda phrases: self._change("phrases", phrases))
        self.phrases_page.back.connect(self._close_phrases)
        self.status.arranged.connect(self._fit_bars)
        self.reply.arranged.connect(self._fit_bars)
        self.settings_page.back.connect(self._close_settings)
        self.settings_page.changed.connect(self._change_setting)
        self.settings_page.vr_pin.connect(self.vr_pin)
        self.settings_page.vr_test.connect(self.vr_test)
        self.settings_page.voice_look.connect(self.voice_look)
        self.settings_page.voice_test.connect(self.voice_test)
        self.settings_page.ai_voice.connect(self.ai_voice)
        self.settings_page.open_link.connect(self.open_link)
        self.settings_page.open_voices.connect(self._open_voices)
        self.settings_page.open_typed_language.connect(self._open_typed_language)
        self.typed_language_page.picked.connect(lambda code: self._picked("voice_language", code))
        self.voice_page.picked.connect(self._picked_voice)
        self.settings_page.open_find_voices.connect(lambda: self.pages.setCurrentWidget(self.find_voices_page))
        self.find_voices_page.look.connect(self.find_voices)
        self.find_voices_page.pressed.connect(self._pressed_found_voice)
        self.settings_page.open_logs.connect(self._open_logs)
        self.log_page.changed.connect(lambda on: self._change("send_logs", on))
        self.log_page.look.connect(self.look_logs)
        self.log_page.delete.connect(self._delete_logs)
        self.settings_page.open_sources.connect(self._open_sources)
        self.settings_page.open_languages.connect(self._open_languages)
        self.settings_page.open_caption_languages.connect(self._open_caption_languages)
        self.settings_page.open_replies.connect(lambda: self._open_over(self.replies_page))
        self.settings_page.open_mics.connect(self._open_mics)
        self.settings_page.open_own_language.connect(self._open_own_language)
        self.settings_page.check.connect(self._check_update)
        self.settings_page.repair.clicked.connect(self._request_repair)
        self.replies_page.changed.connect(self._change_replies)
        self.replies_page.pick.connect(self._pick_reply_language)
        self.replies_page.open_translator.connect(self.open_settings)
        for name, page in self.reply_language_pages.items():
            page.picked.connect(lambda code, name=name: self._picked_reply_language(name, code))
            page.back.connect(lambda: self.pages.setCurrentWidget(self.replies_page))
        for page in (self.replies_page, self.notes_page, self.my_words_page):
            page.back.connect(lambda page=page: self.pages.setCurrentWidget(self._openers.get(page, self._main)))
        for panel in (self.update_bar, self.notes_page.panel, self.settings_page.update_panel):
            panel.pressed.connect(self._update_pressed)
        self.source_page.picked.connect(lambda source: self._picked("source", source))
        self.language_page.picked.connect(lambda code: self._picked("language", code))
        self.settings_page.open_program_languages.connect(self._open_program_languages)
        self.program_language_page.picked.connect(lambda code: self._picked("program_language", code))
        self.mic_page.picked.connect(lambda source: self._picked("mic", source))
        self.own_language_page.picked.connect(lambda code: self._picked("mic_language", code))
        for name, page in self.caption_language_pages.items():
            page.picked.connect(lambda code, name=name: self._picked_caption_language(name, code))
            page.back.connect(lambda page=page: self.pages.setCurrentWidget(self._openers.get(page, self.settings_page)))
        for page in (self.source_page, self.language_page, self.program_language_page, self.mic_page, self.own_language_page, self.typed_language_page,
                     self.voice_page, self.find_voices_page, self.log_page):
            page.back.connect(lambda: self.pages.setCurrentWidget(self.settings_page))

        self._restore_geometry()
        self._apply()
        self._show_translation()
        self.reply.edit.setFocus()

    # ---- called by the program, always on the Qt thread

    def show_caption(self, caption: Caption) -> None:
        if self.view.show_caption(caption):
            self.settings_page.delays.append(caption.delay)

    def show_sound(self, sound: SoundEvent) -> None:
        if self.settings.sounds and sound.key not in self.settings.sounds_off:
            self.view.show_sound(sound, sound.key in self._alerts)

    def set_status(self, part: str, state: str, message: str) -> None:
        if part == "translation":
            page = self.settings_page
            seen = (state, message) != self._translation and not page.translation.visibleRegion().isEmpty()
            above = page.translator.isVisible() and page.translator.mapTo(page.area, QPoint()).y() < 0
            stay = self._stay_at(page.switches["vrchat"]) if above else None  # its text can get longer or shorter
            self._translation = (state, message)
            if state in ("off", "ready"):
                self._borrowed = False
            self._show_translation()
            if seen and page.repair.isVisible():  # only for a person who reads there
                QTimer.singleShot(0, self._show_translation_options)
            elif stay:
                stay()
            return
        if part == "live":
            self._live_busy = state == "waiting"
            self._show_translation()
            return
        if part == "vr":
            self.settings_page.set_vr(state, message)
            return
        if part == "xsoverlay":
            self.settings_page.set_xsoverlay(state, message)
            return
        if part == "pc":
            self.settings_page.set_pc(message)
            return
        if part == "engine":
            self.settings_page.set_engine(message)
            return
        if part == "times":
            self.settings_page.set_times(message)
            return
        if part == "notice" and state == "warning" and self._status.get("notice", ("", ""))[0] == "error":
            return  # never hide a failed reply or another problem behind a performance note
        self._status[part] = (state, _clean(message))
        if part == "notice":
            self._notice_timer.start() if state in ("error", "warning") else self._notice_timer.stop()
        self._show_status()

    def set_level(self, level: float) -> None:
        """How much of the sound meter to fill now, 0..1."""
        self.status.meter.set_level(level)

    def set_talking(self, talking: bool) -> None:
        if talking != self._talking:
            self._talking = talking
            self._show_status()

    # ---- status

    def _show_translation(self) -> None:
        """Keep file details in Settings, and always say what happens without the translator."""
        state, message = self._translation
        replies = bool(self._reply_codes())
        codes = self.settings.caption_languages()
        if not self.settings.captions:
            codes = ["en"]  # nothing to translate
        effects = [effect for effect, on in (("Showing only English for now." if codes[0] == "en" else
                                              "Showing English for now.", codes != ["en"]),
                                             ("Your reply waits for it." if self._reply_in and state in
                                              ("checking", "waiting") else "Your own words are sent for now.",
                                              replies)) if on]
        # One translator does every language, so only a single one can stand for the files.
        names = _names([code for code in codes if code != "en"])
        single = names[0] if len(names) == 1 and not replies else ""
        name, inside = single or "The translator", single or "the translator"
        notice = ""
        if not effects and not self._borrowed or state == "off":
            state, message = "off", ""
        elif state == "ready":
            message = message or (f"{single} captions are ready." if single else "The translator is ready.")
        else:
            short = {
                "checking": f"Checking files for {inside}.",
                "waiting": f"Starting {single} captions." if single else "Starting the translator.",
                "downloading": f"Downloading files for {inside}.",
                "missing": f"{name} needs files. Open Settings.",
                "error": f"{name} is unavailable. Open Settings.",
            }.get(state, "Waiting for translation.")
            notice = " ".join([short, *effects])
            missing = " ".join(effect for effect in effects if effect not in message)
            message = (message or short) + ("\n" + missing if missing else "")
        busy = ""
        if state == "ready" and self._live_busy and self.settings.live_language():
            only = "only in" if codes[0] == "en" else "in"
            busy = f"The graphics card is busy. Words are {only} English until a line is finished."
        page = self.settings_page
        self._translator_notice = notice
        self.translation_notice.setText(notice or busy)
        self.replies_page.set_translator(notice if replies else "")
        self.phrases_page.tell(self._reply_codes(), notice)
        page.translation.setText(message)
        page.translation.setVisible(bool(message))
        page.repair.setVisible(state in ("missing", "error"))
        page.translator.setVisible(bool(message))
        self._fit_bars()

    def _show_translation_options(self) -> None:
        page = self.settings_page
        if page.isVisible() and self.translation_notice.text():
            target = page.repair if page.repair.isVisible() else page.translation
            page.area.ensureWidgetVisible(target, 0, 20)

    def _request_repair(self) -> None:
        self._translation = ("checking", "")
        self._show_translation()
        self.repair_requested.emit()

    def _show_status(self) -> None:
        """Say the most important thing: a problem, then paused, then waiting, then talking."""
        parts = [self._status.get(part, ("waiting", "Starting")) for part in ("audio", "speech")]
        parts += [self._status.get(part, ("ok", "")) for part in ("sounds", "outputs")]
        if self.settings.captions:  # "off" is news from before: it starts again now
            parts = [("waiting", "Starting") if state == "off" else (state, message) for state, message in parts]
        errors = [message for state, message in parts if state == "error"]
        waits = [message for state, message in parts if state == "waiting"]
        error = bool(errors)
        long = errors[0] or "Something went wrong. Close the program and open it again." if error else ""
        if self._paused:
            light, words = "paused", "Paused"
        elif error:
            light, words = "error", "Problem"
        elif waits:
            light, words = "waiting", next((message for message in waits if message != "Starting"), "Starting")
            if not self.status.room_for(words):
                words, long = "Please wait", words
        elif not self.settings.captions:
            light, words = "off", "Captions are off"
        elif self._talking:
            light, words = "talking", "Someone is talking"
        else:
            light, words = "listening", "Listening"
        # For example a reply that did not arrive: news for a moment. The captions still work.
        notice_state, notice = self._status.get("notice", ("ok", ""))
        if notice_state == "error":
            long, error = notice, True
        if not long and self.speak.button.isChecked() and self._mic[0] == "error":
            long, error = self._mic[1], True
        if not long and notice_state == "warning":
            long = notice
        self.status.light.set_state(light)
        self.status.words.setText(words)
        self.banner.show_message(long, error)
        self._show_microphone()
        self._fit_bars()

    def _set_paused(self, paused: bool) -> None:
        self._paused = paused
        button = self.status.pause
        button.setText("Resume" if paused else "Pause")
        button.setAccessibleName(button.text())
        button.setProperty("primary", paused)
        _set_button_icon(button, "play" if paused else "pause")
        self.status.set_narrow(self.width() < 740)
        button.style().polish(button)
        self.status.meter.set_muted(paused)
        self._show_status()
        self.paused.emit(paused)

    # ---- the person's own voice

    def _set_microphone(self, on: bool) -> None:
        self._mic = ("waiting", "")
        self.speak.show_on(on)
        self._show_status()
        self.microphone.emit(on)

    def set_microphone(self, state: str, text: str) -> None:
        """News about the microphone, see Microphone in mic.py."""
        if self.speak.button.isChecked():
            old, self._mic = self._mic, (state, _clean(text))
            self._show_status() if "error" in (old[0], state) else self._show_microphone()

    def set_own_level(self, level: float) -> None:
        self.speak.meter.set_level(level)

    def hear_own_words(self, text: str) -> None:
        """A finished sentence. It can still come a moment after the microphone was turned off."""
        if not self.settings.speak:
            return
        if self.settings.speak_send:
            self._send_reply(text)
        else:
            self.reply.add(text)

    def _show_microphone(self) -> None:
        """Say the most important thing about it in one row."""
        state, text = self._mic
        speech = self._status.get("speech", ("waiting", ""))[0]
        if not self.speak.button.isChecked():
            ready = "Press the button, then speak. "
            self.speak.tell(ready + ("Your words go to VRChat as text." if self.settings.speak_send else
                                     "Your words come into the reply box."), DIM)
        elif state == "error":
            self.speak.tell("The microphone does not work.", WARN)
        elif speech == "error":
            self.speak.tell("Your words cannot become text now.", WARN)
        elif state == "words":
            self.speak.tell(Raw(text), LIVE, newest=True)
        elif state == "unclear":
            self.speak.tell("Not sent, not clear. Please say it again." + (f" ({own(text)})" if text else ""), WARN)
        elif state == "waiting":
            self.speak.tell(text or "Opening the microphone", DIM)
        elif speech != "ok":
            self.speak.tell("You can speak. The AI is starting, so your first words come later.", WARN)
        else:
            self.speak.tell("Speak now", GOOD)

    def _open_program_languages(self) -> None:
        self.program_language_page.open(self.settings.program_language)
        self.pages.setCurrentWidget(self.program_language_page)

    def _reword(self) -> None:
        """Show every text again, in the language that was chosen now."""
        self.setFont(_font(17, QFont.Weight.Normal))
        for widget in self.findChildren(QWidget):
            if hasattr(widget, "reword"):
                widget.reword()
        self.view.reword()
        self.status.set_narrow(self.width() < 740)

    def _open_mics(self) -> None:
        self.mic_page.open(self.settings.mic)
        self.pages.setCurrentWidget(self.mic_page)

    def _open_own_language(self) -> None:
        self.own_language_page.open(self.settings.mic_language)
        self.pages.setCurrentWidget(self.own_language_page)

    # ---- replies

    def show_reply_news(self, reply: Reply) -> None:
        self.view.show_reply_news(reply)

    def show_problem_log(self, news: LogNews) -> None:
        self.settings_page.logs_card.setVisible(news.possible)
        self.log_page.tell(news)

    def _open_logs(self) -> None:
        self.log_page.on.setChecked(self.settings.send_logs)
        self.log_page.open()
        self.pages.setCurrentWidget(self.log_page)

    def _delete_logs(self) -> None:
        self.log_page.on.setChecked(False)
        if self.settings.send_logs:
            self._change("send_logs", False)
        self.delete_logs.emit()

    def show_voice_state(self, state: VoiceState) -> None:
        self.settings_page.set_voice_state(state)
        self._mark_found_voices()

    def show_voice_news(self, news: Spoken) -> None:
        if news.id:
            self.view.show_voice_news(news)
        else:
            self.settings_page.show_voice_answer(news.text)

    def show_ai_voice(self, state: AiVoiceState) -> None:
        if state.key in GRAPHICS_ENGINES:
            self.settings_page.show_engine(state)
            return
        (self.settings_page.ai_voices.get(state.key) or self.find_voices_page).show_state(state)

    def show_found_voices(self, news: FoundVoices) -> None:
        self.find_voices_page.show_voices(news)
        self._mark_found_voices()

    def _mark_found_voices(self) -> None:
        """Say at each found voice on this PC whether it speaks. There is no other way to see it."""
        here = self.find_voices_page.here()
        others = self.settings_page.voice_state.voices
        voices = [*others, *(voice for voice in here.values() if voice.id not in {other.id for other in others})]
        now = self.settings.spoken_language()
        for id, box in self.find_voices_page.boxes.items():
            code, text = box.found.code, ""
            if id in here and (best := choose(code, voices, self.settings.voices)) and best.id == id:
                language = CAPTION_LANGUAGES[code]
                text = "This voice speaks your words now." if code == now else (
                    f"This voice speaks when your words are {language}. For that, go back and choose {language} under "
                    "The language that I type, or translate your replies into it.")
            box.show_used(text)

    def _pressed_found_voice(self, id: str, action: str) -> None:
        if action != "use":
            self.ai_voice.emit(id, action)
            return
        code = self.find_voices_page.boxes[id].found.code
        same = {voice.id for voice in voices_for(code, self.settings_page.voice_state.voices)}
        self._change("voices", [*(one for one in self.settings.voices if one not in {*same, id}), id])

    def _open_voices(self) -> None:
        page, voice = self.settings_page, self.settings_page.current_voice()
        if voice:
            self.pages.setCurrentWidget(self.voice_page)
            self.voice_page.open_for(voices_for(self.settings.spoken_language(), page.voice_state.voices), voice)

    def _open_typed_language(self) -> None:
        self.pages.setCurrentWidget(self.typed_language_page)
        self.typed_language_page.open(self.settings.voice_language)

    def _picked_voice(self, voice_id: str) -> None:
        same = {voice.id for voice in voices_for(self.settings.spoken_language(), self.settings_page.voice_state.voices)}
        self._picked("voices", [*(id for id in self.settings.voices if id not in same), voice_id])

    def _send_reply(self, text: str) -> None:
        self._replies += 1
        waits = self._reply_in or self.settings.replies_translated()
        self.view.add_reply(Reply(self._replies, text, sent="" if waits else text))
        self.view.follow()
        # The answers come back through show_reply_news.
        if self._reply_in:
            self.say_in.emit(self._replies, text, self._reply_in)
            self._answer_in("")
        else:
            self.say.emit(self._replies, text)

    def _can_answer(self, name: str) -> str:
        """The code for "Reply in ...", or "" when that would change nothing.

        The program knows for sure what the person types only with the computer voice. Else it is probably the language
        of the captions.
        """
        code, settings = code_of(name), self.settings
        typed = settings.voice_language if settings.voice else settings.caption_language
        usual = settings.reply_languages() or [typed]
        return code if settings.vrchat and code and usual != [code] else ""

    def _answer_in(self, code: str) -> None:
        """Only the next reply goes to this language. "" takes that back."""
        self._reply_in = code
        self._borrowed = self._borrowed or bool(code) and self._translation[0] != "ready"
        if code and self._translation[0] == "off":
            self._translation = ("checking", "")
        self._show_reply_languages()
        self.reply_in.emit(code)  # the translator can start now
        self._show_translation()
        if code:
            self.reply.edit.setFocus()

    def _reply_codes(self) -> list[str]:
        return [self._reply_in] if self._reply_in else self.settings.reply_languages()

    def _show_reply_languages(self) -> None:
        names = _names(self._reply_codes())
        self.reply.set_languages(names, bool(self._reply_in), self._reply_in in ARABIC_LETTERS)
        self.phrases_page.tell(self._reply_codes(), self._translator_notice)

    def _open_phrases(self) -> None:
        self.phrases_page.open(self.settings.phrases)
        self.pages.setCurrentWidget(self.phrases_page)

    def _send_phrase(self, text: str) -> None:
        self.pages.setCurrentWidget(self._main)  # the person sees what happens to it
        self.reply.came = time.monotonic()
        self._send_reply(text)

    def _close_phrases(self) -> None:
        self.phrases_page.finish_changes()
        self.pages.setCurrentWidget(self._main)

    def _change_replies(self, name: str, value: object) -> None:
        self._change(name, value)
        language = dict(REPLY_CHOICES)[name]
        if value and not getattr(self.settings, language):
            self._pick_reply_language(language)

    def _pick_reply_language(self, name: str) -> None:
        page = self.reply_language_pages[name]
        self.pages.setCurrentWidget(page)
        page.open(getattr(self.settings, name))

    def _picked_reply_language(self, name: str, code: str) -> None:
        if code != getattr(self.settings, name):
            self._change(name, code)
        self.pages.setCurrentWidget(self.replies_page)

    # ---- new versions

    def show_update(self, status: UpdateStatus) -> None:
        """News about a new version. What the person did not ask for stays quiet when there is nothing to do."""
        if status.state == "checking":
            if status.asked:
                self._show_update_answer("Looking for a new version.")
            return
        if status.state == "downloading" and self._update_stopped:
            return
        busy = self._update.state in ("downloading", "ready")
        if status.state in ("none", "error") and not (status.asked or busy):
            if status.state == "none" and self._update.state == "available":
                self._offer = self._update = _Update()
                self._show_update()
            return
        new = _Update(status.state, status.version or self._offer.version, status.notes, status.percent, status.message,
                      status.size)
        if new.state in ("available", "downloading", "ready"):
            self._offer = new
        elif new.state == "none":
            self._offer = _Update()
        elif self._offer.version:  # after an error it can be tried again
            self._offer = replace(self._offer, state="available", message="")
        # An answer to "Check now" stands under that button. Only a person who has left Settings needs the bar.
        seen = self._update_asked and self.pages.currentWidget() is self.settings_page
        self._update_answer = self._update_asked and not seen
        self._update_asked = False
        if new.state in ("none", "error"):
            self._update_closed = (new.state, new.version) if seen else None
        self._update = new
        self._show_update()
        if seen:
            QTimer.singleShot(0, self._show_update_panel)

    def _update_words(self) -> tuple[str, str]:
        """The whole sentence, and a few words for a window without room."""
        update = self._update
        message = _clean(update.message)
        return {
            "none": ("You have the newest version.", "No new version"),
            "available": (f"New version {update.version} is available.", f"New version {update.version}"),
            "downloading": (message or f"Downloading {update.version}: {update.percent}%",
                            message or f"Downloading: {update.percent}%"),
            "ready": ("The new version is ready. Press Restart now: Voice Captions closes and opens again after a few "
                      "seconds.", "The new version is ready"),
            "error": (message or "The update did not work. Please try again later.",
                      "The update did not work"),
        }.get(update.state, ("", ""))

    def _show_update(self) -> None:
        update, offer = self._update, self._offer
        words, short = self._update_words()
        percent = update.percent if update.state == "downloading" else None
        ignored = update.version == self.settings.ignored_update
        shown = bool(words) and (update.state, update.version) != self._update_closed
        if update.state == "available" and ignored and not self._update_answer:
            shown = False
        problem = update.state == "error"
        again = ["update"] if offer.version else []
        on_bar = {"available": ["update", "ignore", "notes"], "downloading": ["cancel"], "ready": ["restart", "later"],
                  "none": ["close"], "error": [*again, "close"]}.get(update.state, [])
        in_settings = words
        if problem and not again:
            words += " You can try again in Settings: press Check now."
        for panel in (self.update_bar, self.notes_page.panel):
            panel.buttons["update"].setText("Try again" if problem else "Update")
            panel.buttons["update"].setAccessibleName(panel.buttons["update"].text())
        self.update_bar.tell(words, short, on_bar, percent, problem)
        self._update_shown = shown
        self._fit_bars()

        names = {"available": again, "error": again, "downloading": ["cancel"], "ready": ["restart"]
                 }.get(update.state, [])
        # The page can stand for a bar that is too small for its buttons, so it has all of them.
        more = [name for name in on_bar if shown and name != "notes" and name not in names]
        self.notes_page.panel.tell(words, "", names + more, percent, problem)
        self.notes_page.show_notes(offer.version, offer.notes, offer.size)
        panel = self.settings_page.update_panel
        panel.buttons["update"].setText(f"Update to {offer.version}")
        panel.buttons["update"].setAccessibleName(f"Update to {offer.version}")
        panel.tell(in_settings, "", names + (["notes"] if offer.version else []), percent, problem)
        panel.setVisible(bool(words))

    def _show_update_answer(self, words: str) -> None:
        panel = self.settings_page.update_panel
        panel.tell(words, "", ())
        panel.show()
        QTimer.singleShot(0, self._show_update_panel)

    def _show_update_panel(self) -> None:
        self.settings_page.area.ensureWidgetVisible(self.settings_page.update_panel, 0, 20)

    def _fit_bars(self) -> None:
        """In a low window the bar for updates gets smaller, or waits until a warning is gone, and the notice about
        the translator waits too, so that captions still have room. Settings always has the same news."""
        bar, notice, width = self.update_bar, self.translation_notice, self.width()

        def height(part: QWidget) -> int:
            return part.heightForWidth(width) if part.hasHeightForWidth() else part.sizeHint().height()

        room = self.height() - sum(height(part) for part in (self.status, self.banner, self.speak, self.reply) if not part.isHidden())
        fits = bool(notice.text()) and (self.banner.isHidden() or room - height(notice) >= 60)
        notice.setVisible(fits)
        room -= height(notice) if fits else 0
        if not self._update_shown:
            bar.hide()
            return
        full, low = bar.full_height(width), TARGET + 16
        bar.fit(width, full > low and room - full < 110)
        bar.setVisible(room - (low if bar.small else full) >= 70)

    def _check_update(self) -> None:
        self._update_asked = True
        self._show_update_answer("Looking for a new version.")
        self.update_check.emit()

    def _update_pressed(self, name: str) -> None:
        update, focus = self._update, self.focusWidget()
        if name == "notes":
            self._open_over(self.notes_page)
            return
        self._update_answer = False
        if name in ("ignore", "later", "close"):
            if name == "ignore":
                self._change("ignored_update", update.version)
            elif name == "later":
                self._update_closed = (update.state, update.version)
            else:  # the offer stays in Settings
                self._update, self._update_closed = self._offer, ("available", self._offer.version)
            if self.pages.currentWidget() is self.notes_page:
                self.notes_page.back.emit()
        elif name == "update":
            self._update_closed, self._update_stopped = None, False
            if self.settings.ignored_update:
                self._change("ignored_update", "")
            self._offer = self._update = replace(self._offer, state="downloading", percent=0, message="")
            self.update_wanted.emit()
        elif name == "cancel":
            self._offer = self._update = replace(self._offer, state="available", message="")
            self._update_stopped = True
            self.update_cancelled.emit()
        else:
            self.restart_wanted.emit()
        self._show_update()
        if focus and self.update_bar.isAncestorOf(focus) and self.update_bar.isHidden():
            self.reply.edit.setFocus()

    # ---- settings

    def _open_my_words(self, sample: str = "") -> None:
        self.my_words_page.open(sample)
        self._open_over(self.my_words_page)

    def _open_listening(self) -> None:
        self.open_settings()
        self.settings_page.area.ensureWidgetVisible(self.settings_page.switches["retry_unclear"])

    def open_settings(self) -> None:
        if self.settings.voice:
            self.voice_look.emit()
        self._show_links()
        self.pages.setCurrentWidget(self.settings_page)
        if self.translation_notice.text():
            QTimer.singleShot(0, self._show_translation_options)

    def _close_settings(self) -> None:
        self.pages.setCurrentWidget(self._main)
        if self._update.state == "error" and self._offer.version and self._update_closed:
            # The answer to "Check now" was read here. The version that was found before is still good.
            self._update, self._update_closed = self._offer, None
            self._show_update()

    def _stay_at(self, row: QWidget) -> Callable[[], None]:
        """Call the answer after a card above this row of the settings has changed. Then the row is where it was."""
        page = self.settings_page
        bar, place = page.area.verticalScrollBar(), row.mapTo(page, QPoint()).y()

        def stay(again: bool = True) -> None:
            for part in (page.translator, page.content):  # the new heights now, not only before the next picture
                QGuiApplication.sendEvent(part, QEvent(QEvent.Type.LayoutRequest))
            bar.setValue(bar.value() + row.mapTo(page, QPoint()).y() - place)
            if again:  # a card that was just shown has its final height a moment later
                QTimer.singleShot(0, lambda: stay(False))

        return stay

    def _open_over(self, page: Page) -> None:
        """Open a page that has more than one way in. Back leads to the page that is open now."""
        if self.pages.currentWidget() is not page:
            self._openers[page] = self.pages.currentWidget()
        self.pages.setCurrentWidget(page)

    def _open_sources(self) -> None:
        self.source_page.open(self.settings.source)
        self.pages.setCurrentWidget(self.source_page)

    def _open_languages(self) -> None:
        self.language_page.open(self.settings.language)
        self.pages.setCurrentWidget(self.language_page)

    def _change_setting(self, name: str, value: object) -> None:
        self._change(name, value)
        if name == "caption_second" and value and len(self.settings.caption_languages()) == 1:
            self._open_caption_languages("caption_second_language")  # the same language twice says nothing new

    def _open_caption_languages(self, name: str) -> None:
        self._open_over(self.caption_language_pages[name])
        self.caption_language_pages[name].open(getattr(self.settings, name))

    def _picked_caption_language(self, name: str, code: str) -> None:
        if self._openers.get(self.caption_language_pages[name]) is not self.quick_page:
            self._picked(name, code)
        elif name == "caption_language":
            self._picked_quick_language(code)
        else:
            self.pages.setCurrentWidget(self._main)
            if code != self.settings.caption_second_language:
                self._change(name, code)

    def _open_quick_languages(self) -> None:
        self.quick_page.open()
        self.pages.setCurrentWidget(self.quick_page)

    def _picked_quick_language(self, code: str) -> None:
        """Back to the captions at once. The second language, when it is chosen here, changes places with the first."""
        settings, old = self.settings, self.settings.caption_language
        self.pages.setCurrentWidget(self._main)
        if code == old:
            self.quick_page.refresh(settings)  # its row has checked itself
            return
        if settings.caption_second and code == settings.caption_second_language:
            settings.caption_second_language = old
        self._change("caption_language", code)

    def _picked(self, name: str, value: str) -> None:
        self.pages.setCurrentWidget(self.settings_page)
        if value != getattr(self.settings, name):
            self._change(name, value)

    def _change(self, name: str, value: object) -> None:
        needed = self.settings.needs_translator()
        row = self.settings_page.switches.get(name)
        stay = self._stay_at(row) if row else None
        if name.startswith("caption_"):
            self.settings.quick_languages = self.settings.quick_choices()  # the one that was in use stays in reach
        setattr(self.settings, name, value)
        if name.startswith("caption_"):
            self.settings.quick_languages = self.settings.quick_choices()
        if name == "program_language" and program_words.choose(value):
            self._reword()
        if self._reply_in and not self.settings.vrchat:
            self._answer_in("")
        if self.settings.needs_translator() and not needed:
            self._translation = ("checking", "")
        self._show_translation()
        self._apply()
        self.settings_page.refresh()
        self._mark_found_voices()
        if stay and self.settings.needs_translator() != needed:  # a card above comes or goes
            stay()
        self.settings_changed.emit(self.settings)

    def _apply(self) -> None:
        self.view.set_style(self.settings.font_size, self.settings.show_language)
        self.view.captions = self.settings.captions
        self.view.viewport().update()
        if not self.settings.captions:
            self.status.pause.setChecked(False)
        self.status.pause.setEnabled(self.settings.captions)
        self.status.language.setEnabled(self.settings.captions)
        self.status.set_languages(self.settings.caption_languages())
        self.quick_page.refresh(self.settings)
        speaks = self.settings.vrchat and self.settings.speak
        if not speaks:
            self.speak.button.setChecked(False)
        self.speak.setVisible(speaks)
        self.setMinimumHeight(440 + (90 if speaks else 0))  # one row more, and warnings must still fit
        self._show_status()
        self.reply.setVisible(self.settings.vrchat)
        self._show_reply_languages()
        self.replies_page.refresh(self.settings)
        self._show_links()
        self._keep_on_top(self.settings.on_top)

    def _show_links(self) -> None:
        source = self.source_page.name_of(self.settings.source)
        language = self._languages.get(self.settings.language, "")
        self.status.source.setText(source if self.settings.captions else "")
        self.settings_page.mic.set_note(self.mic_page.name_of(self.settings.mic))
        own = self._languages.get(self.settings.mic_language, "")
        self.settings_page.own_language.set_note(own or "Auto: finds the language by itself")
        self.settings_page.source.set_note(source)
        self.settings_page.language.set_note(language or "Auto: finds the language by itself")

    def _keep_on_top(self, on: bool) -> None:
        """Change the live native window. QWidget.setWindowFlag would make a new one, and XSOverlay would lose it."""
        flag = Qt.WindowType.WindowStaysOnTopHint
        if bool(self.windowFlags() & flag) == on:
            return
        if handle := self.windowHandle():
            handle.setFlag(flag, on)
        self.overrideWindowFlags(self.windowFlags() | flag if on else self.windowFlags() & ~flag)

    # ---- window

    def _restore_geometry(self) -> None:
        saved = self.settings.geometry
        # QRect stops with an error at numbers that are too large, as in a damaged settings file.
        wanted = QRect(*saved) if len(saved) == 4 and max(map(abs, saved)) < 100_000 else QRect()
        # The strip that is needed to grab the window with a pointer must be on a screen that exists now.
        handle = QRect(wanted.x(), wanted.y() - 30, wanted.width(), 60)
        for screen in QGuiApplication.screens():
            area = screen.availableGeometry()
            seen = area.intersected(handle)
            if wanted.isValid() and seen.width() >= 120 and seen.height() >= 30:
                self.setGeometry(QRect(wanted.topLeft(), wanted.size().boundedTo(area.size())))
                return
        area = QGuiApplication.primaryScreen().availableGeometry()
        size = QSize(900, 600).boundedTo(area.size() - QSize(40, 80))
        self.setGeometry(QRect(area.center() - QPoint(size.width() // 2, size.height() // 2), size))

    def resizeEvent(self, event: QResizeEvent) -> None:
        self.status.set_narrow(event.size().width() < 740)
        self.speak.set_narrow(event.size().width() < 740)
        self._fit_bars()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        page = self.pages.currentWidget()
        if event.key() == Qt.Key.Key_Escape and isinstance(page, Page):
            page.back.emit()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        area = self.normalGeometry() if self.isMaximized() or self.isMinimized() else self.geometry()
        if area.isValid():
            self.settings.geometry = [area.x(), area.y(), area.width(), area.height()]
        self.phrases_page.finish_changes()
        self.closing.emit()
        event.accept()
