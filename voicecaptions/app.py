"""Connects the parts: sound in, captions and sound labels out."""

from __future__ import annotations

import copy
import ctypes
import hashlib
import logging
import logging.handlers
import re
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import partial
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication, QMessageBox
import onnxruntime  # after PySide6, which brings the Visual C++ files that it needs

from . import __version__, pc
from .audio import AudioCapture, list_sources
from .events import Caption, Reply, SoundEvent
from .languages import CAPTION_LANGUAGES
from .settings import Settings
from .sounds import CATEGORIES, SoundDetector
from .speech import LANGUAGES, MISSED, UNCLEAR, UNSURE, SpeechEngine, SpeechPipeline
from .translation import Translator, public_translation, same_language
from .ui import CaptionWindow
from .updater import Updater, UpdateStatus, mark_started
from .vrchat import VRChatChatbox, compose, is_listening
from .xsoverlay import XSOverlayNotifier

log = logging.getLogger("voicecaptions.app")

LEVEL_EVERY = 1 / 15  # seconds between updates of the sound level meter

NOT_SENT = (
    "VRChat did not get your message. Open VRChat, then turn on OSC there: "
    "Action Menu, Options, OSC, Enabled."
)
WARN_AGAIN = 300.0  # seconds before the same warning about captions may come again
WORDS_NOT_SENT = (
    "VRChat does not get your captions. Open VRChat, then turn on OSC there: "
    "Action Menu, Options, OSC, Enabled."
)
NOT_SAVED = "Your settings cannot be saved in this folder. Move the whole folder to another place."
NOT_UPDATED = "The update could not start. Your version did not change. Please open Voice Captions again."

REPLY_SECONDS = 7.0   # a typed reply waits this long for its translation, then the person's own words are sent

LOOK_AFTER = 10_000     # milliseconds after the start: look for a new version, when the busy start is over
LOOK_AGAIN = 20 * 3600  # seconds between two looks: once a day, also when the PC starts a bit earlier than yesterday
STARTED_AFTER = 3000    # milliseconds with an open window: then this version works


class Bridge(QObject):
    """Carries events from the worker threads to the window's thread."""

    caption = Signal(object)
    sound = Signal(object)
    status = Signal(str, str, str)
    level = Signal(float)
    talking = Signal(bool)
    reply = Signal(object)
    update = Signal(object)


class _Typed:
    """Words that the person typed and that did not leave yet. No repr: they must never reach the log."""

    def __init__(self, id: int, text: str, language: str, second: str) -> None:
        self.id, self.text = id, text
        self.language, self.second = language, second  # codes, "" = no translation
        self.answers: dict[str, str | None] = {}       # code: translation, None when it did not work
        self.timer: threading.Timer | None = None
        self.messages: list[str] = []
        self.main = ""                                 # the translation, "" when the person's own words are sent
        self.news: Reply | None = None                 # set when it is decided what to send


class Controller:
    """Owns every worker. Slow starts and stops run one at a time on their own
    thread, so the window never freezes and two changes can never overlap."""

    def __init__(self, root: Path, settings: Settings, bridge: Bridge) -> None:
        self.root = root
        self.bridge = bridge
        self.settings = copy.deepcopy(settings)
        self.paused = False
        self._jobs = ThreadPoolExecutor(max_workers=1, thread_name_prefix="controller")
        self._closing = False

        self._capture: AudioCapture | None = None
        self._engine: SpeechEngine | None = None
        self._pipeline: SpeechPipeline | None = None
        self._translator: Translator | None = None
        self._translation_id = 0
        self._translation_status = ("off", "")
        self._sharing_id = 0
        self._detector: SoundDetector | None = None
        self._chatbox: VRChatChatbox | None = None
        self._xsoverlay: XSOverlayNotifier | None = None

        # Typed replies come from the window, their answers from the translator and the time limit from a
        # timer. While this lock is held, nothing waits, no signal is sent and the translator is not called.
        self._reply_lock = threading.Lock()
        self._replies: deque[_Typed] = deque()  # in the order in which they were typed
        self._handed: deque[_Typed] = deque(maxlen=100)  # the last ones that the chatbox got. It can still hold them
        self._chatbox_jobs = 0                  # starts of the chatbox that are not finished

        self._warn_at = 0.0  # earliest moment for the next WORDS_NOT_SENT
        self._level_time = 0.0
        self._level_peak = 0.0

    # Starting, changing and stopping

    def start(self) -> None:
        self._chatbox_jobs += 1
        self._run(self._start_chatbox)
        self._run(self._start_xsoverlay)
        self._run(self._start_sounds)
        self._run(self._start_speech)
        self._run(self._start_audio)
        if self.settings.needs_translator():
            self._restart_translator()

    def apply(self, settings: Settings) -> None:
        """Use new settings, restarting only the parts that changed."""
        old, new = self.settings, copy.deepcopy(settings)
        if (old.vrchat, old.vrchat_captions, old.vrchat_host, old.vrchat_port, old.xs_captions,
            old.caption_language, old.source) != (new.vrchat, new.vrchat_captions, new.vrchat_host, new.vrchat_port,
                                       new.xs_captions, new.caption_language, new.source):
            self._sharing_id += 1  # a delayed translation must not outlive permission to share
        new_chatbox = (new.vrchat, new.vrchat_host, new.vrchat_port) != (old.vrchat, old.vrchat_host, old.vrchat_port)
        dropped: list[_Typed] = []
        with self._reply_lock:
            self.settings = new
            if new_chatbox:
                self._chatbox_jobs += 1
            if not new.vrchat:  # off means off: also for the words that still wait
                waiting = self._chatbox.close() if self._chatbox else []
                for reply, unsent in zip(reversed(self._handed), reversed(waiting)):
                    dropped.insert(0, reply)
                    if unsent < len(reply.messages):  # others already read the start of it
                        reply.news = replace(reply.news, delivered=False, unsent=unsent)
                    else:
                        reply.news = Reply(reply.id, reply.text, reply.text, delivered=False)
                for reply in self._replies:
                    dropped.append(reply)
                    reply.news = Reply(reply.id, reply.text, reply.text, delivered=False)
                self._replies.clear()
        for reply in dropped:
            if reply.timer:
                reply.timer.cancel()
            # Not from here: this news would overtake older news that is on its way from another thread.
            self._jobs.submit(self.bridge.reply.emit, reply.news)
        needed = new.needs_translator()
        if needed != old.needs_translator() or (needed and new.safe_graphics != old.safe_graphics):
            self._restart_translator()
        elif needed and (new.caption_language, new.replies_translated(), new.reply_language) != (
            old.caption_language, old.replies_translated(), old.reply_language
        ):
            # The same translator goes on, but the window tells its state for each language again.
            self.bridge.status.emit("translation", *self._translation_status)
        if (new.vrchat_captions, new.vrchat_sounds) != (old.vrchat_captions, old.vrchat_sounds):
            self._warn_at = 0.0
        changed_input = old.caption_language != new.caption_language or old.source != new.source
        if self._xsoverlay and old.xs_captions and (not new.xs_captions or changed_input):
            self._xsoverlay.forget_captions()
        if new_chatbox:
            if self._chatbox:
                self._chatbox.forget_captions()
            self._run(self._start_chatbox)
        elif ((old.vrchat_captions and not new.vrchat_captions) or (old.vrchat_sounds and not new.vrchat_sounds)
              or (old.vrchat_captions and changed_input)):
            chatbox = self._chatbox
            if chatbox is not None:
                chatbox.forget_captions()  # off means off: also for the words that still wait
        if (new.xs_sounds or new.xs_captions) != (old.xs_sounds or old.xs_captions):
            self._run(self._start_xsoverlay)
        if new.sounds != old.sounds:
            self._run(self._start_sounds)
        elif new.sounds_off != old.sounds_off:
            self._run(self._update_sounds)
        if (new.model, new.safe_graphics) != (old.model, old.safe_graphics):
            self._run(self._start_speech)
        elif (new.language, new.live) != (old.language, old.live):
            self._run(self._update_speech)
        if new.source != old.source:
            self._run(self._start_audio)

    def stop(self) -> None:
        with self._reply_lock:
            self._closing = True
            for reply in self._replies:  # the last moment for words that still wait
                if reply.news is None:
                    self._decide(reply)
        self._send_replies()
        if self._chatbox:
            self._chatbox.forget_captions()
        if self._xsoverlay:
            self._xsoverlay.forget_captions()
        self._jobs.submit(self._stop_all)
        self._jobs.shutdown(wait=True)

    def _run(self, job) -> None:
        if self._closing:
            return

        def guarded() -> None:
            if self._closing:
                return
            try:
                job()
            except Exception:
                log.exception("%s failed", job.__name__)
                part, message = {
                    self._start_audio: ("audio", "Cannot listen to the sound."),
                    self._start_speech: ("speech", "The speech AI could not start."),
                    self._start_sounds: ("sounds", "Sound labels could not start."),
                }.get(job, ("outputs", "VRChat or XSOverlay could not be connected."))
                self.bridge.status.emit(part, "error", message + " Close the program and open it again.")

        self._jobs.submit(guarded)

    def _stop_all(self) -> None:
        for name in ("_capture", "_pipeline", "_engine", "_translator", "_detector", "_chatbox", "_xsoverlay"):
            self._stop_part(name)

    def _stop_part(self, name: str) -> None:
        part = getattr(self, name)
        setattr(self, name, None)
        if part is not None:
            try:
                part.stop()
            except Exception:
                log.exception("stopping %s failed", name)

    def _start_chatbox(self) -> None:
        try:
            self._stop_part("_chatbox")
            s = self.settings
            if s.vrchat:
                self._chatbox = VRChatChatbox(s.vrchat_host, s.vrchat_port)
        finally:
            with self._reply_lock:
                self._chatbox_jobs -= 1
            self._send_replies()  # those that were typed in the meantime

    def _start_xsoverlay(self) -> None:
        self._stop_part("_xsoverlay")
        s = self.settings
        if s.xs_sounds or s.xs_captions:
            self._xsoverlay = XSOverlayNotifier(self._status_from("xsoverlay"))

    def _start_sounds(self) -> None:
        self._stop_part("_detector")
        if self.settings.sounds:
            self._detector = SoundDetector(
                self.root / "models", self._on_sound, self.settings.sounds_off
            )

    def _update_sounds(self) -> None:
        if self._detector is not None:
            self._detector.disabled = set(self.settings.sounds_off)

    def _start_speech(self) -> None:
        self._stop_part("_pipeline")
        self._stop_part("_engine")
        s = self.settings
        self._engine = SpeechEngine(
            self.root, s.model, self._on_speech_status, s.safe_graphics,
            lambda message: self.bridge.status.emit("notice", "error", message),
        )
        self._pipeline = SpeechPipeline(
            self._engine, self.root / "models" / "silero_vad.onnx",
            self._on_caption, self.bridge.talking.emit, s.language, s.live,
        )
        # Last: without a pipeline the engine must not run, or its "ok" would hide the error.
        self._engine.start()

    def _update_speech(self) -> None:
        if self._pipeline is not None:
            self._pipeline.language = self.settings.language
            self._pipeline.live = self.settings.live

    def repair_translation(self) -> None:
        if self.settings.needs_translator():
            self._restart_translator(download=True)

    def _restart_translator(self, download: bool = False) -> None:
        self._translation_id += 1  # no more news from the old one
        self._translation_status = ("checking", "")
        self._run(lambda: self._start_translator(download))

    def _start_translator(self, download: bool = False) -> None:
        self._stop_part("_translator")
        settings, number = self.settings, self._translation_id

        def status(state: str, message: str) -> None:
            if not self._closing and number == self._translation_id:
                self._translation_status = (state, message)
                self.bridge.status.emit("translation", state, message)

        if not settings.needs_translator():
            status("off", "")
            return
        try:
            self._translator = Translator(self.root, status, settings.safe_graphics)
            self._translator.start(download)
        except Exception:
            self._translator = None
            status("error", "The translator could not start.")

    def _start_audio(self) -> None:
        self._stop_part("_capture")
        self._capture = AudioCapture(
            self.settings.source, self._on_block, self._status_from("audio")
        )
        self._capture.start()

    def _status_from(self, part: str):
        return lambda state, message: self.bridge.status.emit(part, state, message)

    def _on_speech_status(self, state: str, message: str) -> None:
        self.bridge.status.emit("speech", state, message)
        engine = self._engine
        if state != "waiting" and engine is not None:
            self.bridge.status.emit("engine", state, engine.summary)

    # Sound in (audio thread)

    def _on_block(self, block: np.ndarray) -> None:
        if self.paused:
            # Silence keeps the timing right and lets a started sentence finish.
            block = np.zeros_like(block)
        pipeline, detector = self._pipeline, self._detector
        if pipeline is not None:
            pipeline.feed(block)
        if detector is not None:
            detector.feed(block)

        self._level_peak = max(self._level_peak, float(np.sqrt(np.mean(block * block))))
        now = time.monotonic()
        if now - self._level_time >= LEVEL_EVERY:
            # Loudness in decibels, -60 dB (nothing) to -10 dB (loud), as 0..1.
            decibels = 20 * np.log10(max(self._level_peak, 1e-6))
            self.bridge.level.emit(float(np.clip((decibels + 60) / 50, 0.0, 1.0)))
            self._level_time = now
            self._level_peak = 0.0

    # Results out (worker threads)

    def _on_caption(self, caption: Caption) -> None:
        settings, translator = self.settings, self._translator
        if not caption.final or settings.caption_language == "en":
            self._deliver(caption)
            return
        text = caption.text.replace(MISSED, "").replace(UNCLEAR, "").strip().removesuffix(UNSURE)
        if not text or translator is None:
            self._deliver(caption, share_vr=False)
            return

        started = time.monotonic()
        sharing = self._sharing_id
        # Make a final English line available immediately while we wait, without sending it twice.
        if settings.live:
            self.bridge.caption.emit(replace(caption, final=False))

        def done(result: str | None) -> None:
            if self._closing:
                return
            if settings.caption_language != self.settings.caption_language or translator is not self._translator:
                result = None
            final = caption.text.replace(text, result, 1) if result else caption.text
            # Keep the extra original sentence for the local reader. In public retain only
            # the literal strong words next to their translation, never the entire English copy.
            public = public_translation(text, result) if result else None
            self._deliver(replace(caption, text=final, delay=caption.delay + time.monotonic() - started),
                          share_vr=bool(result), sharing=sharing,
                          public=caption.text.replace(text, public, 1) if public else None)

        if not translator.submit(text, settings.caption_language, done, "caption"):
            done(None)

    def _deliver(self, caption: Caption, *, share_vr: bool = True, sharing: int | None = None,
                 public: str | None = None) -> None:
        self.bridge.caption.emit(caption)
        # The two private status notes stay out of both outputs.
        text = caption.text.replace(MISSED, "").replace(UNCLEAR, "").strip()
        if self._closing or not caption.final or not text or (sharing is not None and sharing != self._sharing_id):
            return
        chatbox, xsoverlay, s = self._chatbox, self._xsoverlay, self.settings
        if share_vr and chatbox is not None and s.vrchat and s.vrchat_captions:
            message = public.replace(MISSED, "").replace(UNCLEAR, "").strip() if public else text
            chatbox.caption(message)
            self._check_vrchat()
        if xsoverlay is not None and s.xs_captions:
            xsoverlay.caption(caption.language or "Someone", text)

    def _on_sound(self, event: SoundEvent) -> None:
        self.bridge.sound.emit(event)
        chatbox, xsoverlay, s = self._chatbox, self._xsoverlay, self.settings
        text = f"{event.emoji} {event.label}"
        if chatbox is not None and s.vrchat and s.vrchat_sounds:
            chatbox.caption(text)
            self._check_vrchat()
        if xsoverlay is not None and s.xs_sounds:
            xsoverlay.notify(text, "", 2.0)

    def _check_vrchat(self) -> None:
        """Tell the person when VRChat does not get the captions, but not at every sentence."""
        now = time.monotonic()
        if is_listening(self.settings.vrchat_host, self.settings.vrchat_port):
            self._warn_at = 0.0
        elif now >= self._warn_at:
            self._warn_at = now + WARN_AGAIN
            self.bridge.status.emit("notice", "error", WORDS_NOT_SENT)

    # From the window

    def say(self, id: int, text: str) -> None:
        """Send typed words, translated when the person wants that. Returns at once, bridge.reply tells the rest."""
        s = self.settings
        if not s.vrchat:
            self.bridge.reply.emit(Reply(id, text, text, delivered=False))
            return
        language = s.reply_language if s.replies_translated() else ""
        second = s.reply_second_language if language and s.reply_second else ""
        reply = _Typed(id, text, language, second if second != language else "")
        if language:
            self.bridge.reply.emit(Reply(id, text))  # first: another thread can have the next news at any moment
        with self._reply_lock:
            self._replies.append(reply)
            if not language:
                self._decide(reply)
        if not language:
            self._send_replies()
            return
        reply.timer = threading.Timer(REPLY_SECONDS, self._time_is_over, (reply,))
        reply.timer.daemon = True
        reply.timer.start()
        translator = self._translator
        for code in filter(None, (reply.language, reply.second)):
            if reply.news is not None:
                break  # it already failed
            answer = partial(self._on_answer, reply, code)
            if translator is None or not translator.submit(text, code, answer, "reply"):
                answer(None)

    def _on_answer(self, reply: _Typed, code: str, text: str | None) -> None:
        """One translation of a reply is there, or did not work (any thread)."""
        if text and same_language(reply.text, text, code == reply.second):
            text = reply.text
        with self._reply_lock:
            if reply.news is not None:
                return  # too late
            answers = reply.answers
            answers[code] = text
            if reply.language not in answers:
                return
            if answers[reply.language] and reply.second and reply.second not in answers:
                return  # it still comes. When the first language failed, nobody needs it
            self._decide(reply)
        self._send_replies()

    def _time_is_over(self, reply: _Typed) -> None:
        with self._reply_lock:
            if reply.news is not None:
                return
            self._decide(reply)
        self._send_replies()

    def _decide(self, reply: _Typed) -> None:
        """Choose the words for VRChat from the answers that are there. Called once, with the lock held."""
        if reply.timer:
            reply.timer.cancel()
        main, second = (reply.answers.get(code) or "" for code in (reply.language, reply.second))
        failed = bool(reply.language) and not main
        if failed or second.casefold() == main.casefold():
            second = ""
        if main != reply.text:
            reply.main = main
        reply.messages = compose(main or reply.text, second)
        reply.news = Reply(
            reply.id, reply.text, "\n".join(reply.messages) if reply.main or second else reply.text,
            CAPTION_LANGUAGES[reply.language] if reply.main else "", failed,
            second_failed=bool(reply.second) and not failed and not reply.answers.get(reply.second),
            parts=len(reply.messages) or 1,
        )

    def _send_replies(self) -> None:
        """Send the replies that are decided, but never one before an older one."""
        while True:
            with self._reply_lock:
                chatbox = self._chatbox
                if not self._replies or self._replies[0].news is None:
                    return
                if self._chatbox_jobs and not (self._closing and chatbox):
                    return  # _start_chatbox calls again
                reply = self._replies.popleft()
                if chatbox is not None:
                    chatbox.say(reply.messages)
                    self._handed.append(reply)
            self._tell(reply, chatbox is not None and bool(reply.messages))

    def _tell(self, reply: _Typed, sent: bool) -> None:
        if self._closing:
            return
        s, heard = self.settings, False
        if sent:
            heard = is_listening(s.vrchat_host, s.vrchat_port)
            self._warn_at = 0.0 if heard else time.monotonic() + WARN_AGAIN
            self.bridge.status.emit("notice", "ok" if heard else "error", "" if heard else NOT_SENT)
        news = replace(reply.news, delivered=heard)
        self._tell_window(reply, news)

        translator = self._translator
        if not (sent and reply.main) or translator is None or s.caption_language == reply.language:
            return

        def done(meaning: str | None) -> None:
            if meaning and not self._closing:
                self._tell_window(reply, replace(news, meaning=meaning))

        translator.submit(reply.main, s.caption_language, done, "check")

    def _tell_window(self, reply: _Typed, news: Reply) -> None:
        """The last news must be the right one, also when VRChat is turned off at this moment (see apply)."""
        if reply.news.delivered:
            self.bridge.reply.emit(news)
            if not reply.news.delivered:
                self.bridge.reply.emit(reply.news)

    def typing(self, on: bool) -> None:
        if self._chatbox is not None:
            self._chatbox.typing(on)

    def set_paused(self, paused: bool) -> None:
        self.paused = paused


class _PrivateFormatter(logging.Formatter):
    """Leaves out the folder of the person, because its name is often a real name and testers send the log."""

    def format(self, record: logging.LogRecord) -> str:
        # Python writes some paths with double backslashes.
        home = re.escape(str(Path.home())).replace(r"\\", r"\\{1,2}")
        return re.sub(home, "%USERPROFILE%", super().format(record), flags=re.IGNORECASE)


def set_up_log(root: Path) -> None:
    """Problems and what this PC has go to log.txt. What people say is never written down."""
    try:
        handler = logging.handlers.RotatingFileHandler(
            root / "log.txt", maxBytes=500_000, backupCount=1, encoding="utf-8"
        )
    except OSError:  # read-only, or open in another program: captions work without it
        handler = logging.NullHandler()
    handler.setFormatter(_PrivateFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logger = logging.getLogger("voicecaptions")
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    threading.excepthook = lambda a: log.error(
        "a worker stopped", exc_info=(a.exc_type, a.exc_value, a.exc_traceback)
    )


def is_only_copy(root: Path) -> bool:
    """False when Voice Captions is already open from this folder.

    Windows frees the name when the program ends, also after a crash, so it can never stay behind.
    """
    name = "VoiceCaptions-" + hashlib.sha256(str(root).lower().encode()).hexdigest()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW(None, False, name)  # kept open until the program ends
    return ctypes.get_last_error() not in (183, 5)  # it exists, or it belongs to a copy run as administrator


def update_check_due(settings: Settings, now: float) -> bool:
    """Once a day, and at each start while a new version waits (see main). A last look in the future means that the
    clock of the PC was changed."""
    return settings.check_updates and not 0 <= now - settings.update_checked < LOOK_AGAIN


def main(root: Path) -> int:
    app = QApplication.instance() or QApplication([])
    app.setApplicationName("Voice Captions")

    if not is_only_copy(root):
        QMessageBox.information(None, "Voice Captions", "Voice Captions is already open.")
        return 0

    set_up_log(root)
    log.info("started: %s", pc.describe().replace("\n", " | "))
    onnxruntime.disable_telemetry_events()
    settings_path = root / "settings.json"
    settings = Settings.load(settings_path)
    if not settings_path.exists():
        settings.model = pc.suggested_model()

    bridge = Bridge()
    controller = Controller(root, settings, bridge)
    window = CaptionWindow(settings, LANGUAGES, CATEGORIES, list_sources)
    updater = Updater(root, __version__, bridge.update.emit)

    bridge.caption.connect(window.show_caption)
    bridge.sound.connect(window.show_sound)
    bridge.status.connect(window.set_status)
    bridge.level.connect(window.set_level)
    bridge.talking.connect(window.set_talking)
    bridge.reply.connect(window.show_reply_news)
    bridge.update.connect(window.show_update)

    def save(changed: Settings) -> None:
        try:
            changed.save(settings_path)
        except OSError:
            log.exception("could not save the settings")
            bridge.status.emit("notice", "error", NOT_SAVED)

    def remember(status: UpdateStatus) -> None:
        """The program forgets a found version when it closes, so the next start looks again."""
        settings = window.settings
        if (status.state in ("available", "ready") and status.version != settings.ignored_update
                and settings.update_checked):
            settings.update_checked = 0
            save(settings)

    bridge.update.connect(remember)

    def changed(new: Settings) -> None:
        controller.apply(new)
        save(new)

    window.settings_changed.connect(changed)
    window.repair_requested.connect(controller.repair_translation)
    window.say.connect(controller.say)
    window.typing.connect(controller.typing)
    window.paused.connect(controller.set_paused)

    started = QTimer(window, interval=STARTED_AFTER, singleShot=True)
    started.timeout.connect(lambda: mark_started(root))

    def closing() -> None:
        save(window.settings)
        if started.isActive():  # closed at once, but the window was there: after an update this version is good too
            started.stop()
            mark_started(root)

    window.closing.connect(closing)

    def look_for_update() -> None:
        now = time.time()
        if update_check_due(window.settings, now):
            # In the window's thread and in its own settings, so that no change of the person gets lost.
            window.settings.update_checked = int(now)
            save(window.settings)
            updater.check()

    restart = False

    def restart_now() -> None:
        nonlocal restart
        restart = True
        window.close()  # the normal end of the program: the settings are saved, every part stops

    window.update_check.connect(lambda: updater.check(asked=True))
    window.update_wanted.connect(updater.download)
    window.update_cancelled.connect(updater.cancel)
    window.restart_wanted.connect(restart_now)

    window.set_status("pc", "waiting", pc.describe())   # the speech AI adds its own line later
    window.show()
    save(settings)  # now, so that a folder that cannot be written is noticed at the start
    controller.start()
    started.start()
    QTimer.singleShot(LOOK_AFTER, window, look_for_update)
    code = app.exec()
    controller.stop()
    if not restart:
        updater.stop()
    elif not updater.launch():
        QMessageBox.warning(None, "Voice Captions", NOT_UPDATED)
    return code
