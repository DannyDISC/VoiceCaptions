"""How the parts work together, with stand-ins for the sound, the AI and the network."""

from __future__ import annotations

import hashlib
import socket
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "libs"), str(ROOT)]

import numpy as np  # noqa: E402

from voicecaptions import app, vrchat  # noqa: E402
from voicecaptions.events import BLOCK, Caption, SoundEvent  # noqa: E402
from voicecaptions.settings import Settings  # noqa: E402


class Recorder:
    """Stands in for one part and writes down what happens to it."""

    def __init__(self, name: str, journal: list, fail: bool = False) -> None:
        self.name, self.journal, self.fail, self.made = name, journal, fail, []

    def __call__(self, *arguments):
        if self.fail:
            raise OSError("broken file")
        self.journal.append((self.name, "new"))
        part = mock.Mock()
        part.arguments = arguments
        part.stop.side_effect = lambda: self.journal.append((self.name, "stop"))
        self.made.append(part)
        return part


class ControllerTest(unittest.TestCase):
    PARTS = {"AudioCapture": "audio", "SpeechEngine": "engine", "SpeechPipeline": "pipeline",
             "SoundDetector": "sounds", "VRChatChatbox": "chatbox", "XSOverlayNotifier": "xsoverlay"}

    def setUp(self) -> None:
        self.journal: list = []
        self.parts = {}
        for class_name, name in self.PARTS.items():
            self.parts[name] = Recorder(name, self.journal)
            patch = mock.patch.object(app, class_name, self.parts[name])
            patch.start()
            self.addCleanup(patch.stop)
        self.settings = Settings()
        self.bridge = mock.Mock()
        self.controller = app.Controller(ROOT, self.settings, self.bridge)
        self.addCleanup(lambda: self.controller._closing or self.controller.stop())

    def settle(self) -> None:
        self.controller._jobs.submit(lambda: None).result(5)

    def change(self, **values) -> list:
        self.settle()
        self.journal.clear()
        for name, value in values.items():
            setattr(self.settings, name, value)
        self.controller.apply(self.settings)
        self.settle()
        return list(self.journal)

    def test_starts_everything_and_stops_sound_first(self) -> None:
        self.controller.start()
        self.settle()
        self.assertEqual({name for name, _ in self.journal}, set(self.PARTS.values()))
        self.journal.clear()
        self.controller.stop()
        self.assertEqual([name for name, what in self.journal if what == "stop"],
                         ["audio", "pipeline", "engine", "sounds", "chatbox", "xsoverlay"])

    def test_a_change_restarts_only_its_own_part(self) -> None:
        self.controller.start()
        self.assertEqual(self.change(xs_sounds=False), [("xsoverlay", "stop")])
        self.assertEqual(self.change(xs_captions=True), [("xsoverlay", "new")])
        self.assertEqual(self.change(source="app:VRChat.exe"), [("audio", "stop"), ("audio", "new")])
        self.assertEqual(self.change(font_size=40, on_top=False), [])
        self.assertEqual(self.change(vrchat_captions=True), [])
        self.assertEqual(self.change(model="fast"),
                         [("pipeline", "stop"), ("engine", "stop"), ("engine", "new"), ("pipeline", "new")])
        self.assertEqual(self.change(language="de", live=False), [])
        self.assertEqual(self.parts["pipeline"].made[-1].language, "de")
        self.assertIs(self.parts["pipeline"].made[-1].live, False)
        self.assertEqual(self.change(sounds_off=["burp"]), [])
        self.assertEqual(self.parts["sounds"].made[-1].disabled, {"burp"})
        self.assertEqual(self.change(vrchat=False), [("chatbox", "stop")])

    def test_a_part_that_cannot_start_is_shown_and_the_rest_works(self) -> None:
        self.parts["sounds"].fail = True
        with self.assertLogs("voicecaptions", "ERROR"):
            self.controller.start()
            self.settle()
        part, state, message = self.bridge.status.emit.call_args.args
        self.assertEqual((part, state), ("sounds", "error"))
        self.assertIn("Sound labels", message)
        self.assertEqual(len(self.parts["audio"].made), 1)

    def caption(self, text: str, final: bool = True) -> None:
        self.controller._on_caption(Caption(1, text, "German", final, time.time(), 1.0, 0.5))

    def test_other_peoples_words_leave_only_when_allowed(self) -> None:
        self.controller.start()
        self.settle()
        chatbox = self.parts["chatbox"].made[0]
        self.caption("Hello")
        self.controller._on_sound(SoundEvent("burp", "Burp", "🤢", 1.0, time.time()))
        chatbox.caption.assert_not_called()
        self.change(vrchat_captions=True, vrchat_sounds=True)
        self.caption("Hel", final=False)
        self.caption("")
        self.caption(app.UNCLEAR)
        self.caption(app.MISSED)
        chatbox.caption.assert_not_called()
        self.caption("What the fuck is this shit?")
        self.caption(f"Come here {app.MISSED}")
        self.controller._on_sound(SoundEvent("burp", "Burp", "🤢", 1.0, time.time()))
        self.assertEqual([call.args[0] for call in chatbox.caption.call_args_list],
                         ["What the fuck is this shit?", "Come here", "🤢 Burp"])

    def test_switching_off_also_stops_waiting_words(self) -> None:
        self.controller.start()
        self.change(vrchat_captions=True, vrchat_sounds=True)
        chatbox = self.parts["chatbox"].made[0]
        self.assertEqual(self.change(font_size=30), [])
        chatbox.forget_captions.assert_not_called()
        self.assertEqual(self.change(vrchat_captions=False), [])
        chatbox.forget_captions.assert_called_once()

    def test_captions_that_vrchat_does_not_get_are_reported_once(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as game:
            game.bind(("127.0.0.1", 0))
            port = game.getsockname()[1]
        self.controller.start()
        self.change(vrchat_port=port, vrchat_captions=True, vrchat_sounds=True)
        for _ in range(3):
            self.caption("Hello")
            self.controller._on_sound(SoundEvent("burp", "Burp", "🤢", 1.0, time.time()))
        notices = [call.args for call in self.bridge.status.emit.call_args_list if call.args[0] == "notice"]
        self.assertEqual(notices, [("notice", "error", app.WORDS_NOT_SENT)])

    def test_the_ai_never_runs_without_the_part_that_uses_it(self) -> None:
        self.parts["pipeline"].fail = True
        with self.assertLogs("voicecaptions", "ERROR"):
            self.controller.start()
            self.settle()
        self.parts["engine"].made[0].start.assert_not_called()   # its "ok" would hide the error
        self.assertIn(("speech", "error"), [call.args[:2] for call in self.bridge.status.emit.call_args_list])

    def test_pop_ups_for_words(self) -> None:
        self.controller.start()
        self.change(xs_captions=True)
        self.caption("Hello")
        self.parts["xsoverlay"].made[-1].caption.assert_called_once_with("German", "Hello")

    def test_pause_gives_silence_and_an_empty_meter(self) -> None:
        self.controller.start()
        self.settle()
        pipeline, detector = self.parts["pipeline"].made[0], self.parts["sounds"].made[0]
        loud = np.full(BLOCK, 0.5, np.float32)
        self.controller._on_block(loud)
        self.assertGreater(self.bridge.level.emit.call_args.args[0], 0.9)
        self.controller.set_paused(True)
        self.controller._level_time = 0.0
        self.controller._level_peak = 0.0
        self.controller._on_block(loud)
        self.assertEqual(self.bridge.level.emit.call_args.args[0], 0.0)
        for part in (pipeline, detector):
            self.assertEqual(float(part.feed.call_args.args[0].max()), 0.0)

    def test_a_typed_message_that_nobody_gets_is_reported(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as game:
            game.bind(("127.0.0.1", 0))
            port = game.getsockname()[1]
            self.settings.vrchat_port = port
            self.controller.apply(self.settings)
            self.settle()
            self.controller.say("hi")
            self.assertEqual(self.bridge.status.emit.call_args.args, ("notice", "ok", ""))
        self.controller.say("hi")
        self.assertEqual(self.bridge.status.emit.call_args.args, ("notice", "error", app.NOT_SENT))
        self.assertEqual(self.parts["chatbox"].made[-1].say.call_count, 2)


class ListeningTest(unittest.TestCase):
    def test_sees_open_and_closed_ports(self) -> None:
        for address in ("127.0.0.1", "0.0.0.0"):
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as game:
                game.bind((address, 0))
                port = game.getsockname()[1]
                self.assertTrue(vrchat.is_listening("127.0.0.1", port))
            self.assertFalse(vrchat.is_listening("127.0.0.1", port))

    def test_another_pc_is_never_called_closed(self) -> None:
        self.assertTrue(vrchat.is_listening("192.168.1.20", 9))


class StartTest(unittest.TestCase):
    def test_only_a_second_copy_from_the_same_folder_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
            (Path(one) / "running.lock").write_text("left over", encoding="utf-8")
            self.assertTrue(app.is_only_copy(Path(one)))
            self.assertFalse(app.is_only_copy(Path(one.upper())))
            self.assertTrue(app.is_only_copy(Path(two)))

    def test_a_log_that_cannot_be_written_does_not_stop_the_program(self) -> None:
        logger, hook = app.logging.getLogger("voicecaptions"), threading.excepthook
        before = list(logger.handlers)
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "log.txt").mkdir()   # opening it fails, like a write-protected file
            try:
                app.set_up_log(Path(folder))
            finally:
                logger.handlers[:] = before
                threading.excepthook = hook

    def test_the_log_has_no_name_of_the_person(self) -> None:
        try:
            open(Path.home() / "no such folder" / "a.txt")
        except OSError as error:
            info = (type(error), error, error.__traceback__)
        record = app.logging.LogRecord("x", 40, "", 0, "cannot write %s", (str(Path.home()).upper(),), info)
        text = app._PrivateFormatter("%(message)s").format(record)
        self.assertIn("cannot write %USERPROFILE%\n", text)
        self.assertIn("'%USERPROFILE%\\\\no such folder", text)
        self.assertNotIn(Path.home().name.lower(), text.lower().replace(str(ROOT).lower(), ""))

    def test_missing_and_partly_copied_files_are_named(self) -> None:
        import run
        import setup
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            files = [(root / "models" / path.name, url, size and 10, digest) for path, url, size, digest in setup.FILES]
            digests = {"whisper-server.exe": hashlib.sha256(b"").hexdigest()}
            with (mock.patch.object(run, "ROOT", root), mock.patch.object(setup, "FILES", files),
                  mock.patch.object(setup, "ENGINE", root / "engine"), mock.patch.object(setup, "ENGINE_FILES", digests)):
                self.assertEqual(len(run.bad_files()), 6 + 1 + 4)
                for name in ("libs/installed.txt", "engine/bin/Release/whisper-server.exe",
                             *(f"engine/bin/Release/{name}" for name in setup.RUNTIME_FILES)):
                    (root / name).parent.mkdir(parents=True, exist_ok=True)
                    (root / name).touch()
                (root / "models").mkdir()
                for path, _, size, _ in files:
                    path.write_bytes(bytes(size or 0))
                self.assertEqual(run.bad_files(), [])
                (root / "models" / "ggml-large-v3.bin").write_bytes(bytes(9))
                self.assertEqual(run.bad_files(), ["ggml-large-v3.bin"])
                (root / "engine/bin/Release/whisper-server.exe").write_bytes(b"damaged")
                (root / "engine/bin/Release/vcomp140.dll").unlink()
                self.assertEqual(run.bad_files()[1:], ["whisper-server.exe", "vcomp140.dll"])

    def test_incomplete_python_parts_are_noticed(self) -> None:
        import setup
        self.assertTrue(setup.packages_work())
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(setup, "LIBS", Path(folder)):
            (Path(folder) / "installed.txt").write_text("\n".join(setup.PACKAGES), encoding="utf-8")
            self.assertFalse(setup.packages_work())
            with (mock.patch.object(setup.subprocess, "run", return_value=mock.Mock(returncode=1)) as run,
                  mock.patch.object(setup.importlib.util, "find_spec") as find_pip):
                setup.install_packages()
                self.assertIn("pip", run.call_args.args[0])
                find_pip.return_value = None   # the Python that comes with the exe cannot install anything
                with self.assertRaisesRegex(SystemExit, "Unzip VoiceCaptions.zip again"):
                    setup.install_packages()


    def test_the_engine_is_taken_from_the_zip_only_when_needed(self) -> None:
        import setup
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "PySide6").mkdir()
            for name in setup.RUNTIME_FILES:
                (root / "PySide6" / name).touch()
            digests = {name: hashlib.sha256(name.encode()).hexdigest() for name in ("whisper-server.exe", "ggml.dll")}
            with zipfile.ZipFile(root / "whisper-bin-x64-vulkan.zip", "w") as archive:
                for name in (*digests, "SDL2.dll"):
                    archive.writestr(f"Release/{name}", name)
            with (mock.patch.object(setup, "ENGINE", root), mock.patch.object(setup, "LIBS", root),
                  mock.patch.object(setup, "ENGINE_FILES", digests)):
                self.assertEqual(len(setup.bad_engine_files()), 6)
                setup.prepare_engine()
                self.assertEqual(setup.bad_engine_files(), [])
                self.assertFalse((root / "bin/Release/SDL2.dll").exists())
                (root / "whisper-bin-x64-vulkan.zip").unlink()   # as in the release
                setup.prepare_engine()
                (root / "bin/Release/ggml.dll").write_bytes(b"damaged")
                self.assertEqual(setup.bad_engine_files(), ["ggml.dll"])
                with mock.patch.object(setup.zipfile, "ZipFile", side_effect=PermissionError):
                    with self.assertRaisesRegex(SystemExit, "Close Voice Captions first"):
                        setup.prepare_engine()


class SettingsTest(unittest.TestCase):
    def test_saves_loads_and_survives_damage(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            self.assertEqual(Settings.load(path), Settings())
            wanted = Settings(source="app:VRChat.exe", font_size=40, sounds_off=["dog"], geometry=[1, 2, 3, 4])
            wanted.save(path)
            self.assertEqual(Settings.load(path), wanted)
            path.write_text('{"font_size": 9999, "live": "yes", "geometry": [1], "sounds_off": [3],'
                            ' "vrchat_port": 0, "model": "x", "new": 1}', encoding="utf-8")
            self.assertEqual(Settings.load(path), Settings(font_size=72))
            for damaged in ("", "[1]", "{", "null"):
                path.write_text(damaged, encoding="utf-8")
                self.assertEqual(Settings.load(path), Settings())


if __name__ == "__main__":
    unittest.main()
