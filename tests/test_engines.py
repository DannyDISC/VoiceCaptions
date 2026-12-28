"""The choice between Vulkan, ROCm and CUDA, without the big files. No program starts and nothing is downloaded."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "libs"), str(ROOT), str(ROOT / "tests")]
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import test_app  # noqa: E402
import test_translation  # noqa: E402
import test_ui  # noqa: E402
import test_voice  # noqa: E402
from voicecaptions import ai_voice, app, engines, pc, translation  # noqa: E402
from voicecaptions import translation_files as files  # noqa: E402
from voicecaptions.events import AiVoiceState  # noqa: E402
from voicecaptions.languages import GRAPHICS_ENGINES  # noqa: E402
from voicecaptions.settings import Settings  # noqa: E402

ctypes.windll.kernel32.SetErrorMode(3)
AMD, NVIDIA = pc.Card("AMD Radeon RX 7900 XT", "1", 20 * pc.GB), pc.Card("NVIDIA GeForce RTX 4090", "1", 24 * pc.GB)
CHIP = pc.Card("AMD Radeon(TM) 780M Graphics", "1", pc.GB // 2)


class Small:
    """A folder with a tiny Vulkan version, and tiny zips on a pretended GitHub."""

    def __init__(self, test: unittest.TestCase) -> None:
        self.root = Path(test.enterContext(tempfile.TemporaryDirectory()))
        self.web, self.asked, self.news = {}, [], []
        self.stop = threading.Event()
        runtime = files.runtime_dir(self.root)
        runtime.mkdir(parents=True)
        for name in (*files._VC, *files._SERVER):
            (runtime / name).write_bytes(b"same " + name.encode())
        small = {}
        for key, engine in engines.ENGINES.items():
            zips = []
            for number, part in enumerate(engine.zips):
                path = self.root / f"{key}{number}.zip"
                with zipfile.ZipFile(path, "w") as z:
                    for name in part.take:
                        z.writestr(name, b"only " + name.encode())
                    z.writestr("../outside.dll", b"never")
                data = path.read_bytes()
                path.unlink()
                self.web[part.file.url] = data
                zips.append(engines._Zip(files._File(part.file.url, len(data), hashlib.sha256(data).hexdigest(), "x"),
                                         {name: 5 + len(name) for name in part.take}))
            small[key] = replace(engine, zips=tuple(zips))
        test.enterContext(mock.patch.dict(engines.ENGINES, small))
        test.enterContext(mock.patch.multiple(files, get_runtime=lambda *_: None, _download=self.get))

    def get(self, path: Path, item: files._File, status, stop) -> None:
        files._check(stop)
        self.asked.append(path.name)
        path.write_bytes(self.web[item.url])

    def download(self, key: str) -> bool:
        return engines.download(self.root, key, lambda *news: self.news.append(news), self.stop)


class FilesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.small = Small(self)
        self.root = self.small.root

    def test_download_use_and_remove(self) -> None:
        for key in engines.ENGINES:
            self.assertEqual(engines.usable(self.root, key), "vulkan")
            self.assertTrue(self.small.download(key), self.small.news)
            self.assertEqual(engines.usable(self.root, key), key)
            place = engines.folder(self.root, key)
            names = {p.name for p in place.iterdir()}
            self.assertIn("llama-server.exe", names)
            self.assertNotIn("ggml-vulkan.dll", names)
            for part in engines.ENGINES[key].zips:
                for name in part.take:
                    self.assertEqual((place / name).read_bytes(), b"only " + name.encode())
            self.assertEqual([p for p in self.root.rglob("*") if p.suffix in (".zip", ".part") or "outside" in p.name], [])
        engines.remove(self.root, "rocm")
        self.assertFalse(engines.folder(self.root, "rocm").exists())
        self.assertEqual(engines.usable(self.root, "cuda"), "cuda")
        self.assertTrue((files.runtime_dir(self.root) / "llama-server.exe").is_file())
        engines.remove(self.root, "rocm")       # nothing there: no error

    def test_one_missing_or_cut_file_means_vulkan(self) -> None:
        self.small.download("rocm")
        place = engines.folder(self.root, "rocm")
        for name in ("ggml-hip.dll", "ggml-base.dll", "llama-server.exe"):
            data = (place / name).read_bytes()
            (place / name).unlink()
            self.assertEqual(engines.usable(self.root, "rocm"), "vulkan", name)
            (place / name).write_bytes(data)
        (place / "ggml-hip.dll").write_bytes(b"cut")
        self.assertEqual(engines.usable(self.root, "rocm"), "vulkan")
        self.assertTrue(self.small.download("rocm"))    # this repairs it
        self.assertEqual(engines.usable(self.root, "rocm"), "rocm")

    def test_stop_and_wrong_files(self) -> None:
        def stopped(archive, take, place, stop):
            stop.set()
            files._check(stop)
        with mock.patch.object(engines, "_unpack", stopped):
            self.assertFalse(self.small.download("rocm"))
        self.assertFalse(engines.installed(self.root, "rocm"))
        self.small.stop.clear()
        half = engines.folder(self.root, "rocm") / "ggml-hip.dll.part"
        half.write_bytes(b"half")       # the program was closed at this moment
        self.assertTrue(self.small.download("rocm"))
        self.assertEqual(len(self.small.asked), 1)      # the zip was still there
        self.assertFalse(half.exists())
        engine = engines.ENGINES["cuda"]
        with mock.patch.dict(engine.zips[0].take, {"ggml-cuda.dll": 3}):
            self.assertFalse(self.small.download("cuda"))
        self.assertIn("safety check", self.small.news[-1][1])
        self.assertEqual(list(self.root.rglob("*.part")), [])
        self.assertFalse(engines.installed(self.root, "cuda"))

    def test_delete_waits_for_a_program_that_ends(self) -> None:
        self.small.download("rocm")
        busy = (engines.folder(self.root, "rocm") / "llama-server.exe").open("rb")     # Windows locks it now
        threading.Timer(0.5, busy.close).start()
        engines.remove(self.root, "rocm")
        self.assertFalse(engines.folder(self.root, "rocm").exists())

    def test_a_full_disk(self) -> None:
        with mock.patch.object(engines.shutil, "disk_usage", return_value=mock.Mock(free=1000)):
            self.assertFalse(self.small.download("rocm"))
        self.assertIn("free space", self.small.news[-1][1])
        self.assertEqual(self.small.asked, [])

    def test_which_card(self) -> None:
        for cards, answer in (([AMD], (True, False)), ([NVIDIA], (False, True)), ([AMD, NVIDIA], (True, True)), ([NVIDIA, CHIP], (False, True)),
                              ([], (False, False))):
            with mock.patch.object(pc, "cards", return_value=cards):
                self.assertEqual((engines.fits("rocm"), engines.fits("cuda")), answer)
                self.assertTrue(engines.fits("vulkan"))


class RealListTest(unittest.TestCase):
    def test_the_numbers_are_true(self) -> None:
        self.assertEqual(set(engines.ENGINES), set(GRAPHICS_ENGINES))
        for key, engine in engines.ENGINES.items():
            info = GRAPHICS_ENGINES[key]
            size = sum(part.file.size for part in engine.zips)
            self.assertIn(f"{size / 1e6:.0f} MB to download", info.download, key)
            unpacked = sum(sum(part.take.values()) for part in engine.zips)
            self.assertAlmostEqual(float(info.download.split(" on the disk")[0].split()[-2]), unpacked / 1e9, delta=0.11)
            for part in engine.zips:
                self.assertEqual(len(part.file.sha256), 64)
                self.assertTrue(part.file.url.startswith("https://github.com/ggml-org/llama.cpp/releases/download/"))
                self.assertIn(files._ZIP.url.split("/")[-2], part.file.url)     # all of one version


class DeviceTest(unittest.TestCase):
    def test_the_card_of_each_engine(self) -> None:
        listing = ("Available devices:\n  {0}0: AMD Radeon(TM) Graphics (512 MiB, 400 MiB free)\n"
                   "  {0}1: AMD Radeon RX 7900 XT (20464 MiB, 20000 MiB free)\n")
        for folder, name in (("runtime", "Vulkan"), ("rocm", "ROCm"), ("cuda", "CUDA")):
            with (mock.patch.object(translation.subprocess, "run", return_value=mock.Mock(stdout=listing.format(name).encode())),
                  mock.patch.object(pc, "cards", return_value=[AMD])):
                self.assertEqual(translation.Translator._device(Path("x") / folder / "llama-server.exe", {}), f"{name}1")
        for problem in ({"return_value": mock.Mock(stdout=b"")},
                        {"side_effect": translation.subprocess.TimeoutExpired("x", 1)}):
            with mock.patch.object(translation.subprocess, "run", **problem):
                self.assertRaises(OSError, translation.Translator._device, Path("x/rocm/llama-server.exe"), {})


class TranslatorTest(unittest.TestCase):
    """The worker of the translator with a stand-in for the server."""

    wait_for = test_translation.ServerTests.wait_for
    ask = test_translation.ServerTests.ask

    def begin(self, bad: str = "") -> translation.Translator:
        test_translation.FakeServer.made = []
        self.news = []

        class Server(test_translation.FakeServer):
            def __init__(self, args, env=None, **more):
                if bad in Path(args[0]).parent.name and bad:
                    raise OSError("it does not start")
                super().__init__(args, env, **more)
        for target, name, value in (
            (translation.subprocess, "Popen", Server), (translation, "_TiedProcesses", mock.Mock()),
            (translation.files, "prepare", mock.Mock(return_value=True)), (translation, "_ANSWER_SECONDS", 0.25),
            (engines, "installed", lambda root, key: True),
            (translation.Translator, "_device", mock.Mock(return_value="ROCm0")),
        ):
            self.enterContext(mock.patch.object(target, name, value))
        self.t = translation.Translator(ROOT, lambda *event: self.news.append(event), engine="rocm")
        wait = self.t._stop.wait
        self.enterContext(mock.patch.object(self.t._stop, "wait", lambda seconds=None: wait(min(seconds, 0.05))))
        self.addCleanup(self.t.stop)
        self.t.start()
        self.wait_for(lambda: self.t.ready)
        return self.t

    def places(self) -> list[str]:
        return [Path(server.args[0]).parent.name for server in test_translation.FakeServer.made]

    def test_it_uses_the_engine(self) -> None:
        self.begin()
        self.assertEqual(self.places(), ["rocm"])
        self.wait_for(lambda: self.news[-1] == ("ready", "The translator is ready. It uses ROCm."))

    def test_vulkan_when_it_does_not_start(self) -> None:
        with self.assertLogs("voicecaptions.translation"):
            self.begin("rocm")
            self.assertEqual(self.places(), ["runtime"])
            self.wait_for(lambda: self.news[-1] == (
                "ready", "The translator is ready. It uses Vulkan, because ROCm did not work."))

    def test_vulkan_after_two_crashes(self) -> None:
        with self.assertLogs("voicecaptions.translation"):
            self.begin()
            for number in (2, 3):
                self.ask("crash")
                self.wait_for(lambda: len(self.places()) == number and self.t.ready)
        self.assertEqual(self.places(), ["rocm", "rocm", "runtime"])


    def test_vulkan_also_when_minutes_are_between_the_crashes(self) -> None:
        t = translation.Translator(ROOT, lambda *event: None, engine="rocm")
        late, used = [0.0], []

        def serve():
            used.append(t._engine)
            t._worked = True
            late[0] += 200      # so long it worked
            if len(used) == 4:
                t._stop.set()
        clock = mock.Mock(monotonic=lambda: time.monotonic() + late[0])
        with (mock.patch.object(t, "_serve", serve), mock.patch.object(translation, "time", clock),
              mock.patch.object(files, "prepare", return_value=True), mock.patch.object(engines, "installed", return_value=True),
              mock.patch.object(t._stop, "wait"), self.assertLogs("voicecaptions.translation")):
            t._run(False)
        self.assertEqual(used, ["rocm", "rocm", "vulkan", "vulkan"])


class VoiceTest(unittest.TestCase):
    def ai(self, key: str = "zonos", free: float = 12.0) -> ai_voice.AiVoice:
        self.enterContext(mock.patch.object(engines, "installed", lambda root, key: True))
        self.enterContext(mock.patch.object(pc, "has_vulkan", lambda: True))
        ai = ai_voice.AiVoice(ROOT, key, engine="rocm")
        self.used = []

        def start(card: bool) -> None:
            self.used.append(ai._engine if card else "processor")
            if self.used[-1] in self.bad:
                raise OSError
            ai.on_card, ai._process = card, mock.Mock(poll=lambda: None)
        self.enterContext(mock.patch.multiple(ai, _start=start, _free=lambda: free * pc.GB))
        return ai

    def test_the_way_back(self) -> None:
        for self.bad, used, words in (
                ((), ["rocm"], "with ROCm"),
                (("rocm",), ["rocm", "vulkan"], "with Vulkan, because ROCm did not work"),
                (("rocm", "vulkan"), ["rocm", "vulkan", "processor"], "uses the processor")):
            ai = self.ai()
            with self.assertLogs("voicecaptions.ai_voice"):
                ai.start()
            self.assertEqual(self.used, used)
            self.assertIn(words, ai.ready)
        self.bad = ("rocm", "vulkan")
        with self.assertLogs("voicecaptions.ai_voice"):
            self.assertRaises(ai_voice.Unusable, self.ai("vox").start)
        self.assertEqual(self.used, ["rocm", "vulkan"])

    def test_too_little_memory_for_the_engine_but_not_for_vulkan(self) -> None:
        self.bad = ()
        ai = self.ai(free=5.3)
        with self.assertLogs("voicecaptions.ai_voice"):
            ai.start()
            self.assertEqual(self.used, ["vulkan"])
            self.assertIn("ROCm needs more free graphics memory", ai.ready)
            ai.stop()
            with mock.patch.object(ai, "_free", lambda: 12 * pc.GB):
                ai.start()
        self.assertEqual(self.used, ["vulkan", "rocm"])
        self.assertIn("with ROCm", ai.ready)

    def test_it_lives_but_does_not_answer(self) -> None:
        self.bad = ()
        ai = self.ai()

        def ask(*_):
            if ai._engine == "rocm":
                raise TimeoutError
            return ai_voice.np.sin(ai_voice.np.arange(44100 * 2) / 9).astype(ai_voice.np.float32) * 0.3
        with mock.patch.object(ai, "_ask", ask), self.assertLogs("voicecaptions.ai_voice"):
            self.assertRaises(ai_voice.Unusable, ai.speak, "Hello my friend", "zonos:man:en", lambda *_: None)
            ai.speak("Hello my friend", "zonos:man:en", lambda *_: None)
        self.assertEqual(self.used, ["rocm", "rocm", "vulkan"])

    def test_a_crash_while_it_speaks(self) -> None:
        self.bad = ()
        ai = self.ai("vox")

        def ask(*_):
            if ai._engine == "rocm":
                ai._process.poll = lambda: 1
                raise ConnectionError
            return ai_voice.np.sin(ai_voice.np.arange(24000 * 2) / 9).astype(ai_voice.np.float32) * 0.3
        with mock.patch.object(ai, "_ask", ask), self.assertLogs("voicecaptions.ai_voice"):
            ai.speak("Hello my friend", "vox:man:en", lambda *_: None)
        self.assertEqual(self.used, ["rocm", "vulkan"])

    def test_the_program_of_the_engine(self) -> None:
        self.enterContext(mock.patch.object(engines, "installed", lambda root, key: True))
        ai = ai_voice.AiVoice(ROOT, "zonos", engine="rocm")
        for card, place in ((True, "rocm"), (False, "runtime")):    # the processor is a part of the normal version
            with (mock.patch.object(ai_voice.subprocess, "Popen") as popen, mock.patch.object(ai_voice, "_TiedProcesses"),
                  mock.patch.object(ai_voice.Translator, "_device", return_value="ROCm0"),
                  mock.patch.object(ai, "_healthy", return_value=True), mock.patch.object(ai, "_ask")):
                ai._start(card)
            self.assertEqual(Path(popen.call_args.args[0][0]).parent.name, place)


class ControllerTest(unittest.TestCase):
    PARTS = test_app.ControllerTest.PARTS
    setUp, settle, change = test_app.ControllerTest.setUp, test_app.ControllerTest.settle, test_app.ControllerTest.change

    def news(self) -> list[AiVoiceState]:
        return [call.args[0] for call in self.bridge.ai_voice.emit.call_args_list if call.args[0].key in engines.ENGINES]

    def test_from_the_download_to_the_end(self) -> None:
        here: set[str] = set()

        def download(root, key, status, stop):
            status("downloading", "5% downloaded.")
            here.add(key)
            status("ready", "")
            return True

        def remove(root, key):
            made.stop.assert_called()       # Windows locks the files of a program that runs
            here.discard(key)
        with (mock.patch.object(app, "Translator") as worker, mock.patch.object(pc, "cards", return_value=[AMD]),
              mock.patch.multiple(engines, installed=lambda root, key: key in here, download=download, remove=remove)):
            made = worker.return_value
            self.controller.start()
            self.settle()
            self.assertEqual(self.news(), [AiVoiceState("rocm"), AiVoiceState("cuda", "unfit")])
            self.change(caption_language="de")
            self.assertEqual(worker.call_args.args[3], "vulkan")
            self.controller.ai_voice_files("rocm", "download")
            self.assertTrue(test_voice.wait_for(lambda: self.news()[-1] == AiVoiceState("rocm", "ready")))
            self.settle()
            worker.assert_called_once()                         # it was not chosen yet
            self.change(graphics="rocm")
            self.assertEqual((worker.call_count, worker.call_args.args[3]), (2, "rocm"))
            made.stop.reset_mock()
            self.controller.ai_voice_files("rocm", "remove")    # while it is used
            self.settle()
            self.settle()
            self.assertEqual(self.news()[-2:], [AiVoiceState("rocm"), AiVoiceState("cuda", "unfit")])
            self.assertEqual(worker.call_count, 3)
            worker.call_args.args[1]("downloading", "5% downloaded.")
            made.start.reset_mock()
            self.change(graphics="vulkan")                      # the big download of the translator goes on
            made.start.assert_called_once_with(True)


class WindowTest(test_ui.WindowCase):
    def test_the_choice(self) -> None:
        window = self.make()
        window.open_settings()
        page, pressed = window.settings_page, []
        window.ai_voice.connect(lambda *what: pressed.append(what))
        rows, boxes = page.engines, page.engine_files
        window.show_ai_voice(AiVoiceState("rocm"))
        window.show_ai_voice(AiVoiceState("cuda", "unfit"))
        self.assertTrue(rows["vulkan"].isChecked())
        self.assertFalse(rows["rocm"].isEnabled() or rows["cuda"].isEnabled())
        self.assertIn("download", rows["rocm"].note)
        self.assertIn("no NVIDIA", rows["cuda"].note)
        self.assertFalse(boxes["rocm"].isHidden())
        self.assertTrue(boxes["cuda"].isHidden())
        boxes["rocm"].button.click()
        window.show_ai_voice(AiVoiceState("rocm", "ready"))
        self.assertIn("Press ROCm above", boxes["rocm"].state.text())
        rows["rocm"].click()
        self.assertEqual(window.settings.graphics, "rocm")
        self.assertEqual([key for key, row in rows.items() if row.isChecked()], ["rocm"])
        window.set_status("translation", "ready", "")
        self.assertIn("Chosen engine: ROCm", self.copied(page.copy_pc))
        window.show_ai_voice(AiVoiceState("rocm"))          # somebody deleted the files
        self.assertIn("Vulkan does the work", rows["rocm"].note)
        window.show_ai_voice(AiVoiceState("rocm", "ready"))
        boxes["rocm"].button.click()                        # delete: first back to Vulkan
        self.assertEqual(window.settings.graphics, "vulkan")
        self.assertEqual([key for key, row in rows.items() if row.isChecked()], ["vulkan"])
        self.assertEqual(pressed, [("rocm", "download"), ("rocm", "remove")])


class SettingsTest(unittest.TestCase):
    def test_an_unknown_engine(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            for value, result in (("rocm", "rocm"), ("cuda", "cuda"), ("magic", "vulkan"), (5, "vulkan")):
                path.write_text(json.dumps({"graphics": value}), encoding="utf-8")
                self.assertEqual(Settings.load(path).graphics, result)


if __name__ == "__main__":
    unittest.main()
