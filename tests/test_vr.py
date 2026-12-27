"""The caption panel in SteamVR. SteamVR itself is never touched: these tests have a pretend one."""

import ctypes
import json
import math
import queue
import sys
import tempfile
import threading
import time
import unittest
from ctypes import (POINTER, WINFUNCTYPE, addressof, c_bool, c_char_p, c_float, c_int32, c_uint32, c_uint64, c_void_p,
                    cast)
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "libs"), str(ROOT), str(ROOT / "tests")]

import test_ui  # noqa: E402  the application, without a window on the screen
from voicecaptions import app, vr, vr_process  # noqa: E402
from voicecaptions.events import Caption, SoundEvent  # noqa: E402
from voicecaptions.settings import Settings  # noqa: E402

ctypes.windll.kernel32.SetErrorMode(3)


def wait_for(ready, seconds=5.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if ready():
            return True
        time.sleep(0.01)
    return bool(ready())


def spoken(number, text, final=True, second=""):
    return Caption(number, text, "German", final, 0.0, 1.0, 0.1, second)


class FakeSteamVR:
    """The functions of openvr_api.dll that the panel uses."""

    def __init__(self) -> None:
        self.calls, self.keep, self.tables = [], [], {}
        self.error = self.refuse = 0
        self.quit = self.old = False
        self.sees_headset = True
        self.asleep = set()
        self.hands = {1: vr_process.NOBODY, 2: 5}
        self.VR_InitInternal2 = mock.Mock(side_effect=self.start)
        self.VR_GetGenericInterface = mock.Mock(side_effect=self.table)
        self.VR_ShutdownInternal = mock.Mock(side_effect=lambda: self.calls.append(("shutdown",)))

    def start(self, error, kind, _info) -> int:
        self.kind = kind
        error._obj.value = self.error
        return 1

    def table(self, name, error):
        if self.old:
            error._obj.value = 105
            return None
        if name not in self.tables:
            self.tables[name] = (c_void_p * 90)()
            self.system() if name == vr_process.SYSTEM else self.overlay()
        return addressof(self.tables[name])

    def put(self, table, number, result, kinds, work) -> None:
        call = WINFUNCTYPE(result, *kinds)(work)
        self.keep.append(call)
        self.tables[table][number] = cast(call, c_void_p).value

    def system(self) -> None:
        def poses(_origin, _seconds, target, _count):
            pose = cast(target, POINTER(vr_process.Pose))[0]
            pose.valid = self.sees_headset
            for row, values in enumerate(((0, 0, -1, 1), (0, 1, 0, 1.6), (1, 0, 0, 2))):    # the face looks to +x
                for column, value in enumerate(values):
                    pose.matrix.m[row][column] = value

        def poll(target, size):
            if not self.quit or size != 64:
                return False
            self.quit = False
            cast(target, POINTER(vr_process.Event))[0].kind = 700
            return True

        name = vr_process.SYSTEM
        self.put(name, vr_process.GET_ADAPTER, None, [POINTER(c_int32)], lambda number: number.__setitem__(0, 0))
        self.put(name, vr_process.GET_POSES, None, [c_int32, c_float, c_void_p, c_uint32], poses)
        self.put(name, vr_process.GET_HAND, c_uint32, [c_int32], lambda hand: self.hands[hand])
        self.put(name, vr_process.IS_ON, c_bool, [c_uint32], lambda number: number not in self.asleep)
        self.put(name, vr_process.POLL_EVENT, c_bool, [c_void_p, c_uint32], poll)
        self.put(name, vr_process.ACKNOWLEDGE_QUIT, None, [], lambda: self.calls.append(("quit seen",)))

    def overlay(self) -> None:
        def note(what, *kinds, read=lambda *values: values):
            number = getattr(vr_process, what)

            def work(_handle, *values):
                self.calls.append((what, *read(*values)))
                return self.refuse
            self.put(vr_process.OVERLAY, number, c_int32, [c_uint64, *kinds], work)

        def create(_key, _name, handle):
            handle[0] = 77
            return 0

        def matrix(where, target):
            return where, [[round(value, 2) for value in row] for row in cast(target, POINTER(vr_process.Matrix))[0].m]

        self.put(vr_process.OVERLAY, vr_process.CREATE, c_int32, [c_char_p, c_char_p, POINTER(c_uint64)], create)
        self.put(vr_process.OVERLAY, vr_process.ERROR_NAME, c_char_p, [c_int32], lambda _error: None)
        note("SET_FLAG", c_int32, c_bool)
        note("SET_ORDER", c_uint32)
        note("SET_WIDTH", c_float)
        note("SET_ALPHA", c_float)
        for what in ("SHOW", "HIDE", "DESTROY"):
            note(what)
        note("PLACE_IN_ROOM", c_int32, c_void_p, read=matrix)
        note("PLACE_ON_DEVICE", c_uint32, c_void_p, read=matrix)
        note("SET_TEXTURE", POINTER(vr_process.Texture), read=lambda t: (bool(t[0].handle), t[0].kind, t[0].colours))

    def all(self, what) -> list:
        return [call[1:] for call in self.calls if call[0] == what]


class PaperPainter:
    def __init__(self) -> None:
        self.seen = []

    def answer(self) -> None:
        self.answered = True

    def paint(self, lines):
        self.seen.append([list(line) for line in lines])
        return bytes(vr_process.PIXELS[0] * vr_process.PIXELS[1] * 4)


class ServerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.steam, self.orders, self.news, self.painter = FakeSteamVR(), queue.Queue(), [], PaperPainter()
        self.server = vr_process.Server(self.orders, self.news.append, self.panel, lambda: self.painter, retry=0.1)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def panel(self):
        return vr_process.Panel(self.steam, "key", "name", lambda w, h, _card: vr_process.Picture(w, h, None))

    def begin(self, **order) -> None:
        self.orders.put({"lines": [["Hello", "done"]], **order})
        self.thread.start()
        self.addCleanup(self.end)
        self.assertTrue(wait_for(lambda: self.news), "no answer")

    def end(self) -> None:
        self.orders.put(None)
        self.thread.join(3)
        self.assertFalse(self.thread.is_alive())

    def test_shows_words_and_hides(self) -> None:
        self.begin()
        self.assertEqual(self.steam.kind, 3)                      # never starts SteamVR
        self.assertEqual(self.steam.all("SET_FLAG"), [(flag, True) for flag in vr_process.FLAGS])
        self.assertTrue(wait_for(lambda: self.steam.all("SHOW")))
        self.assertEqual(self.steam.all("SET_TEXTURE")[0], (True, 0, 1))
        self.orders.put({"lines": []})
        self.assertTrue(wait_for(lambda: self.steam.all("HIDE")))
        self.orders.put({"lines": [["Again", "live"]]})
        self.assertTrue(wait_for(lambda: len(self.steam.all("SHOW")) == 2))
        self.end()
        self.assertEqual([call[0] for call in self.steam.calls[-2:]], ["DESTROY", "shutdown"])
        self.assertEqual(self.news, [{"state": "ok", "text": ""}])

    def test_the_hands(self) -> None:
        self.begin(place="right", width=1.0)
        self.assertTrue(wait_for(lambda: self.steam.all("PLACE_ON_DEVICE")))
        device, place = self.steam.all("PLACE_ON_DEVICE")[-1]
        self.assertEqual(device, 5)
        self.assertGreater(place[1][3], 0.05)                     # above the controller
        self.assertGreater(min(place[1][2], place[2][2]), 0.5)    # and it looks up and back, to the face
        self.assertAlmostEqual(self.steam.all("SET_WIDTH")[-1][0], vr_process.ON_HAND, 3)
        self.orders.put({"place": "left"})                        # this controller is off
        self.assertTrue(wait_for(lambda: self.steam.all("PLACE_ON_DEVICE")[-1][0] == 0))
        self.assertEqual(self.steam.all("SET_WIDTH")[-1], (1.0,))
        self.steam.hands[1] = 7                                   # and now it is on
        self.assertTrue(wait_for(lambda: self.steam.all("PLACE_ON_DEVICE")[-1][0] == 7))
        self.steam.asleep.add(7)                                  # it keeps its number, but nobody sees it
        self.assertTrue(wait_for(lambda: self.steam.all("PLACE_ON_DEVICE")[-1][0] == 0))
        self.assertTrue(self.painter.answered)

    def test_a_pin_waits_for_steamvr(self) -> None:
        self.steam.error = 121
        self.begin(place="room", pin=0.5)
        time.sleep(0.8)
        begin, self.steam.error = time.monotonic(), 0
        self.assertTrue(wait_for(lambda: self.steam.all("PLACE_IN_ROOM")))
        self.assertGreater(time.monotonic() - begin, 0.45)
        self.assertIn([["Look at the place where you want the captions.", "done"], ["1", "second"]], self.painter.seen)

    def test_pin(self) -> None:
        self.begin(place="room")
        self.assertEqual(self.steam.all("PLACE_IN_ROOM"), [])     # in front of the face until it is pinned
        self.orders.put({"pin": 0.3})
        self.assertTrue(wait_for(lambda: self.steam.all("PLACE_IN_ROOM")))
        # The face is at 1, 1.6, 2 and looks to +x: 1.2 m that way, 0.35 m lower, straight, and it looks back.
        self.assertEqual(self.steam.all("PLACE_IN_ROOM")[0], (1, [[0, 0, -1, 2.2], [0, 1, 0, 1.25], [1, 0, 0, 2]]))
        self.assertIn([["Look at the place where you want the captions.", "done"], ["1", "second"]], self.painter.seen)
        self.assertTrue(wait_for(lambda: self.painter.seen[-1] == [["Hello", "done"]]))
        pinned = [news for news in self.news if news["state"] == "pinned"]
        self.assertEqual(len(pinned[0]["matrix"]), 12)
        self.orders.put({"width": 1.5, "distance": 3.0})          # bigger, but it must not move
        self.assertTrue(wait_for(lambda: (1.5,) in self.steam.all("SET_WIDTH")))
        self.assertEqual(len({str(place) for place in self.steam.all("PLACE_IN_ROOM")}), 1)

    def test_pin_without_a_headset(self) -> None:
        self.steam.sees_headset = False
        self.begin(place="room")
        self.orders.put({"pin": 0.1})
        self.assertTrue(wait_for(lambda: any(news["state"] == "notice" for news in self.news)))
        self.assertEqual(self.steam.all("PLACE_IN_ROOM"), [])

    def test_a_known_place_in_the_room(self) -> None:
        self.begin(place="room", matrix=[0, 0, -1, 2.2, 0, 1, 0, 1.25, 1, 0, 0, 2])
        self.assertTrue(wait_for(lambda: self.steam.all("PLACE_IN_ROOM")))
        self.assertEqual(self.steam.all("PLACE_IN_ROOM")[0][1][0], [0, 0, -1, 2.2])

    def test_steamvr_closes(self) -> None:
        self.begin()
        self.steam.quit = True
        self.thread.join(3)
        self.assertEqual(self.news[-1]["state"], "closed")
        self.assertEqual([call[0] for call in self.steam.calls[-3:]], ["quit seen", "DESTROY", "shutdown"])

    def test_waits_for_steamvr(self) -> None:
        self.steam.error = 121
        self.begin()
        self.assertEqual(self.news[0]["state"], "waiting")
        self.steam.error = 0
        self.assertTrue(wait_for(lambda: self.news[-1]["state"] == "ok"))

    def test_too_old(self) -> None:
        self.steam.old = True
        self.begin()
        self.assertIn("update SteamVR", self.news[0]["text"])
        self.assertIn(("shutdown",), self.steam.calls)

    def test_an_error_and_then_again(self) -> None:
        self.begin()
        self.steam.refuse = 23
        self.orders.put({"lines": [["More", "done"]]})
        self.assertTrue(wait_for(lambda: self.news[-1]["state"] == "waiting"))
        self.steam.refuse = 0
        self.assertTrue(wait_for(lambda: self.news[-1]["state"] == "ok"))
        self.assertTrue(wait_for(lambda: self.painter.seen[-1] == [["More", "done"]]))

    def test_not_too_many_pictures(self) -> None:
        self.begin()
        for number in range(100):
            self.orders.put({"lines": [[f"word {number}", "live"]]})
            time.sleep(0.01)
        self.assertTrue(wait_for(lambda: self.painter.seen[-1] == [["word 99", "live"]]))
        self.assertLess(len(self.painter.seen), 25)

    def test_places_face_the_person(self) -> None:
        for hand in vr_process.HANDS:
            m = vr_process.on_hand(hand).m
            for column in range(3):
                self.assertAlmostEqual(math.hypot(*(m[row][column] for row in range(3))), 1.0, 5)
        down = vr_process.Matrix()
        for row, values in enumerate(((1, 0, 0, 0), (0, 0, 1, 1.6), (0, -1, 0, 0))):
            for column, value in enumerate(values):
                down.m[row][column] = value
        self.assertAlmostEqual(vr_process.pinned(down, 1.0, 0.3).m[2][3], -1.0, 5)


class PainterTest(unittest.TestCase):
    def colours(self, lines) -> set:
        from PySide6.QtGui import QImage
        width, height = vr_process.PIXELS
        image = QImage(vr_process.Painter().paint(lines), width, height, QImage.Format.Format_RGBA8888_Premultiplied).copy()
        return {image.pixelColor(x, y).name() for y in range(0, height, 2) for x in range(36, 800, 2)}

    def test_every_kind_is_drawn(self) -> None:
        for kind, colour in {"done": "#FFFFFF", **vr_process.COLOURS}.items():
            self.assertIn(colour.lower(), self.colours([["Hello there", kind]]), kind)

    def test_the_newest_words_are_always_there(self) -> None:
        self.assertIn("#a9b8cc", self.colours([["old " * 100, "done"], ["new " * 100, "live"]]))
        self.assertNotIn("#8fc2ff", self.colours([["gone", "second"], ["new " * 100, "live"]]))

    def test_the_texture_is_the_picture(self) -> None:
        picture = vr_process.Picture(40, 30, None)
        self.addCleanup(picture.close)
        pixels = bytes(range(256)) * 18 + bytes(192)
        picture.draw(pixels)
        copy = picture.make(3, 0, 0x20000)
        vr_process._method(picture._context, 47, c_void_p, c_void_p, result=None)(copy, picture.texture)

        class Mapped(ctypes.Structure):
            _fields_ = [("data", c_void_p), ("row", c_uint32), ("depth", c_uint32)]
        mapped = Mapped()
        vr_process._method(picture._context, 14, c_void_p, c_uint32, c_uint32, c_uint32, c_void_p)(
            copy, 0, 1, 0, ctypes.byref(mapped))
        rows = [ctypes.string_at(mapped.data + y * mapped.row, 160) for y in range(30)]
        vr_process._release(copy)
        self.assertEqual(b"".join(rows), pixels)
        self.assertFalse(picture.lost)


class LinkTest(unittest.TestCase):
    """The side of the captions, with a small process in place of the panel."""

    CODE = ("import sys\nf = open(sys.argv[3], 'ab')\n"
            "sys.stdout.write('{\"state\": \"ok\"}\\n'); sys.stdout.flush()\n"
            "for line in sys.stdin.buffer:\n f.write(line); f.flush()\n"
            " if b'bye' in line: sys.stdout.write('{\"state\": \"closed\"}\\n'); sys.exit()\n"
            " if b'\"pin\"' in line: sys.stdout.write('{\"state\": \"pinned\", \"matrix\": [1, 2]}\\n'); sys.stdout.flush()\n")

    def make(self, **settings):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "libs" / "openvr_api.dll"
        self.file.parent.mkdir()
        self.status = []
        with mock.patch.object(vr.VrPanel, "_CODE", self.CODE):
            panel = vr.VrPanel(Path(folder.name), Settings(vr_panel=True, **settings), lambda *news: self.status.append(news))
        self.addCleanup(panel.stop)
        return panel

    def got(self) -> dict:
        """Everything that the process knows now."""
        known = {}
        if self.file.is_file():
            for line in self.file.read_bytes().split(b"\n")[:-1]:
                known |= json.loads(line)
        return known

    def lines(self):
        return self.got().get("lines")

    def test_captions(self) -> None:
        panel = self.make(vr_place="left", vr_size=50, vr_height=10)
        self.assertTrue(wait_for(lambda: panel.showing))
        self.assertTrue(wait_for(lambda: self.got().get("place") == "left"))
        self.assertAlmostEqual(self.got()["drop"], 0.25)
        panel.caption(spoken(1, "Hello ev", final=False))
        self.assertTrue(wait_for(lambda: self.lines() == [["Hello ev", "live"]]))
        panel.caption(spoken(1, "Hello everyone", second="Hej alla"))
        panel.sound(SoundEvent("laugh", "Laugh", "😂", 0.9, 1.0))
        self.assertTrue(wait_for(lambda: self.lines() == [["Hello everyone", "done"], ["Hej alla", "second"], ["😂 Laugh", "sound"]]))
        panel.caption(spoken(1, ""))                              # it was no speech
        self.assertTrue(wait_for(lambda: self.lines() == [["😂 Laugh", "sound"]]))

    def test_old_lines_do_not_come_back(self) -> None:
        panel = self.make()
        for number in range(1, 8):
            panel.caption(spoken(number, f"line {number}"))
        panel.caption(spoken(1, "line 1", second="late"))
        self.assertTrue(wait_for(lambda: self.lines() == [[f"line {number}", "done"] for number in range(4, 8)]))

    def test_hides_when_it_is_quiet_but_not_in_trouble(self) -> None:
        with mock.patch.object(vr, "QUIET", 0.3):
            panel = self.make()
            panel.caption(spoken(1, "Hello"))
            self.assertTrue(wait_for(lambda: self.lines()))
            self.assertTrue(wait_for(lambda: self.lines() == []))
            panel.trouble(True)
            time.sleep(0.8)
            self.assertEqual(self.lines(), [["Captions stopped. Trying again.", "trouble"]])
            panel.trouble(False)
            self.assertTrue(wait_for(lambda: self.lines() == [["Captions work again.", "done"]]))

    def test_steamvr_closes_and_comes_again(self) -> None:
        with mock.patch.object(vr, "AGAIN", 0.2):
            panel = self.make(vr_place="room")
            self.assertTrue(wait_for(lambda: panel.showing))
            panel.pin()
            self.assertTrue(wait_for(lambda: panel._matrix == [1, 2]))
            first = panel._process
            panel.caption(spoken(1, "bye"))
            self.assertTrue(wait_for(lambda: ("waiting", "") in self.status))
            self.file.write_bytes(b"") if first.wait(3) is not None else None
            panel.caption(spoken(2, "Hello again"))
            self.assertTrue(wait_for(lambda: panel._process not in (None, first) and self.lines()))
            self.assertEqual(self.got()["matrix"], [1, 2])        # it is still at its place in the room

    def test_many_laughs_leave_the_words(self) -> None:
        panel = self.make()
        panel.caption(spoken(1, "That was good"))
        for number in range(9):
            panel.sound(SoundEvent("laugh", "Laugh", "😂", 0.9, float(number)))
        self.assertTrue(wait_for(lambda: self.lines() == [["That was good", "done"], ["😂 Laugh", "sound"]]))
        panel.trouble(True)
        self.assertTrue(wait_for(lambda: len(self.lines()) == 3))
        panel.no_trouble()
        self.assertTrue(wait_for(lambda: len(self.lines()) == 2))

    def test_no_pin_without_steamvr(self) -> None:
        with mock.patch.object(vr.VrPanel, "_run", lambda _self: None):
            panel = self.make(vr_place="room")
        panel.pin()
        self.assertFalse(panel._pin)
        self.assertEqual(self.status[0][0], "notice")

    def test_stop_is_quick_and_leaves_nothing(self) -> None:
        panel = self.make()
        self.assertTrue(wait_for(lambda: panel.showing))
        process, begin = panel._process, time.monotonic()
        panel.stop()
        self.assertLess(time.monotonic() - begin, 2.5)
        self.assertIsNotNone(process.poll())
        self.assertFalse(panel.showing)


class ControllerTest(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.object(app, "VrPanel")
        self.panel = patcher.start().return_value
        self.addCleanup(patcher.stop)
        self.controller = app.Controller(ROOT, Settings(vr_panel=True, xs_sounds=True), mock.Mock())
        self.controller._start_vr()
        self.controller._xsoverlay = self.overlay = mock.Mock()

    def test_nothing_comes_twice(self) -> None:
        event = SoundEvent("laugh", "Laugh", "😂", 0.9, 1.0)
        for showing, times in ((True, 0), (False, 1)):
            self.panel.showing = showing
            self.controller._on_sound(event)
            self.assertEqual(self.overlay.notify.call_count, times)
        self.assertEqual(self.panel.sound.call_count, 2)
        self.panel.showing = True
        self.controller._tell_trouble(True)
        self.panel.trouble.assert_called_once_with(True)
        self.assertEqual(self.overlay.notify.call_count, 1)

    def test_trouble_ends_when_captions_are_off(self) -> None:
        self.controller._trouble._told = True
        self.controller.settings = Settings(vr_panel=True, captions=False)
        self.controller._start_audio()
        self.panel.no_trouble.assert_called_once_with()
        self.assertFalse(self.controller._trouble._told)

    def test_captions_and_settings(self) -> None:
        caption = spoken(1, "Hello")
        self.controller._caption(caption)
        self.panel.caption.assert_called_once_with(caption)
        self.controller.paused = True                             # the last sentence still gets its end
        self.controller._caption(spoken(2, "The end"))
        self.assertEqual(self.panel.caption.call_count, 2)
        self.controller.paused = False
        self.controller.pin_vr()
        self.panel.pin.assert_called_once_with()
        self.controller.apply(Settings(vr_panel=True, vr_size=150))
        self.assertEqual(self.panel.set.call_args.args[0].vr_size, 150)
        self.controller.apply(Settings(vr_panel=False))
        self.controller._jobs.submit(lambda: None).result(5)
        self.panel.stop.assert_called_once_with()
        self.controller.pin_vr()                                  # nothing there: no error


class SettingsPageTest(test_ui.WindowCase):
    def test_places_and_sizes(self) -> None:
        window = self.make()
        page, pins = window.settings_page, []
        window.vr_pin.connect(lambda: pins.append(1))
        window.resize(740, 900)
        window.open_settings()
        self.assertFalse(page.vr_places["left"].isEnabled())
        self.assertTrue(page.vr_steps["vr_size"].isHidden())
        page.switches["vr_panel"].click()
        self.assertTrue(window.settings.vr_panel)
        self.assertIn("Start SteamVR", page.vr_state.text())
        window.set_status("vr", "ok", "")
        self.assertEqual(page.vr_state.text(), "The panel is on.")
        page.vr_steps["vr_size"].plus.click()
        self.assertEqual(window.settings.vr_size, 110)
        page.vr_places["left"].click()
        self.assertEqual(window.settings.vr_place, "left")
        self.assertFalse(page.vr_places["face"].isChecked())
        self.assertTrue(page.vr_steps["vr_distance"].isHidden())  # it has no meaning on a hand
        self.assertEqual(pins, [])
        page.vr_places["room"].click()
        self.assertEqual((window.settings.vr_place, len(pins)), ("room", 1))
        page.vr_pin_button.click()
        self.assertEqual(len(pins), 2)
        page.vr_places["face"].click()
        page.vr_pin_button.click()                                # from another place: it changes the place too
        self.assertEqual((window.settings.vr_place, len(pins)), ("room", 3))
        window.set_status("vr", "error", "The file is missing.")
        self.assertEqual(page.vr_state.text(), "The file is missing.")

    def test_everything_fits_into_a_small_window(self) -> None:
        for place in ("face", "left"):
            window = self.make(400, 560, vr_panel=True, vr_place=place)
            window.open_settings()
            test_ui.pump()
            page = window.settings_page
            width = page.area.viewport().width()
            for widget in (*(step.plus for step in page.vr_steps.values()), page.vr_test_button, *page.vr_places.values()):
                if widget.isVisible():
                    self.assertLessEqual(widget.mapTo(page.area.viewport(), widget.rect().topRight()).x(), width)

    def test_wrong_settings_are_repaired(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "settings.json"
            file.write_text(json.dumps({"vr_place": "nose", "vr_size": 9999, "vr_height": -500, "vr_opacity": 0}), "utf-8")
            s = Settings.load(file)
        self.assertEqual((s.vr_place, s.vr_size, s.vr_height, s.vr_opacity), ("face", 250, -100, 30))


if __name__ == "__main__":
    unittest.main()
