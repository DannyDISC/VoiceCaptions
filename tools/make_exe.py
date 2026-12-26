"""Builds "Voice Captions.exe" and the "python" folder that it needs. Nothing is downloaded.

    python tools/make_exe.py              build the program in this folder
    python tools/make_exe.py out.zip      ... and also pack it for a GitHub release

Run it with Python 3.12 from python.org, after "Download Files.bat". The exe is compiled by the
C# compiler that is part of Windows. The release zip has everything except the two big AI files:
GitHub allows at most 2 GB for one file. "Download Files.bat" gets those.
"""

from __future__ import annotations

import importlib.util
import marshal
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
RUNTIME = ROOT / "python"
EXE = ROOT / "Voice Captions.exe"
COMPILER = Path(os.environ["SystemRoot"], "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe")

# Parts of Python that the program never uses.
SKIP_LIBRARY = {"site-packages", "test", "idlelib", "tkinter", "turtledemo", "ensurepip", "lib2to3", "__pycache__"}
SKIP_MODULES = ("_test", "_ctypes_test", "_tkinter", "_msi", "tcl", "tk", "zlib1", "py.ico", "pyc.ico", "pyd.ico", "python_lib")

IN_RELEASE = ["Voice Captions.exe", "Start Voice Captions.bat", "Download Files.bat", "README.md", "run.py", "setup.py",
              "engine", "libs", "models", "python", "voicecaptions"]
TOO_BIG = {"ggml-large-v3.bin", "ggml-medium-q5_0.bin"}
STARTERS = ROOT / "libs" / "bin"  # made by pip for this PC only: each one has the path of its Python inside


def make_runtime() -> None:
    """The same layout as the "embeddable" Python from python.org."""
    source = Path(sys.base_prefix)
    if source.resolve() == RUNTIME.resolve():
        raise SystemExit("Run this with the Python 3.12 from python.org: py -3.12 tools/make_exe.py")
    if RUNTIME.exists():
        shutil.rmtree(RUNTIME)
    RUNTIME.mkdir()
    for name in ("python.exe", "python312.dll", "python3.dll", "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt"):
        shutil.copy2(source / name, RUNTIME)
    for file in (source / "DLLs").iterdir():
        if file.is_file() and not file.name.startswith(SKIP_MODULES):
            shutil.copy2(file, RUNTIME)
    with zipfile.ZipFile(RUNTIME / "python312.zip", "w", zipfile.ZIP_DEFLATED) as library:
        for file in sorted((source / "Lib").rglob("*.py")):
            name = file.relative_to(source / "Lib")
            if SKIP_LIBRARY.isdisjoint(name.parts):
                code = compile(file.read_bytes(), name.as_posix(), "exec", dont_inherit=True)
                library.writestr(name.with_suffix(".pyc").as_posix(),
                                 importlib.util.MAGIC_NUMBER + bytes(12) + marshal.dumps(code))
    # Python looks only here: never in the Python, or the settings, of the PC it runs on.
    (RUNTIME / "python312._pth").write_text("python312.zip\n.\n", encoding="utf-8")


def make_icon(target: Path) -> None:
    """The icon of the window, as an .ico file."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    sys.path[:0] = [str(ROOT / "libs"), str(ROOT)]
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
    with tempfile.TemporaryDirectory() as folder:
        icon = Path(folder, "icon.ico")
        make_icon(icon)
        subprocess.run([
            str(COMPILER), "/nologo", "/target:winexe", "/platform:x64", "/optimize+", f"/out:{EXE}",
            f"/win32icon:{icon}", f"/win32manifest:{TOOLS / 'launcher.manifest'}", str(TOOLS / "launcher.cs"),
        ], check=True)


def make_release(target: Path) -> None:
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name in IN_RELEASE:
            path = ROOT / name
            for file in sorted(path.rglob("*")) if path.is_dir() else [path]:
                if (file.is_file() and file.name not in TOO_BIG and "__pycache__" not in file.parts
                        and not file.is_relative_to(STARTERS)):
                    archive.write(file, Path("VoiceCaptions") / file.relative_to(ROOT))


def main() -> None:
    if sys.version_info[:2] != (3, 12):
        raise SystemExit("This needs Python 3.12.")
    make_runtime()
    make_exe()
    print(f"Made {EXE.name}")
    if len(sys.argv) > 1:
        target = Path(sys.argv[1]).resolve()
        make_release(target)
        print(f"Made {target} ({target.stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
