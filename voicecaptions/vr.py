"""Captions inside SteamVR, without XSOverlay: what the panel shows, and the process that shows it.

The panel itself is in vr_process.py. SteamVR ends every program that is connected to it when it closes,
so only that process connects. This side starts it again, and it then waits for SteamVR.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from .events import MISSED, UNCLEAR, Caption, SoundEvent
from .settings import Settings
from .words import tr

log = logging.getLogger("voicecaptions.vr")

LINES = 4               # more do not fit
QUIET = 15.0            # seconds after the last news: then the panel hides, so that it is not in the way
WORKS_AGAIN = 5.0
AGAIN = 6.0             # seconds until the process starts again. SteamVR needs a moment to close
SEND_EVERY = 0.08
PIN_AFTER = 5           # seconds to look at the right place
LOOK = "Look at the place where you want the captions."    # while the panel gets its place in the room
TEST = [["This is how captions look here.", "done"], ["Words that can still change are dim.", "live"]]


class VrPanel:
    """All methods return at once. A slow or broken SteamVR never holds up the captions."""

    _CODE = ("import sys; sys.path[:0] = sys.argv[1:3]; from voicecaptions import vr_process; "
             "vr_process.main(sys.argv[3])")

    def __init__(self, root: Path, settings: Settings, on_status: Callable[[str, str], None]) -> None:
        self._command = [sys.executable, "-I", "-c", self._CODE, str(root / "libs"), str(root),
                         str(root / "libs" / "openvr_api.dll")]
        self._on_status = on_status
        self.showing = False                # it is in VR now, so XSOverlay has nothing to do
        self._changed = threading.Condition()
        self._lines: dict[object, list] = {}    # by the id of the caption, in the order in which people spoke
        self._until = 0.0                   # when it hides
        self._trouble = False
        self._look = self._place(settings)
        self._matrix: list | None = None    # the place in the room. The process forgets it when it ends
        self._pin = False
        self._sent: dict = {}
        self._process: subprocess.Popen | None = None
        self._running = True
        self._thread = threading.Thread(target=self._run, name="vr", daemon=True)
        self._thread.start()

    @staticmethod
    def _place(s: Settings) -> dict:
        return {"place": s.vr_place, "width": 0.9 * s.vr_size / 100, "distance": s.vr_distance / 100,
                "drop": 0.35 - s.vr_height / 100, "alpha": s.vr_opacity / 100}

    # What it shows

    def set(self, settings: Settings) -> None:
        with self._changed:
            self._look = self._place(settings)
            self._changed.notify()

    def caption(self, caption: Caption) -> None:
        with self._changed:
            if not caption.text.strip():
                self._lines.pop(caption.id, None)
            else:
                kind = "done" if caption.final else "live"
                text = caption.text
                if caption.final:
                    for note in (MISSED, UNCLEAR):
                        if note in text:
                            text = text.replace(note, tr(note))
                if caption.called:
                    text, kind = "★  " + text, "called" if caption.final else "called live"
                lines = [[text, kind]]
                if caption.second:
                    second = "second" if caption.final else "second live"
                    lines.append([caption.second, "called second" if caption.called else second])
                if caption.id not in self._lines and any(isinstance(key, int) and key > caption.id for key in self._lines):
                    return                  # a second language that comes for a line that went long ago
                self._add(caption.id, lines)
            self._changed.notify()

    def sound(self, event: SoundEvent) -> None:
        with self._changed:
            self._lines.pop(("sound", event.key), None)      # a long laugh must not push the words away
            self._add(("sound", event.key), [[f"{event.emoji} {tr(event.label)}", "sound"]])
            self._changed.notify()

    def _add(self, key: object, lines: list) -> None:
        self._lines[key] = lines
        while len(self._lines) > LINES:
            del self._lines[next(iter(self._lines))]
        self._until = time.monotonic() + QUIET

    def trouble(self, stopped: bool) -> None:
        with self._changed:
            self._trouble = stopped
            if not stopped:
                self._lines = {"trouble": [[tr("Captions work again."), "done"]]}
                self._until = time.monotonic() + WORKS_AGAIN
            self._changed.notify()

    def no_trouble(self) -> None:
        """The person does not want captions now, so nothing tries again."""
        with self._changed:
            self._trouble = False
            self._changed.notify()

    def forget(self) -> None:
        with self._changed:
            self._lines.clear()
            self._changed.notify()

    def test(self) -> None:
        with self._changed:
            self._lines = {"test": [[tr(text), kind] for text, kind in TEST]}
            self._until = time.monotonic() + QUIET
            self._changed.notify()

    def pin(self) -> None:
        """In five seconds it stays where the person looks."""
        if not self.showing:                    # else it would stay where the headset lies
            self._on_status("notice", "Start SteamVR and put on your headset. Then press the button to pin it.")
            return
        with self._changed:
            self._pin = True
            if not self._lines:
                self._lines = {"test": [[tr(text), kind] for text, kind in TEST]}    # else nobody sees where it is
            self._until = time.monotonic() + PIN_AFTER + QUIET
            self._changed.notify()

    def _wanted(self, now: float) -> dict:
        """Called with the lock held."""
        if now >= self._until:
            self._lines.clear()
        lines = [line for entry in self._lines.values() for line in entry]
        if self._trouble:
            lines.append([tr("Captions stopped. Trying again."), "trouble"])
        return self._look | {"matrix": self._matrix, "lines": lines, "look": tr(LOOK)}

    # The process

    def stop(self) -> None:
        with self._changed:
            self._running = False
            self._changed.notify()
        self.showing = False
        self._thread.join(1.0)
        process = self._process
        if process is not None:
            try:
                if self._thread.is_alive():
                    process.kill()          # it does not read any more, so writing hangs
                else:
                    process.stdin.close()   # this ends it
                process.wait(2.0)
            except (OSError, subprocess.TimeoutExpired):
                process.kill()

    def _run(self) -> None:
        start_at = 0.0
        while True:
            with self._changed:
                if not self._running:
                    return
                now = time.monotonic()
                wanted = self._wanted(now)
                process = self._process
                if process is not None and process.poll() is not None:
                    self._process = process = None
                    self.showing = False
                    start_at = now + AGAIN
                order = {name: value for name, value in wanted.items()
                         if name not in self._sent or self._sent[name] != value}
                if process is not None and self._pin:
                    self._pin = False
                    order["pin"] = PIN_AFTER
                if process is not None and not order or process is None and now < start_at:
                    self._changed.wait(0.5)
                    continue
            try:
                if process is None:
                    self._start()
                    continue
                process.stdin.write(json.dumps(order).encode() + b"\n")
                process.stdin.flush()
                self._sent |= wanted
            except OSError as error:
                if process is None:
                    log.warning("the VR panel could not start: %s", error)
                    self._on_status("error", "The VR panel could not start.")
                start_at = time.monotonic() + AGAIN
            time.sleep(SEND_EVERY)

    def _start(self) -> None:
        self._sent = {}
        process = subprocess.Popen(self._command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        self._process = process
        threading.Thread(target=self._read, args=(process,), name="vr-news", daemon=True).start()

    def _read(self, process: subprocess.Popen) -> None:
        for line in process.stdout:
            try:
                news = json.loads(line)
                state, text = news["state"], news.get("text", "")
            except (ValueError, KeyError, TypeError):
                continue
            if not self._running:
                return
            if state == "pinned":
                with self._changed:
                    self._matrix = self._sent["matrix"] = news["matrix"]
                continue
            if state == "notice":
                self._on_status("notice", text)
                continue
            self.showing = state == "ok"
            if state == "closed":
                log.info("SteamVR was closed")
                state, text = "waiting", ""
            elif state == "error":
                log.warning("the VR panel does not work: %s", text)
            self._on_status(state, text)
