"""Builds "Voice Captions.exe" and the "python" folder that it needs. Nothing is downloaded.

    python tools/make_exe.py              build the program in this folder
    python tools/make_exe.py out.zip      ... and also pack it for a GitHub release

Run it with Python 3.14, after "Download Files.bat". The folder "python" is made from the "embeddable package" of
python.org, which must be in the folder "tools". The exe is compiled by the C# compiler that is part of Windows. "Download Files.bat" gets the big speech models.
The optional translator and its model stay outside the release zip.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import setup  # noqa: E402
from voicecaptions import __version__  # noqa: E402

TOOLS = ROOT / "tools"
RUNTIME = ROOT / "python"
EXE = ROOT / "Voice Captions.exe"
COMPILER = Path(os.environ["SystemRoot"], "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe")

# https://www.python.org/ftp/python/3.14.11/ has this file. The SHA-256 is also in the .spdx.json file there.
PYTHON_ZIP = TOOLS / "python-3.14.11-embed-amd64.zip"
PYTHON_SHA256 = "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"
# Parts of it that the program never uses.
SKIP_PYTHON = {"pythonw.exe", "python.cat", "_remote_debugging.pyd", "libtommath.dll", "python314._pth"}

IN_RELEASE = ["Voice Captions.exe", "Start Voice Captions.bat", "Download Files.bat", "README.md", "LICENSE",
              "THIRD-PARTY-NOTICES.md", "licenses", "run.py", "setup.py", "python", "voicecaptions",
              "models/silero_vad.onnx", "models/yamnet.onnx", "models/yamnet_class_map.csv",
              "libs/installed.txt", "libs/_portaudiowpatch.cp314-win_amd64.pyd", "libs/openvr_api.dll"]

# Keep only the libraries we use. The launchers in libs/bin contain local paths.
LIBRARIES = {"numpy", "numpy.libs", "onnxruntime", "pyaudiowpatch", "websocket"}
LIBRARIES.update(package.lower().replace("-", "_").replace("==", "-") + ".dist-info"
                 for package in setup.PACKAGES)
# Only these parts of Qt. Some of the others may only be used in programs under the GPL.
MICROSOFT = ["msvcp140*.dll", "vcruntime140*.dll", "vcomp140.dll"]
QT = {
    "PySide6": ["__init__.py", "_config.py", "_git_pyside_version.py", "support/*.py", "QtCore.pyd", "QtGui.pyd",
                "QtWidgets.pyd", "pyside6.abi3.dll", "Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll",
                "plugins/platforms/qwindows.dll", "plugins/styles/qmodernwindowsstyle.dll", *MICROSOFT],
    "shiboken6": ["__init__.py", "_config.py", "_git_shiboken_module_version.py", "Shiboken.pyd", "shiboken6.abi3.dll",
                  *MICROSOFT],
}


def make_runtime() -> None:
    """The Python of python.org, without the parts that the program never uses."""
    if Path(sys.base_prefix).resolve() == RUNTIME.resolve():
        raise SystemExit('Do not run this with the Python in the folder "python": that folder is made new.')
    if not PYTHON_ZIP.is_file():
        raise SystemExit(f'Put "{PYTHON_ZIP.name}" from python.org into the folder "tools" first.')
    if hashlib.sha256(PYTHON_ZIP.read_bytes()).hexdigest() != PYTHON_SHA256:
        raise SystemExit(f'"{PYTHON_ZIP.name}" is not the file from python.org. Get it again.')
    if RUNTIME.exists():
        shutil.rmtree(RUNTIME)
    RUNTIME.mkdir()
    with zipfile.ZipFile(PYTHON_ZIP) as package:
        for name in package.namelist():
            if name not in SKIP_PYTHON:
                package.extract(name, RUNTIME)
    # Python looks only here: never in the Python, or the settings, of the PC it runs on.
    (RUNTIME / "python314._pth").write_text("python314.zip\n.\n", encoding="utf-8")


def make_icon(target: Path) -> None:
    """The icon of the window, as an .ico file."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    sys.path.insert(0, str(ROOT / "libs"))
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtWidgets import QApplication
    from voicecaptions.ui import _app_icon
    app = QApplication([])
    icon, pictures = _app_icon(), []
    for size in (16, 24, 32, 48, 64, 128, 256):
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        icon.pixmap(size, size).save(buffer, "PNG")
        pictures.append((size, bytes(buffer.data())))
    app.shutdown()
    start = 6 + 16 * len(pictures)
    table, data = struct.pack("<HHH", 0, 1, len(pictures)), b""
    for size, picture in pictures:
        side = size % 256  # 0 means 256
        table += struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(picture), start + len(data))
        data += picture
    target.write_bytes(table + data)


def make_exe() -> None:
    source = (TOOLS / "launcher.cs").read_text(encoding="utf-8")
    number = __version__.split("-")[0]   # Windows wants four numbers, without "dev"
    with tempfile.TemporaryDirectory() as folder:
        icon = Path(folder, "icon.ico")
        make_icon(icon)
        code = Path(folder, "launcher.cs")
        code.write_text(source.replace("0.0.0.0", f"{number}.0").replace("VERSION", __version__), encoding="utf-8")
        subprocess.run([
            str(COMPILER), "/nologo", "/target:winexe", "/platform:x64", "/optimize+", f"/out:{EXE}",
            f"/win32icon:{icon}", f"/win32manifest:{TOOLS / 'launcher.manifest'}", str(code),
        ], check=True)


def _release_candidate(file: Path) -> bool:
    relative = file.relative_to(ROOT)
    name = file.name.lower()
    if any(p.startswith((".", "~")) or p.lower() in {"__pycache__", "temp", "tmp"}
           for p in relative.parts):
        return False
    if name.startswith(("settings.json", "log.txt", "crash.txt")) or name.endswith(
            (".part", ".partial", ".tmp", ".bak", ".old", ".log", ".pyc", ".gguf", ".bin", ".7z", "~")):
        return False
    if relative.parts[0] in {"python", "libs"} and name.endswith((".exe", ".dll")):
        if name.startswith(("llama", "ggml", "mtmd.", "libomp.")):
            return False
    if relative.parts[0] == "python":
        return len(relative.parts) == 2 and (name in {"python.exe", "python314.zip", "python314._pth", "license.txt"}
                                             or file.suffix.lower() in {".pyd", ".dll"})
    if relative.parts[0] == "voicecaptions":
        if relative == setup.COMPAT_CPU:
            return True
        return file.suffix == ".py" or relative.parts[1] in ("voices", "words") and file.suffix in {".mp3", ".json"}
    if relative.parts[0] == "licenses":
        return file.suffix.lower() in {"", ".txt", ".md"}
    return not name.endswith(".zip")


def release_files() -> list[Path]:
    """Every file of the release. It stops when one is missing, so no release is without its licences."""
    if not setup.is_good(ROOT / setup.COMPAT_CPU, None, setup.COMPAT_SHA256):
        raise SystemExit("The experimental CPU library is missing or damaged. See tools/build_compat.py.")
    libs, engine = ROOT / "libs", ROOT / "engine" / "bin" / "Release"
    files = [engine / name for name in (*setup.ENGINE_FILES, *setup.RUNTIME_FILES)]
    for folder, patterns in QT.items():
        for pattern in patterns:
            files += sorted((libs / folder).glob(pattern)) or [libs / folder / pattern]
    for name in [*IN_RELEASE, *(f"libs/{part}" for part in sorted(LIBRARIES))]:
        path = ROOT / name
        files += sorted(path.rglob("*")) if path.is_dir() else [path]
    files = [file for file in files if not file.is_dir()]
    if missing := [str(file.relative_to(ROOT)) for file in files if not file.is_file()]:
        raise SystemExit("These files are missing: " + ", ".join(missing))
    if bad := setup.bad_engine_files(verify_runtime=True):
        raise SystemExit(f"Wrong files in the speech engine: {', '.join(bad)}. Run setup.py again.")
    if not setup.runtime_sources_good():
        raise SystemExit('Wrong runtime files in "libs/PySide6". Run setup.py again.')
    return [file for file in files if _release_candidate(file)]


def make_release(target: Path) -> None:
    files = release_files()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for file in files:
            archive.write(file, Path("VoiceCaptions") / file.relative_to(ROOT))


def main() -> None:
    if sys.version_info[:2] != (3, 14):
        raise SystemExit("This needs Python 3.14.")
    make_runtime()
    make_exe()
    print(f"Made {EXE.name}")
    if len(sys.argv) > 1:
        target = Path(sys.argv[1]).resolve()
        make_release(target)
        print(f"Made {target} ({target.stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
