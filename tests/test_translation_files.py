"""Offline tests for installing, checking and repairing the optional translator."""

from __future__ import annotations

import hashlib
import io
import sys
import tempfile
import threading
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from voicecaptions import translation_files as files


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def reply(data: bytes, byte_range: str = "") -> io.BytesIO:
    result = io.BytesIO(data)
    result.status = 206 if byte_range else 200
    result.headers = {"Content-Range": byte_range}
    return result


class TranslationFilesTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.model = files.model_path(self.root)
        self.model.parent.mkdir()
        self.runtime = files.runtime_dir(self.root)
        self.archive = self.runtime.parent / files.ZIP_NAME
        self.archive.parent.mkdir(parents=True)
        self.vc = self.root / "libs" / "PySide6" / "msvcp140.dll"
        self.vc.parent.mkdir(parents=True)
        self.vc.write_bytes(b"VC")
        self.stop = threading.Event()
        self.events = []
        self.model_data = b"model-contents"
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as z:
            z.writestr("llama-server.exe", b"EXE")
            z.writestr("ggml.dll", b"DLL")
            z.writestr("unused.exe", b"not needed")
            z.writestr("../unexpected.dll", b"ignored")
        self.zip_data = buffer.getvalue()
        self.enterContext(mock.patch.multiple(
            files, _offered={}, _VC={self.vc.name: digest(b"VC")},
            _SERVER={"llama-server.exe": digest(b"EXE"), "ggml.dll": digest(b"DLL")},
            _ZIP=files._File(files._ZIP.url, len(self.zip_data), digest(self.zip_data), files._ZIP.description),
            _MODEL=files._File(files._MODEL.url, len(self.model_data), digest(self.model_data),
                               files._MODEL.description),
        ))
        opener = self.enterContext(mock.patch.object(files.urllib.request, "build_opener"))
        self.get = opener.return_value.open
        self.get.side_effect = AssertionError("Unexpected download")

    def check(self, download=False):
        return files.prepare(self.root, lambda *event: self.events.append(event), self.stop, download=download)

    def install_cache(self):
        self.model.write_bytes(self.model_data)
        self.archive.write_bytes(self.zip_data)

    def test_download_needs_click_and_shows_size_source_and_licence(self):
        self.assertFalse(self.check())
        self.get.assert_not_called()
        state, message = self.events[-1]
        self.assertEqual(state, "missing")
        self.assertNotRegex("".join(text for _, text in self.events), "(?i)caption|english")
        for text in (files.MODEL_NAME, files.ZIP_NAME, "Tencent", "Hugging Face",
                     "1.35 GB", "30.7 MB", "GitHub", "MIT", "Apache 2.0"):
            self.assertIn(text, message)
        self.get.side_effect = [reply(self.zip_data), reply(self.model_data)]
        self.assertTrue(self.check(True))
        urls = [c.args[0].full_url for c in self.get.call_args_list]
        self.assertEqual(urls, [files._ZIP.url, files._MODEL.url])
        self.assertTrue(all(url.startswith("https://") for url in urls))
        self.assertIn("downloading", [event[0] for event in self.events])
        self.assertEqual(self.archive.read_bytes(), self.zip_data)
        self.assertEqual(self.model.read_bytes(), self.model_data)
        self.assertEqual((self.runtime / "ggml.dll").read_bytes(), b"DLL")
        self.assertFalse((self.runtime / "unused.exe").exists())
        self.assertFalse((self.archive.parent / "unexpected.dll").exists())

    def test_missing_and_damaged_dlls_repaired_offline(self):
        self.install_cache()
        self.assertTrue(self.check())
        (self.runtime / "llama-server.exe").unlink()
        (self.runtime / "ggml.dll").write_bytes(b"BAD")
        (self.runtime / self.vc.name).write_bytes(b"XX")
        self.assertTrue(self.check())
        self.assertEqual((self.runtime / self.vc.name).read_bytes(), b"VC")
        self.assertEqual((self.runtime / "ggml.dll").read_bytes(), b"DLL")
        self.assertEqual((self.runtime / "llama-server.exe").read_bytes(), b"EXE")
        self.archive.unlink()
        self.assertTrue(self.check())  # working install needs no ZIP
        self.get.assert_not_called()

    def test_broken_archive_requires_only_engine_and_click_does_not_approve_new_files(self):
        self.install_cache()
        self.archive.write_bytes(b"x" * len(self.zip_data))
        self.assertFalse(self.check())
        self.assertIn(files.ZIP_NAME, self.events[-1][1])
        self.assertNotIn(files.MODEL_NAME, self.events[-1][1])
        self.model.unlink()
        self.assertFalse(self.check(True))
        self.assertIn(files.MODEL_NAME, self.events[-1][1])
        self.assertIn(files.ZIP_NAME, self.events[-1][1])
        self.get.assert_not_called()

    def test_wrong_model_same_size_never_replaced_by_unverified_bytes(self):
        self.install_cache()
        bad = b"x" * len(self.model_data)
        self.model.write_bytes(bad)
        self.assertFalse(self.check())
        self.assertIn(files.MODEL_NAME, self.events[-1][1])
        self.assertNotIn(files.ZIP_NAME, self.events[-1][1])
        self.get.side_effect = [reply(b"y" * len(self.model_data)), reply(self.model_data)]
        self.assertFalse(self.check(True))
        self.assertEqual(self.events[-1][0], "error")
        self.assertEqual(self.model.read_bytes(), bad)
        self.assertFalse(files._part(self.model).exists())
        self.assertTrue(self.check(True))
        self.assertEqual(self.model.read_bytes(), self.model_data)

    def test_short_download_resumes_on_retry(self):
        self.archive.write_bytes(self.zip_data)
        self.assertFalse(self.check())
        size = len(self.model_data)
        self.get.side_effect = [reply(self.model_data[:3]), reply(self.model_data[3:], f"bytes 3-{size-1}/{size}")]
        self.assertFalse(self.check(True))
        self.assertFalse(self.model.exists())
        self.assertEqual(files._part(self.model).read_bytes(), self.model_data[:3])
        self.assertTrue(self.check(True))
        self.assertEqual(self.get.call_args.args[0].get_header("Range"), "bytes=3-")
        self.assertEqual(self.model.read_bytes(), self.model_data)

    def test_server_ignoring_range_starts_again(self):
        self.archive.write_bytes(self.zip_data)
        files._part(self.model).write_bytes(b"wrong")
        self.assertFalse(self.check())
        self.get.side_effect = [reply(self.model_data)]
        self.assertTrue(self.check(True))
        self.assertEqual(self.model.read_bytes(), self.model_data)

    def test_invalid_resume_restarts_without_manual_cleanup(self):
        self.archive.write_bytes(self.zip_data)
        files._part(self.model).write_bytes(b"old")
        self.assertFalse(self.check())
        self.get.side_effect = [urllib.error.HTTPError(files._MODEL.url, 416, "", {}, None),
                                reply(self.model_data)]
        self.assertFalse(self.check(True))
        self.assertEqual(self.events[-1][0], "error")
        self.assertFalse(files._part(self.model).exists())
        self.assertTrue(self.check(True))
        self.assertIsNone(self.get.call_args.args[0].get_header("Range"))

    def test_unexpected_resume_position_cannot_replace_model(self):
        self.archive.write_bytes(self.zip_data)
        files._part(self.model).write_bytes(b"old")
        self.assertFalse(self.check())
        self.get.side_effect = [reply(self.model_data[2:], "bytes 2-13/14")]
        self.assertFalse(self.check(True))
        self.assertEqual(self.events[-1][0], "error")
        self.assertFalse(self.model.exists())
        self.assertFalse(files._part(self.model).exists())

    def test_cancel_during_download_then_finish_offline(self):
        self.archive.write_bytes(self.zip_data)
        self.assertFalse(self.check())
        self.get.side_effect = [reply(self.model_data)]

        def cancel(state, text):
            if state == "downloading" and "100%" in text:
                self.stop.set()

        self.assertFalse(files.prepare(self.root, cancel, self.stop, download=True))
        self.assertFalse(self.model.exists())
        self.stop.clear()
        self.assertTrue(self.check())
        self.get.assert_called_once()

    def test_fallback_source_for_microsoft_dll(self):
        self.install_cache()
        self.vc.unlink()
        self.assertFalse(self.check())
        self.assertEqual(self.events[-1][0], "error")
        backup = self.root / "engine" / "bin" / "Release" / self.vc.name
        backup.parent.mkdir(parents=True)
        backup.write_bytes(b"VC")
        self.assertTrue(self.check())
        self.assertEqual((self.runtime / self.vc.name).read_bytes(), b"VC")

    def test_errors_do_not_reveal_paths_or_signed_urls(self):
        self.assertFalse(self.check())
        self.get.side_effect = urllib.error.URLError(f"{self.root} secret")
        self.assertFalse(self.check(True))
        state, message = self.events[-1]
        self.assertEqual(state, "error")
        self.assertNotIn(str(self.root), message)
        self.assertNotIn("secret", message)
        self.assertNotIn("English", message)
        self.assertIn("Try again", message)

    def test_unsafe_redirect_rejected(self):
        with self.assertRaises(files._Problem):
            files._HTTPS().redirect_request(None, None, 302, "", {}, "http://example.invalid/file")


if __name__ == "__main__":
    unittest.main()
