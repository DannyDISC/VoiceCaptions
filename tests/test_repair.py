"""Offline startup repairs and release contents. All damaged files are temporary stand-ins."""

from __future__ import annotations

import hashlib
import importlib
import io
import os
import sys
import subprocess
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "libs"), str(ROOT)]
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import run  # noqa: E402
import setup  # noqa: E402
from tools import make_exe  # noqa: E402


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class LocalRepairTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.engine = self.root / "engine"
        self.folder = self.engine / "bin" / "Release"
        self.cached = self.engine / setup.ENGINE_ZIP
        self.qt = self.root / "libs" / "PySide6"
        self.qt.mkdir(parents=True)
        self.folder.mkdir(parents=True)
        self.runtimes = {name: digest(name.encode()) for name in setup.RUNTIME_FILES}
        for name in self.runtimes:
            (self.qt / name).write_bytes(name.encode())
        self.server = self.folder / "whisper-server.exe"
        self.server.write_bytes(b"server")
        models = []
        (self.root / "models").mkdir()
        for target, url, _, _ in setup.FILES:
            if target.parent == setup.MODELS:
                path = self.root / "models" / target.name
                path.write_bytes(b"test")
                models.append((path, url, 4, None))
        (self.root / "libs" / "installed.txt").touch()
        self.enterContext(mock.patch.object(run, "ROOT", self.root))
        self.enterContext(mock.patch.multiple(setup, ENGINE=self.engine, LIBS=self.root / "libs",
                                              ENGINE_FILES={self.server.name: digest(b"server")},
                                              RUNTIME_FILES=self.runtimes, FILES=models))
        for module, name in ((setup, "download"), (setup.urllib.request, "urlopen"),
                             (setup.subprocess, "run"), (run, "show_error")):
            self.enterContext(mock.patch.object(module, name, side_effect=AssertionError(name)))

    def cache(self, data: bytes = b"server") -> None:
        with zipfile.ZipFile(self.cached, "w") as archive:
            archive.writestr("Release/whisper-server.exe", data)
            archive.writestr("Release/extra.dll", b"ignore")
        self.enterContext(mock.patch.object(setup, "ENGINE_ZIP_SHA256", digest(self.cached.read_bytes())))

    def test_missing_and_old_runtime_are_fixed_without_a_zip(self) -> None:
        (self.folder / "vcomp140.dll").write_bytes(b"old")
        self.assertEqual(run.bad_files(repair=True), [])
        for name in self.runtimes:
            self.assertEqual((self.folder / name).read_bytes(), name.encode())
        with mock.patch.object(setup.os, "replace", side_effect=AssertionError("unnecessary write")):
            self.assertEqual(run.bad_files(repair=True), [])

    def test_verified_zip_repairs_engine_only(self) -> None:
        self.cache()
        self.server.write_bytes(b"broken")
        self.assertEqual(run.bad_files(repair=True), [])
        self.assertEqual(self.server.read_bytes(), b"server")
        self.assertFalse((self.folder / "extra.dll").exists())

    def test_no_cache_and_wrong_zip_hash_leave_the_server_alone(self) -> None:
        self.server.write_bytes(b"broken")
        self.assertEqual(run.bad_files(repair=True), [self.server.name])
        self.cache()
        with self.cached.open("ab") as file:
            file.write(b"changed")
        with mock.patch.object(setup.zipfile, "ZipFile", side_effect=AssertionError("unverified archive")):
            self.assertEqual(run.bad_files(repair=True), [self.server.name])
        self.assertEqual(self.server.read_bytes(), b"broken")

    def test_wrong_zip_member_and_bad_runtime_sources_are_refused(self) -> None:
        self.cache(b"wrong")
        self.server.unlink()
        (self.qt / "vcomp140.dll").write_bytes(b"changed")
        (self.qt / "msvcp140.dll").unlink()
        self.assertCountEqual(run.bad_files(repair=True), [self.server.name, "vcomp140.dll", "msvcp140.dll"])
        self.assertFalse(self.server.exists())
        self.assertFalse((self.folder / "vcomp140.dll").exists())

    def test_locked_dll_is_preserved_and_temporary_copy_removed(self) -> None:
        self.assertEqual(run.bad_files(repair=True), [])
        dll = self.folder / "vcomp140.dll"
        dll.write_bytes(b"old")
        with mock.patch.object(setup.os, "replace", side_effect=PermissionError):
            self.assertEqual(run.bad_files(repair=True), [dll.name])
        self.assertEqual(dll.read_bytes(), b"old")
        self.assertEqual(list(self.folder.glob("*.tmp")), [])

    def test_release_includes_runtime_but_excludes_private_and_optional_files(self) -> None:
        self.assertEqual(run.bad_files(repair=True), [])
        self.cache()
        self.enterContext(mock.patch.object(setup, "COMPAT_SHA256", digest(b"")))
        keep = {"python/python314.zip", "python/python.exe", "voicecaptions/translation_files.py",
                "licenses/Apache-2.0.txt", "libs/numpy/__init__.py", setup.COMPAT_CPU.as_posix()}
        skip = {"settings.json", "log.txt", "crash.txt", "models/large.gguf", "models/large.gguf.part",
                "models/foreign.onnx", "engine/bin/Release/llama-server.exe", "engine/translator/ggml.dll",
                "voicecaptions/__pycache__/app.pyc", "voicecaptions/app.py.tmp", "licenses/log.txt.1",
                "python/download.zip", "python/llama.dll", "libs/numpy/broken.part", "libs/numpy/settings.json",
                "libs/numpy/~backup.py", "libs/llama/llama.dll", "voicecaptions/native/other.dll",
                "engine/bin/Experimental/whisper-server.exe"}
        for name in keep | skip:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        for name in make_exe.IN_RELEASE:
            path = self.root / name
            if not path.exists():
                path.touch()
        with mock.patch.multiple(make_exe, ROOT=self.root, QT={}, LIBRARIES={"numpy"}):
            paths = make_exe.release_files()
            included = {p.relative_to(self.root).as_posix() for p in paths}
            self.assertEqual(len(included), len(paths))
            self.assertTrue(keep <= included)
            self.assertFalse(skip & included)
            (self.root / setup.COMPAT_CPU).write_bytes(b"broken")
            with self.assertRaisesRegex(SystemExit, "experimental CPU"):
                make_exe.release_files()
            (self.root / setup.COMPAT_CPU).write_bytes(b"")
            self.assertNotIn(self.cached, paths)
            self.assertEqual({p.name for p in paths if p.parent == self.folder},
                             {self.server.name, *self.runtimes})
            self.assertEqual({p.name for p in paths if p.parent == self.root / "models"},
                             {"silero_vad.onnx", "yamnet.onnx", "yamnet_class_map.csv"})
            (self.folder / "vcomp140.dll").write_bytes(b"broken")
            with self.assertRaisesRegex(SystemExit, "vcomp140.dll"):
                make_exe.release_files()
            self.assertEqual(run.bad_files(repair=True), [])
            (self.qt / "vcomp140.dll").write_bytes(b"broken")
            with self.assertRaisesRegex(SystemExit, "PySide6"):
                make_exe.release_files()


class CompatibilityTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.engine = self.root / "engine"
        self.release = self.engine / "bin" / "Release"
        self.release.mkdir(parents=True)
        self.portable = self.root / setup.COMPAT_CPU
        self.portable.parent.mkdir(parents=True)
        self.portable.write_bytes(b"portable")
        self.original = {"ggml-cpu.dll": b"AVX2", "ggml-vulkan.dll": b"vulkan",
                         "whisper-server.exe": b"server", "whisper-quantize.exe": b"quantize"}
        self.enterContext(mock.patch.multiple(setup, COMPAT_SHA256=digest(b"portable"),
                                              ENGINE_FILES={name: digest(data) for name, data in self.original.items()},
                                              RUNTIME_FILES={"runtime.dll": digest(b"runtime")}))
        self.original["runtime.dll"] = b"runtime"
        for name, data in self.original.items():
            (self.release / name).write_bytes(data)
        self.enterContext(mock.patch.object(setup, "download", side_effect=AssertionError("no downloads")))

    def test_portable_folder_is_separate_checked_and_repaired(self):
        expected = self.original | {"ggml-cpu.dll": b"portable"}
        (self.release / "extra.dll").touch()
        target = setup.compatible_engine(self.engine)
        self.assertEqual(target, self.engine / "bin" / "Experimental")
        self.assertEqual({path.name: path.read_bytes() for path in target.iterdir()}, expected)
        with mock.patch.object(setup, "_install_verified", side_effect=AssertionError("unchanged")):
            self.assertEqual(setup.compatible_engine(self.engine), target)
        (target / "ggml-cpu.dll").write_bytes(b"AVX2")
        (target / "runtime.dll").unlink()
        setup.compatible_engine(self.engine)
        for name, data in self.original.items():
            self.assertEqual((self.release / name).read_bytes(), data)
            self.assertEqual((target / name).read_bytes(), expected[name])

    def test_never_copies_a_broken_library_or_server(self):
        self.portable.write_bytes(b"old")
        with self.assertRaises(ValueError):
            setup.compatible_engine(self.engine)
        self.portable.write_bytes(b"portable")
        (self.release / "whisper-server.exe").write_bytes(b"wrong")
        with self.assertRaises(ValueError):
            setup.compatible_engine(self.engine)
        self.assertFalse((self.engine / "bin/Experimental/whisper-server.exe").exists())


class GuidedRepairTest(unittest.TestCase):
    def setUp(self) -> None:
        self.request = self.enterContext(mock.patch.object(setup.urllib.request, "urlopen"))
        self.enterContext(mock.patch.object(setup.subprocess, "run", side_effect=AssertionError("subprocess")))
        self.enterContext(mock.patch.object(run, "show_error", side_effect=AssertionError("message box")))
        self.target = Path(self.enterContext(tempfile.TemporaryDirectory())) / "ggml-medium-q5_0.bin"
        self.url = "https://example.invalid/model"
        self.files = [(self.target, self.url, 4, digest(b"good"))]

    def test_consent_list_is_limited_to_the_required_downloads(self) -> None:
        files = setup.repair_files(["whisper.dll", "ggml.dll", "yamnet_class_map.csv"])
        self.assertEqual([f[0].name for f in files], [setup.ENGINE_ZIP, "yamnet_class_map.csv"])
        details = setup.repair_details(setup.FILES)
        for path, url, size, checksum in setup.FILES:
            for value in (path.name, url, f"{size:,} bytes", setup.LICENCES[path.name]):
                self.assertIn(value, details)
            self.assertRegex(checksum, r"^[0-9a-f]{64}$")
        self.assertFalse(setup.repair_files(["installed.txt", "ggml.dll"]))
        self.assertFalse(setup.repair_files([]))
        self.request.assert_not_called()

    def test_bad_download_does_not_replace_original_and_retry_can_resume(self) -> None:
        self.target.write_bytes(b"old")
        response = io.BytesIO(b"fake")
        response.status = 200
        self.request.return_value = response
        progress = mock.Mock()
        with self.assertRaises(OSError):
            setup.download(self.url, self.target, 4, digest(b"good"), progress=progress)
        self.assertEqual(self.target.read_bytes(), b"old")
        part = self.target.with_name(self.target.name + ".part")
        self.assertFalse(part.exists())
        part.write_bytes(b"go")
        response = io.BytesIO(b"od")
        response.status = 206
        response.headers = {"Content-Range": "bytes 2-3/4"}
        self.request.return_value = response
        setup.download(self.url, self.target, 4, digest(b"good"), progress=progress)
        self.assertEqual(self.request.call_args.args[0].get_header("Range"), "bytes=2-")
        self.assertEqual(self.target.read_bytes(), b"good")
        self.assertEqual(progress.call_args.args[1], 100)

    def test_main_only_opens_after_repair_or_if_already_ready(self) -> None:
        from PySide6.QtWidgets import QApplication
        qt = QApplication.instance() or QApplication([])
        self.assertEqual(qt.platformName(), "offscreen")
        root = self.target.parent
        app = mock.Mock()
        app.main.return_value = 0
        with (mock.patch.object(run, "ROOT", root), mock.patch.object(sys, "path", list(sys.path)),
              mock.patch.object(sys, "executable", "Voice Captions.exe"),
              mock.patch.dict(sys.modules, {"voicecaptions.app": app}),
              mock.patch.object(run, "show_error") as message,
              mock.patch.object(run, "bad_files", return_value=[self.target.name]) as check,
              mock.patch.object(run, "repair_dialog", return_value=False) as dialog):
            self.assertEqual(run.main(), 1)
            self.assertIn("Unzip", message.call_args.args[0])
            dialog.assert_not_called()
            plugin = root / "libs/PySide6/plugins/platforms/qwindows.dll"
            plugin.parent.mkdir(parents=True)
            plugin.touch()
            self.assertEqual(run.main(), 0)
            app.main.assert_not_called()
            dialog.return_value = True
            self.assertEqual(run.main(), 0)
            app.main.assert_called_once_with(root)
            check.return_value = []
            self.assertEqual(run.main(), 0)
            self.assertEqual(app.main.call_count, 2)
            self.assertEqual(dialog.call_count, 2)
        self.request.assert_not_called()

    def test_offscreen_cancel_and_retry(self) -> None:
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QPlainTextEdit, QPushButton
        app = QApplication.instance() or QApplication([])
        self.assertEqual(app.platformName(), "offscreen")
        timer = QTimer()
        seen = []
        reply = io.BytesIO(b"good")
        reply.status = 200
        self.request.side_effect = [OSError("interrupted"), reply]

        def act() -> None:
            dialog = app.activeModalWidget()
            if dialog is None:
                return
            if len(seen) > 150:  # Always leave the nested event loop on failure.
                dialog.reject()
                return
            buttons = {b.text(): b for b in dialog.findChildren(QPushButton) if b.isEnabled()}
            seen.append((self.request.call_count, dialog.findChild(QPlainTextEdit).toPlainText()))
            if len(seen) == 1:
                buttons["Cancel"].click()
            elif "Download and repair" in buttons:
                buttons["Download and repair"].click()
            elif "Retry" in buttons:
                buttons["Retry"].click()

        timer.timeout.connect(act)
        timer.start(20)
        try:
            with mock.patch.object(run, "bad_files", return_value=[]) as check:
                self.assertFalse(run.repair_dialog(self.files))
                self.request.assert_not_called()
                self.assertTrue(run.repair_dialog(self.files))
                check.assert_called_once_with(repair=True)
        finally:
            timer.stop()
        self.assertEqual(seen[:2], [(0, setup.repair_details(self.files))] * 2)
        self.assertEqual(self.request.call_count, 2)
        self.assertEqual(self.target.read_bytes(), b"good")


class RuntimeTest(unittest.TestCase):
    """The build of the folder python, with small stand-ins and never in the real folder."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.package, self.runtime = self.root / "python.zip", self.root / "python"
        self.names = ["python.exe", "python314.dll", "python314.zip", "LICENSE.txt", "select.pyd"]
        with zipfile.ZipFile(self.package, "w") as package:
            for name in [*self.names, *make_exe.SKIP_PYTHON]:
                package.writestr(name, name)
        self.enterContext(mock.patch.multiple(make_exe, RUNTIME=self.runtime, PYTHON_ZIP=self.package,
                                              PYTHON_SHA256=digest(self.package.read_bytes())))

    def test_only_what_the_program_needs(self) -> None:
        self.runtime.mkdir()
        (self.runtime / "python312.dll").write_bytes(b"old")
        make_exe.make_runtime()
        self.assertEqual({path.name for path in self.runtime.iterdir()}, {*self.names, "python314._pth"})
        self.assertEqual((self.runtime / "select.pyd").read_bytes(), b"select.pyd")
        self.assertEqual((self.runtime / "python314._pth").read_text(), "python314.zip\n.\n")

    def test_a_wrong_file_changes_nothing(self) -> None:
        self.runtime.mkdir()
        (self.runtime / "python.exe").write_bytes(b"old")
        self.package.write_bytes(self.package.read_bytes() + b"x")
        with self.assertRaisesRegex(SystemExit, "not the file from python.org"):
            make_exe.make_runtime()
        self.package.unlink()
        with self.assertRaisesRegex(SystemExit, "Put "):
            make_exe.make_runtime()
        with (mock.patch.object(sys, "base_prefix", str(self.runtime)), self.assertRaisesRegex(SystemExit, "Do not run this")):
            make_exe.make_runtime()
        self.assertEqual((self.runtime / "python.exe").read_bytes(), b"old")


class MessageTest(unittest.TestCase):
    def test_a_long_path_is_not_called_a_missing_file(self) -> None:
        for length, words in ((191, "too long for Windows (191 letters)"), (190, "missing or cannot open")):
            root = Path("C:\\" + "x" * (length - 3))
            with mock.patch.object(run, "ROOT", root), mock.patch.object(run, "show_error") as message:
                self.assertEqual(run.restore_app(), 1)
            self.assertIn(words, message.call_args[0][0])


class SmallModelTests(unittest.TestCase):
    """The Best speech AI is made from the big file of an older version, without a download."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.models, self.engine = self.root / "models", self.root / "engine"
        self.models.mkdir()
        (self.models / setup.FULL_MODEL).write_bytes(b"big")
        self.small = self.models / setup.SMALL_MODEL
        entry = (self.small, "https://example.invalid/", 5, digest(b"small"))
        self.enterContext(mock.patch.multiple(setup, FILES=[entry], FULL_MODEL_SIZE=3))

    def make(self, data: bytes | None, code: int = 0) -> bool:
        real = subprocess.Popen

        def tool(command, **options):
            self.assertEqual(command[1:], [setup.FULL_MODEL, setup.SMALL_MODEL + ".new", "q5_0"])
            write = f"open({command[2]!r}, 'wb').write({data!r});" if data is not None else ""
            return real([sys.executable, "-I", "-c", f"import sys; {write} sys.exit({code})"], **options)
        with mock.patch.object(setup.subprocess, "Popen", tool):
            return setup.make_small_model(self.models, self.engine)

    def names(self) -> set[str]:
        return {path.name for path in self.models.iterdir()}

    def test_it_is_made_and_the_big_one_stays(self) -> None:
        self.assertTrue(self.make(b"small"))
        self.assertEqual(self.small.read_bytes(), b"small")
        self.assertEqual(self.names(), {setup.FULL_MODEL, setup.SMALL_MODEL})   # an older version needs the big one

    def test_an_older_cpu_uses_the_compatible_tool_for_an_old_model(self) -> None:
        with mock.patch("voicecaptions.pc.has_avx2", return_value=False), \
                mock.patch.object(setup, "compatible_engine", return_value=self.engine / "bin/Experimental") as prepare:
            self.assertTrue(self.make(b"small"))
            prepare.assert_called_once_with(self.engine)

    def test_a_wrong_result_is_never_used(self) -> None:
        for data, code in ((b"wrong", 0), (b"small", 3), (None, 0)):
            with self.subTest(data=data, code=code):
                self.assertFalse(self.make(data, code))
                self.assertEqual(self.names(), {setup.FULL_MODEL})

    def test_it_does_nothing_without_a_good_big_file(self) -> None:
        (self.models / setup.FULL_MODEL).write_bytes(b"half of it")
        with mock.patch.object(setup.subprocess, "Popen", side_effect=AssertionError):
            self.assertFalse(setup.make_small_model(self.models, self.engine))

    def test_a_missing_tool_is_no_crash(self) -> None:
        self.assertFalse(setup.make_small_model(self.models, self.engine))
        self.assertEqual(self.names(), {setup.FULL_MODEL})


if __name__ == "__main__":
    unittest.main()
