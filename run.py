"""Starts Voice Captions. Normally you open "Voice Captions.exe", which runs this."""

import queue
import re
import sys
import threading
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def show_error(text: str) -> None:
    import ctypes  # not at the top: updater.repair() below must work without it
    ctypes.windll.user32.MessageBoxW(None, text, "Voice Captions", 0x10)


def bad_files(*, repair: bool = False) -> list[str]:
    """Names of files that are not there, or were only partly copied."""
    from setup import FILES, SMALL_MODEL, bad_engine_files, full_model_here, repair_engine_locally
    sizes = {path: size for path, _url, size, _digest in FILES}
    needed = [
        ROOT / "libs" / "installed.txt",
        ROOT / "models" / SMALL_MODEL,
        ROOT / "models" / "ggml-medium-q5_0.bin",
        ROOT / "models" / "silero_vad.onnx",
        ROOT / "models" / "yamnet.onnx",
        ROOT / "models" / "yamnet_class_map.csv",
    ]
    if not needed[1].is_file() and full_model_here(ROOT / "models"):
        del needed[1]   # after an update from an older version: the speech engine makes this file itself
    return [
        path.name for path in needed
        if not path.is_file() or sizes.get(path) not in (None, path.stat().st_size)
    ] + (repair_engine_locally() if repair else bad_engine_files())


def repair_dialog(files: list) -> bool:
    """Show the exact offer first. Only the button starts a network request."""
    import setup
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QDialog, QHBoxLayout, QPlainTextEdit, QProgressBar, QVBoxLayout
    from voicecaptions import words
    from voicecaptions.settings import Settings
    from voicecaptions.worded import QLabel, QPushButton

    words.choose(Settings.load(ROOT / "settings.json").program_language)
    dialog = QDialog()
    dialog.setWindowTitle("Voice Captions")
    dialog.resize(640, 440)
    box = QVBoxLayout(dialog)
    heading = QLabel("Voice Captions needs these files")
    heading.setStyleSheet("font-size: 18px; font-weight: bold;")
    box.addWidget(heading)
    size = sum(item[2] for item in files)
    amount = f"{size / 1e9:.2f} GB" if size >= 1e9 else f"{size / 1e6:.1f} MB"
    box.addWidget(QLabel(f"Up to {amount}. Only the files below will be downloaded."))
    details = QPlainTextEdit(setup.repair_details(files))
    details.setReadOnly(True)
    box.addWidget(details)
    status = QLabel("Choose Download and repair to continue. You can resume a stopped download.")
    status.setWordWrap(True)
    box.addWidget(status)
    bar = QProgressBar()
    bar.setValue(0)
    box.addWidget(bar)
    buttons = QHBoxLayout()
    buttons.addStretch()
    cancel, start = QPushButton("Cancel"), QPushButton("Download and repair")
    buttons.addWidget(cancel)
    buttons.addWidget(start)
    box.addLayout(buttons)
    cancel.clicked.connect(dialog.reject)
    cancel.setDefault(True)
    stopped = threading.Event()
    updates = queue.SimpleQueue()
    timer = QTimer(dialog)

    def progress(text: str, percent: int) -> None:
        if stopped.is_set():
            raise InterruptedError()
        updates.put((text, percent))

    def work() -> None:
        try:
            for path, url, count, digest in files:
                setup.download(url, path, count, digest, progress=progress)
            progress("Checking the repaired files…", -1)
            remaining = bad_files(repair=True)
            if remaining:
                updates.put(("Close other copies and try again. Still missing or damaged: "
                             + ", ".join(remaining), -2))
                return
        except (Exception, SystemExit):
            updates.put(("Repair stopped. Check your internet, free space and folder access, then try again.", -2))
            return
        updates.put(("Ready", 101))

    def poll() -> None:
        while not updates.empty():
            message, percent = updates.get()
            status.setText(message)
            if percent == 101:
                timer.stop()
                dialog.accept()
                return
            bar.setRange(0, 0 if percent == -1 else 100)
            bar.setValue(max(percent, 0))
            if percent == -2:
                timer.stop()
                start.setText("Retry")
                start.setEnabled(True)

    def begin() -> None:
        start.setEnabled(False)
        status.setText("Preparing the download…")
        bar.setRange(0, 0)
        timer.start(80)
        threading.Thread(target=work, daemon=True).start()

    timer.timeout.connect(poll)
    start.clicked.connect(begin)
    # After an update: this version works, but it waits for the person now. So the old one must not come back yet.
    from voicecaptions import updater
    QTimer.singleShot(1000, dialog, lambda: updater.mark_started(ROOT, asking=True))
    try:
        return dialog.exec() == QDialog.DialogCode.Accepted
    finally:
        timer.stop()
        stopped.set()


def restore_app() -> int:
    if len(str(ROOT)) > 190:  # Windows opens no DLL with a path of more than about 250 letters
        show_error(f"The path of this folder is too long for Windows ({len(str(ROOT))} letters).\n\n"
                   "Move the whole folder to a place with a shorter path, for example your Desktop. "
                   "Then open Voice Captions again.")
        return 1
    show_error("Voice Captions is missing or cannot open some program files.\n\n"
               "Close other copies. Unzip the full VoiceCaptions.zip again, then open Voice Captions.")
    return 1


def main() -> int:
    sys.path[:0] = [str(ROOT / "libs"), str(ROOT)]
    try:
        # First of all: while an update is not finished, the other files can be from two versions.
        from voicecaptions import updater
        if updater.repair(ROOT, show_error):
            return 0
    except ImportError:
        return restore_app()
    if Path(sys.executable).name.lower().startswith("python"):
        # Its own button in the taskbar, not one shared with other Python programs.
        # The exe must not do this: its button would no longer belong to its shortcut.
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("VoiceCaptions")
    try:
        import setup
        if not (ROOT / "libs/PySide6/plugins/platforms/qwindows.dll").is_file():
            return restore_app()
        bad = bad_files(repair=True)
        if bad:
            files = setup.repair_files(bad)
            if not files:
                return restore_app()
            from PySide6.QtWidgets import QApplication
            application = QApplication.instance() or QApplication([])
            application.setApplicationName("Voice Captions")
            if not repair_dialog(files):
                return 0
        from voicecaptions.app import main as run
        return run(ROOT)
    except ImportError:
        return restore_app()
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
