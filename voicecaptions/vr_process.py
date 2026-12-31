"""The caption panel in SteamVR. It runs as its own process, see vr.py.

SteamVR ends every program that is connected to it when it closes. So only this small process connects,
and the captions go on. It never starts SteamVR. It reads one JSON object per line and answers in the same way.
"""

from __future__ import annotations

import ctypes
import json
import math
import os
import queue
import sys
import threading
import time
from collections.abc import Callable
from ctypes import POINTER, byref, c_bool, c_char_p, c_float, c_int32, c_size_t, c_uint32, c_uint64, c_void_p

# From openvr_capi.h, OpenVR SDK 2.18.4 (Valve, BSD-3-Clause): the place of each function in its table.
SYSTEM, OVERLAY = b"FnTable:IVRSystem_026", b"FnTable:IVROverlay_029"
GET_ADAPTER, GET_POSES, GET_HAND, IS_ON, POLL_EVENT, ACKNOWLEDGE_QUIT = 8, 12, 18, 21, 30, 47
CREATE, DESTROY, ERROR_NAME, SET_FLAG, SET_ALPHA, SET_ORDER, SET_WIDTH = 1, 3, 8, 11, 16, 20, 22
PLACE_IN_ROOM, PLACE_ON_DEVICE, SHOW, HIDE, SET_TEXTURE = 33, 35, 43, 44, 61
BACKGROUND = 3              # the kind of program that never starts SteamVR
STANDING = 1
QUIT = 700
FLAGS = (1 << 15, 1 << 21, 1 << 29)   # visible in the dashboard, premultiplied, no grey back
NO_SERVER, NO_HEADSET, NOT_INSTALLED = {121}, {108, 126}, {100, 102, 110}

PIXELS = (1200, 360)
ON_HAND = 0.36              # a panel on a hand is nearer to the eyes, so it is this much smaller
HANDS = {"left": 1, "right": 2}
NOBODY = 0xFFFFFFFF         # the number of a controller that is not there
RETRY = 3.0                 # seconds between looks for SteamVR
PICTURE_EVERY = 0.09        # at most eleven pictures in a second
LOOK_FOR_HANDS = 1.0


class VrError(Exception):
    """With a text for the person."""


class Closed(Exception):
    """SteamVR closes, so this process has to go."""


class Matrix(ctypes.Structure):
    _fields_ = [("m", c_float * 4 * 3)]


class Pose(ctypes.Structure):
    _fields_ = [("matrix", Matrix), ("speed", c_float * 3), ("turning", c_float * 3), ("result", c_int32),
                ("valid", c_bool), ("connected", c_bool)]


class Event(ctypes.Structure):
    _fields_ = [("kind", c_uint32), ("device", c_uint32), ("age", c_float), ("data", c_uint64 * 6)]


class Texture(ctypes.Structure):
    _fields_ = [("handle", c_void_p), ("kind", c_int32), ("colours", c_int32)]


class _TextureDescription(ctypes.Structure):
    _fields_ = [(name, c_uint32) for name in ("width", "height", "mips", "array", "format", "samples", "quality",
                                              "usage", "bind", "cpu", "misc")]


def _method(thing: c_void_p, number: int, *kinds, result=ctypes.HRESULT):
    """Method `number` of a COM object."""
    table = ctypes.cast(thing, POINTER(POINTER(c_void_p)))[0]
    call = ctypes.WINFUNCTYPE(result, c_void_p, *kinds)(table[number])
    return lambda *values: call(thing, *values)


def _release(thing: c_void_p | None) -> None:
    if thing:
        _method(thing, 2, result=c_uint32)()


class Picture:
    """One Direct3D 11 texture, on the graphics card that SteamVR uses."""

    def __init__(self, width: int, height: int, adapter: int | None) -> None:
        """adapter None: calculate on the processor. Only the tests do that."""
        self.width, self.height = width, height
        self._device, self._context, self.texture = c_void_p(), c_void_p(), c_void_p()
        card = self._card(adapter) if adapter is not None else c_void_p()
        create = ctypes.WinDLL("d3d11").D3D11CreateDevice
        create.argtypes = [c_void_p, c_uint32, c_void_p, c_uint32, c_void_p, c_uint32, c_uint32, c_void_p, c_void_p,
                           c_void_p]
        create.restype = ctypes.HRESULT
        try:
            create(card, 0 if card else 5, None, 0x20, None, 0, 7, byref(self._device), None, byref(self._context))
        finally:
            _release(card)
        self.texture = self.make(usage=0, bind=8, cpu=0)

    @staticmethod
    def _card(number: int) -> c_void_p:
        factory, card = c_void_p(), c_void_p()
        name = (ctypes.c_ubyte * 16).from_buffer_copy(
            bytes.fromhex("78ae0a776ff2ba4da829253c83d1b387"))   # IDXGIFactory1
        create = ctypes.WinDLL("dxgi").CreateDXGIFactory1
        create.argtypes, create.restype = [c_void_p, c_void_p], ctypes.HRESULT
        create(byref(name), byref(factory))
        try:
            _method(factory, 12, c_uint32, c_void_p)(max(number, 0), byref(card))
        finally:
            _release(factory)
        return card

    def make(self, usage: int, bind: int, cpu: int) -> c_void_p:
        texture = c_void_p()
        shape = _TextureDescription(self.width, self.height, 1, 1, 28, 1, 0, usage, bind, cpu, 0)   # 28: RGBA, 8 bit
        _method(self._device, 5, c_void_p, c_void_p, c_void_p)(byref(shape), None, byref(texture))
        return texture

    def draw(self, pixels: bytes) -> None:
        if len(pixels) != self.width * self.height * 4:
            raise ValueError("wrong size")
        _method(self._context, 48, c_void_p, c_uint32, c_void_p, c_char_p, c_uint32, c_uint32, result=None)(
            self.texture, 0, None, pixels, self.width * 4, 0)
        self.flush()

    def flush(self) -> None:
        _method(self._context, 111, result=None)()

    @property
    def lost(self) -> bool:
        """Windows restarted the graphics card."""
        return _method(self._device, 39, result=c_int32)() != 0

    def close(self) -> None:
        for name in ("texture", "_context", "_device"):
            _release(getattr(self, name))
            setattr(self, name, None)


def _call(table, number: int, result, *kinds):
    return ctypes.WINFUNCTYPE(result, *kinds)(table[number])


def pinned(head: Matrix, distance: float, drop: float) -> Matrix:
    """A place in the room, in front of the face. It stands straight, also when the head is tilted."""
    m = head.m
    x, z = -m[0][2], -m[2][2]                       # where the face looks, seen from above
    if math.hypot(x, z) < 0.2:                      # straight up or down: the top of the head shows the way
        x, z = (m[0][1], m[2][1]) if m[1][2] > 0 else (-m[0][1], -m[2][1])
    length = math.hypot(x, z) or 1.0
    x, z = x / length, z / length
    place = Matrix()
    for row, values in enumerate(((-z, 0, -x, m[0][3] + x * distance), (0, 1, 0, m[1][3] - drop),
                                  (x, 0, -z, m[2][3] + z * distance))):
        for column, value in enumerate(values):
            place.m[row][column] = value
    return place


def before_the_face(distance: float, drop: float) -> Matrix:
    """Seen from the head: a little down, and leaned back so that it faces the eyes."""
    angle = -math.atan2(drop, distance)
    c, s = math.cos(angle), math.sin(angle)
    place = Matrix()
    for row, values in enumerate(((1, 0, 0, 0), (0, c, -s, -drop), (0, s, c, -distance))):
        for column, value in enumerate(values):
            place.m[row][column] = value
    return place


def on_hand(hand: str) -> Matrix:
    """Above the controller, leaned back and turned a little to the face, when the controller points away."""
    lean, turn = math.radians(-45), math.radians(12 if hand == "left" else -12)
    c, s, tc, ts = math.cos(lean), math.sin(lean), math.cos(turn), math.sin(turn)
    place = Matrix()
    for row, values in enumerate(((tc, ts * s, ts * c, 0), (0, c, -s, 0.13), (-ts, tc * s, tc * c, 0.02))):
        for column, value in enumerate(values):
            place.m[row][column] = value
    return place


class Panel:
    """The panel in SteamVR."""

    def __init__(self, library, key: str, name: str, make_picture=Picture) -> None:
        self._library = library
        library.VR_InitInternal2.argtypes = [POINTER(c_int32), c_int32, c_char_p]
        library.VR_GetGenericInterface.argtypes = [c_char_p, POINTER(c_int32)]
        library.VR_GetGenericInterface.restype = c_void_p
        self._picture, self._handle, self._shown = None, c_uint64(0), False
        self._hand = NOBODY
        error = c_int32(0)
        library.VR_InitInternal2(byref(error), BACKGROUND, None)
        if error.value:
            raise VrError(self._reason(error.value))
        try:
            self._system, self._overlay = self._table(SYSTEM), self._table(OVERLAY)
            self._do(CREATE, [c_char_p, c_char_p, c_void_p], key.encode(), name.encode(), byref(self._handle))
            for flag in FLAGS:
                self._set(SET_FLAG, [c_int32, c_bool], flag, True)
            self._set(SET_ORDER, [c_uint32], 10)
            adapter = c_int32(0)
            _call(self._system, GET_ADAPTER, None, POINTER(c_int32))(byref(adapter))
            self._picture = make_picture(*PIXELS, adapter.value)
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _reason(error: int) -> str:
        if error in NO_SERVER:
            return "Start SteamVR. The panel then comes by itself."
        if error in NO_HEADSET:
            return "SteamVR does not find the headset."
        if error in NOT_INSTALLED:
            return "SteamVR is not installed on this PC."
        return f"SteamVR does not answer (error {error})."

    def _table(self, name: bytes):
        error = c_int32(0)
        table = self._library.VR_GetGenericInterface(name, byref(error))
        if not table or error.value:
            raise VrError("This SteamVR is too old. Please update SteamVR.")
        return ctypes.cast(table, POINTER(c_void_p))

    def _do(self, number: int, kinds: list, *values) -> None:
        error = _call(self._overlay, number, c_int32, *kinds)(*values)
        if error:
            name = _call(self._overlay, ERROR_NAME, c_char_p, c_int32)(error)
            raise VrError(f"SteamVR says: {(name or b'?').decode('ascii', 'replace')} (step {number})")

    def _set(self, number: int, kinds: list, *values) -> None:
        self._do(number, [c_uint64, *kinds], self._handle, *values)

    def pin(self, distance: float, drop: float) -> list[float]:
        """A place in the room, where the face looks now. It is the same for `place` later."""
        pose = Pose()
        _call(self._system, GET_POSES, None, c_int32, c_float, c_void_p, c_uint32)(STANDING, 0.0, byref(pose), 1)
        if not pose.valid:
            raise VrError("SteamVR does not see the headset. Put it on and try again.")
        return [value for row in pinned(pose.matrix, distance, drop).m for value in row]

    def place(self, where: str, width: float, distance: float, drop: float, alpha: float, matrix: list | None) -> None:
        """where: "face", "left", "right" or "room". Without the hand or the pin it is in front of the face."""
        self._set(SET_ALPHA, [c_float], alpha)
        self._hand = self.find_hand(where)
        if self._hand != NOBODY:
            self._set(SET_WIDTH, [c_float], width * ON_HAND)
            self._set(PLACE_ON_DEVICE, [c_uint32, c_void_p], self._hand, byref(on_hand(where)))
            return
        self._set(SET_WIDTH, [c_float], width)
        if where == "room" and matrix:
            fixed = Matrix()
            for number, value in enumerate(matrix):
                fixed.m[number // 4][number % 4] = value
            self._set(PLACE_IN_ROOM, [c_int32, c_void_p], STANDING, byref(fixed))
        else:
            self._set(PLACE_ON_DEVICE, [c_uint32, c_void_p], 0, byref(before_the_face(distance, drop)))

    def find_hand(self, where: str) -> int:
        if where not in HANDS:
            return NOBODY
        number = _call(self._system, GET_HAND, c_uint32, c_int32)(HANDS[where])
        # SteamVR can still know the number of a controller that sleeps.
        return number if number != NOBODY and _call(self._system, IS_ON, c_bool, c_uint32)(number) else NOBODY

    def hand_changed(self, where: str) -> bool:
        """A controller was turned on or off, or SteamVR gave it another number."""
        return self.find_hand(where) != self._hand

    def show(self, pixels: bytes) -> None:
        self._picture.draw(pixels)
        if self._picture.lost:
            raise VrError("The graphics card had a problem. Trying again.")
        texture = Texture(self._picture.texture.value, 0, 1)   # Direct3D, normal colours
        self._set(SET_TEXTURE, [c_void_p], byref(texture))
        self._picture.flush()
        if not self._shown:
            self._set(SHOW, [])
            self._shown = True

    def hide(self) -> None:
        if self._shown:
            self._set(HIDE, [])
            self._shown = False

    def look(self) -> None:
        """Read the news of SteamVR. Closed when it ends."""
        event, poll = Event(), _call(self._system, POLL_EVENT, c_bool, c_void_p, c_uint32)
        while poll(byref(event), ctypes.sizeof(event)):
            if event.kind == QUIT:
                _call(self._system, ACKNOWLEDGE_QUIT, None)()
                raise Closed

    def close(self) -> None:
        try:
            if self._handle.value:
                _call(self._overlay, DESTROY, c_int32, c_uint64)(self._handle)
        finally:
            self._handle = c_uint64(0)
            self._library.VR_ShutdownInternal()
            if self._picture is not None:
                self._picture.close()
                self._picture = None


COLOURS = {"live": "#A9B8CC", "second": "#8FC2FF", "second live": "#6F93BF", "sound": "#FFD479", "trouble": "#FFB454",
           "called": "#FFDA60", "called live": "#E2BB51", "called second": "#FFE8A1"}


class Painter:
    """Text to pixels, with Qt."""

    def __init__(self) -> None:
        from PySide6.QtGui import QGuiApplication
        self._app = QGuiApplication.instance() or QGuiApplication(["VR"])

    def answer(self) -> None:
        """Qt has a hidden window. Windows and other programs wait when nobody answers for it."""
        self._app.processEvents()

    def paint(self, lines: list) -> bytes:
        """lines: [text, kind], the newest one last. The oldest ones go when it is full."""
        from PySide6.QtCore import QRectF, Qt
        from PySide6.QtGui import QColor, QFont, QImage, QPainter
        width, height = PIXELS
        image = QImage(width, height, QImage.Format.Format_RGBA8888_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(8, 11, 18, 225))
        painter.drawRoundedRect(QRectF(2, 2, width - 4, height - 4), 28, 28)
        painter.setClipRect(QRectF(20, 14, width - 40, height - 28))
        wrap, bottom = Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft, height - 20.0
        for text, kind in reversed(lines):
            font = QFont("Segoe UI")
            font.setPixelSize(42 if kind in ("second", "second live", "called second", "sound") else 54)
            font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            # The pen first: without one, Qt says that the text has no height.
            painter.setPen(QColor(COLOURS.get(kind, "#FFFFFF")))
            need = painter.boundingRect(QRectF(36, 0, width - 72, 4000), int(wrap), text).height()
            if bottom - need < 14 and bottom < height - 20:
                break                                   # no half lines. The newest text always shows its end
            # On very long lines the first words and their star may be above the visible part.
            if kind.startswith("called"):
                painter.fillRect(QRectF(21, bottom - need, 7, need), QColor("#FFDA60"))
            painter.drawText(QRectF(36, bottom - need, width - 72, need + 2), int(wrap), text)
            bottom -= need + 8
            if bottom < 30:
                break
        painter.end()
        return bytes(image.constBits())


def _between(value, low: float, high: float) -> float:
    return min(max(float(value), low), high)


class Server:
    """Does what the other side wants, until that is gone (None) or SteamVR closes."""

    def __init__(self, orders: "queue.Queue[dict | None]", tell: Callable[[dict], None],
                 make_panel: Callable[[], Panel], make_painter=Painter, *, retry: float = RETRY) -> None:
        self._orders, self._tell, self._make_panel, self._make_painter = orders, tell, make_panel, make_painter
        self._retry = retry
        self._panel: Panel | None = None
        self._painter = None                            # Qt is only loaded when SteamVR is there
        self._wanted: dict = {"lines": [], "look": "", "place": "face", "width": 0.9, "distance": 1.2, "drop": 0.35, "alpha": 1.0,
                              "matrix": None}
        self._moved = self._changed = True
        self._pin_for: float | None = None              # seconds. They begin when the panel is there
        self._pin_at: float | None = None
        self._counted = 0
        self._last: tuple[str, str] | None = None

    def run(self) -> None:
        try:
            self._run()
        except Closed:
            self._say("closed", "")
        finally:
            self._drop()

    def _say(self, state: str, text: str = "") -> None:
        if (state, text) != self._last:
            self._last = (state, text)
            self._tell({"state": state, "text": text})

    def _drop(self) -> None:
        panel, self._panel = self._panel, None
        if panel is not None:
            panel.close()

    def _run(self) -> None:
        drawn = looked = again = 0.0
        while True:
            try:
                order = self._orders.get(timeout=0.03)
                while order is not None:                # all that wait: only the newest words count
                    self._take(order)
                    order = self._orders.get_nowait()
                return
            except queue.Empty:
                pass
            now = time.monotonic()
            try:
                if self._panel is None:
                    if now < again:
                        continue
                    self._panel = self._make_panel()
                    self._moved = self._changed = True
                panel = self._panel
                panel.look()
                if self._painter is not None:
                    self._painter.answer()
                if self._pin_for is not None:
                    if self._pin_at is None:
                        self._pin_at, self._counted = now + self._pin_for, 0
                    self._count(now)
                if now - looked >= LOOK_FOR_HANDS:
                    looked = now
                    self._moved |= panel.hand_changed(self._where())
                if self._moved:
                    self._moved = False
                    w = self._wanted
                    panel.place(self._where(), _between(w["width"], 0.2, 4), self._distance(), self._drop_by(),
                                _between(w["alpha"], 0.1, 1), w["matrix"])
                if self._changed and now - drawn >= PICTURE_EVERY:
                    self._changed, drawn = False, now
                    if lines := self._lines():
                        if self._painter is None:
                            self._painter = self._make_painter()
                        panel.show(self._painter.paint(lines))
                    else:
                        panel.hide()
                self._say("ok")
            except (VrError, OSError) as error:
                self._say("waiting", str(error) if isinstance(error, VrError)
                          else "The graphics card had a problem. Trying again.")
                self._drop()
                self._pin_at = None                     # count again from the beginning
                again = now + self._retry

    def _take(self, order: dict) -> None:
        if "pin" in order:
            self._pin_for, self._pin_at = float(order.pop("pin")), None
            self._moved = True
        self._changed |= "lines" in order
        self._moved |= bool(order.keys() - {"lines"})
        self._wanted |= order
        if self._wanted["place"] != "room":
            self._changed |= self._pin_for is not None
            self._pin_for = self._pin_at = None

    def _count(self, now: float) -> None:
        """The seconds until the panel stays where the face looks."""
        left = math.ceil(self._pin_at - now)
        if left > 0:
            self._changed |= left != self._counted
            self._counted = left
            return
        self._pin_for = self._pin_at = None
        self._moved = self._changed = True
        try:
            self._wanted["matrix"] = self._panel.pin(self._distance(), self._drop_by())
        except VrError as error:
            self._tell({"state": "notice", "text": str(error)})
            return
        self._tell({"state": "pinned", "matrix": self._wanted["matrix"]})

    def _where(self) -> str:
        return "face" if self._pin_for is not None else self._wanted["place"]

    def _distance(self) -> float:
        return _between(self._wanted["distance"], 0.4, 5)

    def _drop_by(self) -> float:
        return _between(self._wanted["drop"], -2, 2)

    def _lines(self) -> list:
        if self._pin_for is not None:
            return [[self._wanted["look"], "done"], [str(self._counted), "second"]]
        return self._wanted["lines"]


def main(file: str) -> None:
    ctypes.windll.kernel32.SetErrorMode(3)
    orders: queue.Queue = queue.Queue()

    def read() -> None:
        try:
            for line in sys.stdin.buffer:
                orders.put(json.loads(line))
        finally:
            orders.put(None)

    def tell(news: dict) -> None:
        try:
            sys.stdout.buffer.write(json.dumps(news).encode() + b"\n")
            sys.stdout.buffer.flush()
        except OSError:
            pass

    threading.Thread(target=read, daemon=True).start()
    try:
        library = ctypes.CDLL(file)
    except OSError:
        tell({"state": "error", "text": "The file openvr_api.dll is missing or damaged. Unzip VoiceCaptions.zip again."})
        os._exit(1)
    try:
        Server(orders, tell, lambda: Panel(library, "dannydisc.voicecaptions.panel", "Voice Captions")).run()
    finally:
        os._exit(0)     # a thread still waits for orders, so a normal end would crash
