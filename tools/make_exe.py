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
sys.path.insert(0, str(ROOT))

import setup  # noqa: E402
from voicecaptions import __version__  # noqa: E402

TOOLS = ROOT / "tools"
RUNTIME = ROOT / "python"
EXE = ROOT / "Voice Captions.exe"
COMPILER = Path(os.environ["SystemRoot"], "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe")

# Parts of Python that the program never uses.
SKIP_LIBRARY = {"site-packages", "test", "idlelib", "tkinter", "turtledemo", "ensurepip", "lib2to3", "__pycache__"}
SKIP_MODULES = ("_test", "_ctypes_test", "_tkinter", "_msi", "tcl", "tk", "zlib1", "py.ico", "pyc.ico", "pyd.ico", "python_lib")

IN_RELEASE = ["Voice Captions.exe", "Start Voice Captions.bat", "Download Files.bat", "README.md", "LICENSE",
              "THIRD-PARTY-NOTICES.md", "licenses", "run.py", "setup.py", "models", "python", "voicecaptions"]
TOO_BIG = {"ggml-large-v3.bin", "ggml-medium-q5_0.bin"}

# Not in the release: libs/bin is made by pip for this PC only (each file has the path of its Python inside),
# and the others are only for parts of ONNX Runtime that the program does not use.
SKIP_LIBS = ("bin", "flatbuffers", "google", "packaging", "protobuf")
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


def release_files() -> list[Path]:
    """Every file of the release. It stops when one is missing, so no release is without its licences."""
    libs, engine = ROOT / "libs", ROOT / "engine" / "bin" / "Release"
    files = [engine / name for name in setup.ENGINE_FILES]
    for folder, patterns in QT.items():
        for pattern in patterns:
            files += sorted((libs / folder).glob(pattern)) or [libs / folder / pattern]
    for part in sorted(libs.iterdir()):
        if part.name not in QT and not part.name.startswith(SKIP_LIBS):
            files += [part] if part.is_file() else sorted(part.rglob("*"))
    for name in IN_RELEASE:
        path = ROOT / name
        files += sorted(path.rglob("*")) if path.is_dir() else [path]
    files = [file for file in files
             if not file.is_dir() and file.name not in TOO_BIG and "__pycache__" not in file.parts]
    if missing := [str(file) for file in files if not file.is_file()]:
        raise SystemExit("These files are missing: " + ", ".join(missing))
    if bad := setup.bad_engine_files():
        raise SystemExit(f"Wrong files in the speech engine: {', '.join(bad)}. Run setup.py again.")
    return files


def make_release(target: Path) -> None:
    files = release_files()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for file in files:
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
