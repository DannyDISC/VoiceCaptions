"""Starts Voice Captions. Normally you open "Voice Captions.exe", which runs this."""

import ctypes
import re
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def show_error(text: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, "Voice Captions", 0x10)


def bad_files() -> list[str]:
    """Names of files that are not there, or were only partly copied."""
    from setup import FILES, bad_engine_files
    sizes = {path: size for path, _url, size, _digest in FILES}
    needed = [
        ROOT / "libs" / "installed.txt",
        ROOT / "models" / "ggml-large-v3.bin",
        ROOT / "models" / "ggml-medium-q5_0.bin",
        ROOT / "models" / "silero_vad.onnx",
        ROOT / "models" / "yamnet.onnx",
        ROOT / "models" / "yamnet_class_map.csv",
    ]
    return [
        path.name for path in needed
        if not path.is_file() or sizes.get(path) not in (None, path.stat().st_size)
    ] + bad_engine_files()


def main() -> int:
    sys.path[:0] = [str(ROOT / "libs"), str(ROOT)]
    bad = bad_files()
    if bad:
        show_error(
            "Some files are missing or damaged:\n\n" + "\n".join(bad)
            + '\n\nOpen "Download Files.bat" first. It gets them again.'
        )
        return 1
    if Path(sys.executable).name.lower().startswith("python"):
        # Its own button in the taskbar, not one shared with other Python programs.
        # The exe must not do this: its button would no longer belong to its shortcut.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("VoiceCaptions")
    try:
        from voicecaptions.app import main as run
        return run(ROOT)
    except Exception:
        # The name of the person's folder is often a real name. Python writes some paths with double backslashes.
        home = re.escape(str(Path.home())).replace(r"\\", r"\\{1,2}")
        details = re.sub(home, "%USERPROFILE%", traceback.format_exc(), flags=re.IGNORECASE)
        try:
            (ROOT / "crash.txt").write_text(details, encoding="utf-8")
        except OSError:
            pass  # the message below is what matters
        show_error("Voice Captions could not start. The error is also in crash.txt.\n\n" + details[-900:])
        return 1


if __name__ == "__main__":
    sys.exit(main())
