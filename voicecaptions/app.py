"""Connects the parts: sound in, captions and sound labels out."""

from __future__ import annotations

import copy
import ctypes
import hashlib
import logging
import logging.handlers
import re
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import NamedTuple

import numpy as np
from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QMessageBox
import onnxruntime  # after PySide6, which brings the Visual C++ files that it needs

from . import __version__, ai_voice, engines, found_voice, pc, problem_log, translation_files, words as program_words
from .audio import AudioCapture, list_microphones, list_sources
from .events import AiVoiceState, Caption, FoundVoice, FoundVoices, Reply, SoundEvent, Spoken, VoiceState
from .languages import CAPTION_LANGUAGES, LIVE_CHAT, WINDOWS_LANGUAGES, code_of, ready_phrase
from .live import LiveTranslation, SureWords
from .mic import Microphone
from .my_words import MyWords
from .problem_log import ProblemLog
from .settings import Settings
from .sounds import CATEGORIES, SoundDetector
from .speech import LANGUAGES, MISSED, UNCLEAR, UNSURE, SpeechEngine, SpeechPipeline
from .translation import Translator, public_translation, same_language, without_source, wordless
from .ui import CaptionWindow
from .updater import Updater, UpdateStatus, mark_started
from .vrchat import VRChatChatbox, compose, is_listening
from .voice import TypedVoice
from .vr import VrPanel
from .words import tr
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

# VRChat and XSOverlay cannot change a text later, so they wait a moment for the second caption language: at most this
# many seconds after the first one. The window does not wait.
SECOND_SECONDS = {"vrchat": 2.0, "xsoverlay": 0.5}
LIVE_CHAT_WORDS = 3    # VRChat gets no shorter start of a sentence
TROUBLE_AFTER = 5.0    # seconds without captions, then XSOverlay says it: a deaf person cannot know that people talk
TROUBLE_AGAIN = 180.0  # seconds before it may say so again
SECOND_IS_SLOW = 1.0  # and not at all while the middle of the last answers in that language took longer than this
START_SECONDS = 15.0  # the same for a reply that the translator is started for
STARTING = ("checking", "waiting")  # states of the translator before it is ready
REPLY_SECONDS = 7.0   # a typed reply waits this long for its translation, then the person's own words are sent
TIMES_EVERY = 10.0    # seconds between two messages with the times for a problem report

LAST_WORDS = 55.0         # seconds after the microphone was turned off: the AI can still be starting
WORDS_LOST = "Your last words were not sent. The speech AI was not ready."
REST_AFTER = 60_000     # milliseconds after Pause, or after the microphone was turned off: unload the AI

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
    microphone = Signal(str, str)  # see Microphone.tell
    own_level = Signal(float)
    voice_state = Signal(object)   # VoiceState
    voice_news = Signal(object)    # Spoken
    ai_voice = Signal(object)      # AiVoiceState
    found_voices = Signal(object)  # FoundVoices
    problem_log = Signal(object)   # LogNews
    spoken = Signal(str)           # a finished sentence of the person who uses this program


class _Words:
    """A text that waits for its translations. No repr: it must never reach the log."""

    def __init__(self, text: str, codes: list[str]) -> None:
        self.text, self.codes = text, codes       # the first language is the important one
        self.answers: dict[str, str | None] = {}  # code: translation, None when it did not work
        self.timers: list[threading.Timer] = []

    def complete(self) -> bool:
        return all(code in self.answers for code in self.codes)

    def wait(self, seconds: float, late, *more) -> None:
        """Call late(self, *more) after this time, from another thread."""
        timer = threading.Timer(seconds, late, (self, *more))
        timer.daemon = True
        self.timers.append(timer)
        timer.start()

    def stop_waiting(self) -> None:
        for timer in self.timers:
            timer.cancel()


class _Typed(_Words):
    """Words that the person typed and that did not leave yet."""

    def __init__(self, id: int, text: str, codes: list[str]) -> None:
        super().__init__(text, codes)
        self.id = id
        self.messages: list[str] = []
        self.main = ""                  # the translation, "" when the person's own words are sent
        self.news: Reply | None = None  # set when it is decided what to send


class _Spoken(_Words):
    """A finished line of someone else, on its way to the window, VRChat and XSOverlay."""

    def __init__(self, caption: Caption, text: str, codes: list[str], early: bool) -> None:
        super().__init__(text, codes)
        self.caption = caption
        self.early = early                   # the window shows the English words while the first language comes
        self.started = self.first_at = time.monotonic()  # first_at: when the first language was there
        self.shown: Caption | None = None    # what the window has
        self.both = False                    # VRChat gets both languages
        self.before = ""                     # the live words in the second language, until the finished ones come
        self.decided: set[str] = set()       # the outputs that do not wait for more words, see SECOND_SECONDS
        self.showing = threading.Lock()      # guards the answers. The newest state must reach the window last

    def with_notes(self, words: str) -> str:
        """These words in place of the English ones. The notes about words that were missed stay."""
        return self.caption.text.replace(self.text, words, 1)

    def bare(self, words: str) -> str:
        """For VRChat and XSOverlay, where the two private notes stay out."""
        return self.with_notes(words).replace(MISSED, "").replace(UNCLEAR, "").strip()

    def main(self) -> str:
        """The words in the first language, or the English ones when it did not work."""
        words = self.answers.get(self.codes[0]) or self.text
        # Strong words can bring the whole English line with them. Not when English has its own place.
        return without_source(self.text, words) if "en" in self.codes else words

    def second(self) -> str:
        """The words in the second language, "" without them, or when they are the same."""
        if len(self.codes) < 2:
            return ""
        words = without_source(self.text, self.answers.get(self.codes[1]) or "")
        return "" if words.casefold() == without_source(self.text, self.main()).casefold() else words

    def public(self) -> list[str]:
        """The words for VRChat: the first language, and the second one, see Settings.chats_both(). Only languages that
        worked: English is never there because of an error. In public retain only the literal strong words next to
        their translation, never the entire English copy."""
        words = [without_source(self.text, self.answers.get(code) or "") for code in self.codes]
        more = [each for place, each in enumerate(words[1:], 1)
                if each and each.casefold() not in map(str.casefold, words[:place])]
        return [*filter(None, [public_translation(self.text, self.answers.get(self.codes[0]) or "")]),
                *(more if self.both else ())]


class _Trouble:
    """Says when captions stopped for some seconds and when they work again, but not again and again."""

    def __init__(self, tell: Callable[[bool], None]) -> None:
        self._tell = tell
        self._lock = threading.Lock()  # nobody is called while it is held
        self._bad: set[str] = set()    # the parts that do not work
        self._worked: set[str] = set() # the start of the program is no trouble
        self._timer: threading.Timer | None = None
        self._told = False
        self._again = 0.0

    def news(self, part: str, works: bool) -> None:
        over = False
        with self._lock:
            if works:
                self._worked.add(part)
                self._bad.discard(part)
                if not self._bad:
                    self._cancel()
                    over, self._told = self._told, False
            elif part in self._worked:
                self._bad.add(part)
                if self._timer is None and not self._told:
                    self._start(TROUBLE_AFTER)
        if over:
            self._tell(False)

    def _late(self) -> None:
        with self._lock:
            now = time.monotonic()
            self._timer = None
            if not self._bad:
                return
            if now < self._again:
                self._start(self._again - now)
                return
            self._told, self._again = True, now + TROUBLE_AGAIN
        self._tell(True)

    def forget(self, part: str) -> None:
        with self._lock:
            self._worked.discard(part)
            self._bad.discard(part)
            if not self._bad:
                self._cancel()

    def over(self) -> None:
        """Nobody wants captions now, so there is nothing to say when they come back."""
        with self._lock:
            self._told = False

    def _start(self, seconds: float) -> None:
        self._timer = threading.Timer(seconds, self._late)
        self._timer.daemon = True
        self._timer.start()

    def _cancel(self) -> None:
        if self._timer:
            self._timer.cancel()
            self._timer = None

    def stop(self) -> None:
        with self._lock:
            self._cancel()
            self._worked.clear()
            self._bad.clear()
            self._told = False


def _middle(numbers: Iterable[float]) -> float:
    numbers = sorted(numbers)
    half = len(numbers) // 2
    return (numbers[half] + numbers[~half]) / 2


class _Needs(NamedTuple):
    """What has to run now. Everything else is unloaded."""

    hears: bool        # captions and sound labels of other people
    speaks: bool       # the microphone is on
    speech: bool       # the speech AI
    translator: bool


class Controller:
    """Owns every worker. Slow starts and stops run one at a time on their own
    thread, so the window never freezes and two changes can never overlap."""

    def __init__(self, root: Path, settings: Settings, bridge: Bridge) -> None:
        self.root = root
        self.bridge = bridge
        self.settings = copy.deepcopy(settings)
        self._my_words = MyWords(settings.corrections, settings.call_names)
        self.paused = False
        self._resting = False   # paused for so long that the AI for captions was unloaded
        self._mic_on = False
        self._warm = False      # the microphone was on a moment ago, so the speech AI stays
        self._mic_until = 0.0
        self._mic_waits = False
        self._fast = False      # the speech AI had to change to the Fast one
        self._experimental_told = False
        self._typing: set[str] = set()   # "keys", "voice"
        self._jobs = ThreadPoolExecutor(max_workers=1, thread_name_prefix="controller")
        self._closing = False

        self._capture: AudioCapture | None = None
        self._engine: SpeechEngine | None = None
        self._pipeline: SpeechPipeline | None = None
        self._translator: Translator | None = None
        self._translation_id = 0
        self._translation_status = ("off", "")
        self._detector: SoundDetector | None = None
        self._microphone: Microphone | None = None
        self._chatbox: VRChatChatbox | None = None
        self._xsoverlay: XSOverlayNotifier | None = None
        self._vr: VrPanel | None = None
        self._voice: TypedVoice | None = None
        self._voice_downloads: dict[str, threading.Event] = {}
        self._voice_search: threading.Event | None = None      # set: stop
        self._found: tuple[FoundVoice, ...] = ()
        self._said: deque[tuple[str, str]] = deque(maxlen=20)  # spoken words and their language

        # Typed replies come from the window, their answers from the translator and the time limit from a
        # timer. While this lock is held, nothing waits, no signal is sent and the translator is not called.
        self._reply_in = ""      # "Reply in Korean" was pressed, and that reply was not sent yet
        self._borrowed = False   # the translator runs only for such a reply
        self._later: deque[tuple[_Typed, str]] = deque()  # such replies, while it still starts
        self._reply_lock = threading.Lock()
        self._replies: deque[_Typed] = deque()  # in the order in which they were typed
        self._handed: deque[_Typed] = deque(maxlen=100)  # the last ones that the chatbox got. It can still hold them
        self._chatbox_jobs = 0                  # starts of the chatbox that are not finished

        # Finished captions come from the speech AI, their translations from the translator and the end of their waiting
        # from timers. While this lock is held, no signal is sent and the translator is not called. It can be taken
        # inside _reply_lock, never the other way round.
        self._spoken_lock = threading.Lock()
        # What each output did not get yet, in the order in which people spoke. A line that is not here never leaves.
        self._spoken: dict[str, list[_Spoken]] = {output: [] for output in SECOND_SECONDS}
        self._asked: list[_Spoken] = []         # lines in two languages of which one is still missing
        self._second_took: deque[float] = deque(maxlen=5)  # seconds that the second language came after the first one
        self._live_lock = threading.Lock()
        self._live: Caption | None = None       # the last words in the window of someone who still talks
        self._live_words = LiveTranslation(self._show_live, self._on_busy, without_source, share=self._chat_translated)
        self._sure_words = SureWords()          # the same for English captions
        self._safe = False                      # the speech AI had to turn on the safe graphics mode
        self._trouble = _Trouble(self._tell_trouble)

        # Numbers for a problem report, never words
        self._times_lock = threading.Lock()
        self._times: dict[str, deque[float]] = {"speech": deque(maxlen=50), "translation": deque(maxlen=50)}
        self._lines = self._lines_missing = 0   # lines in two languages, and how many of them have no second one
        self._times_told = ""
        self._times_at = 0.0                    # earliest moment for the next message
        self._times_timer: threading.Timer | None = None

        self._warn_at = 0.0  # earliest moment for the next WORDS_NOT_SENT
        self._level_time = 0.0
        self._level_peak = 0.0

    # Starting, changing and stopping

    def start(self) -> None:
        self._chatbox_jobs += 1
        self._run(self._start_chatbox)
        self._run(self._start_xsoverlay)
        self._run(self._start_vr)
        self._run(self._start_voice)
        self._run(self._look_ai_voices)
        self._run(self._look_engines)
        self._run(self._start_sounds)
        self._run(self._start_speech)
        self._run(self._start_audio)
        if self._needs().translator:
            self._restart_translator()

    def _needs(self) -> _Needs:
        s = self.settings
        hears = s.captions and not self._resting
        can_speak = s.speak and s.vrchat
        speaks = can_speak and self._mic_on
        translator = s.needs_translator(hears or s.captions and self._translation_status[0] == "downloading")
        translator = translator or s.vrchat and self._borrowed
        return _Needs(hears, speaks, hears or speaks or can_speak and self._warm, translator)

    def _fit(self, before: _Needs) -> None:
        """Load what is needed now and was not needed before, and unload the rest."""
        now = self._needs()
        if now.translator != before.translator:
            self._restart_translator()
        if now.hears != before.hears:
            self._run(self._start_sounds)
        if now[:3] != before[:3]:
            self._run(self._fit_speech)
        if now.hears != before.hears:
            self._run(self._start_audio)

    def apply(self, settings: Settings) -> None:
        """Use new settings, restarting only the parts that changed."""
        before = self._needs()
        old, new = self.settings, copy.deepcopy(settings)
        new_words = (old.corrections, old.call_names) != (new.corrections, new.call_names)
        if new_words:
            self._my_words = MyWords(new.corrections, new.call_names)
            if self._translator:
                self._translator.my_words = self._my_words
        new_languages = old.caption_languages() != new.caption_languages()
        new_sharing = new_languages or (
            old.vrchat, old.vrchat_captions, old.vrchat_host, old.vrchat_port, old.xs_captions, old.source,
            old.captions) != (
            new.vrchat, new.vrchat_captions, new.vrchat_host, new.vrchat_port, new.xs_captions, new.source,
            new.captions)
        new_chatbox = (new.vrchat, new.vrchat_host, new.vrchat_port) != (old.vrchat, old.vrchat_host, old.vrchat_port)
        dropped: list[_Typed] = []
        with self._reply_lock:
            with self._spoken_lock:
                self.settings = new
                if new_sharing:
                    self._forget_spoken()  # a delayed translation must not outlive permission to share
                if old.chats_live() and (new_sharing or not new.chats_live()) and (chatbox := self._chatbox):
                    chatbox.forget_live()
                if old.chats_both() and not new.chats_both():  # what waits goes on in the first language
                    for line in self._spoken["vrchat"]:
                        line.both = False
                    if chatbox := self._chatbox:
                        chatbox.forget_second()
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
            reply.stop_waiting()
            # Not from here: this news would overtake older news that is on its way from another thread.
            self._jobs.submit(self.bridge.reply.emit, reply.news)
        if new_words or new_languages or old.source != new.source or old.captions != new.captions:
            self._live_words.forget()
        if old.live_translate and not new.live_translate:
            self._live_words.fresh()  # no notice about something that is off
        if new_languages:
            self._jobs.submit(self._give_up)  # not from here, for the same reason
        now = self._needs()
        needed = now.translator
        if needed != before.translator or (needed and (new.safe_graphics, new.graphics) != (old.safe_graphics, old.graphics)):
            self._restart_translator()
        elif needed and (new.caption_languages(), new.reply_languages(), new.needs_translator()) != (
            old.caption_languages(), old.reply_languages(), old.needs_translator()
        ):
            # The same translator goes on, but the window tells its state for each language again.
            self.bridge.status.emit("translation", *self._translation_status)
        elif not needed and new.needs_translator():
            self.bridge.status.emit("translation", "off", "")  # it comes with Resume. The window must not wait for it
        if (new.vrchat_captions, new.vrchat_sounds) != (old.vrchat_captions, old.vrchat_sounds):
            self._warn_at = 0.0
        changed_input = new_languages or old.source != new.source or old.captions != new.captions
        if self._xsoverlay and old.xs_captions and (not new.xs_captions or changed_input):
            self._xsoverlay.forget_captions()
        if new.vr_panel != old.vr_panel:
            self._run(self._start_vr)
        elif self._vr:
            self._vr.set(new)
        if self._vr and changed_input:
            self._vr.forget()
        if (new.voice and new.vrchat) != (old.voice and old.vrchat) or new.graphics != old.graphics:
            self._run(self._start_voice)
        elif self._voice:
            self._voice.set(new)
        if new_chatbox:
            if self._chatbox:
                self._chatbox.forget_captions()
            self._run(self._start_chatbox)
        elif ((old.vrchat_captions and not new.vrchat_captions) or (old.vrchat_sounds and not new.vrchat_sounds)
              or (old.vrchat_captions and changed_input)):
            chatbox = self._chatbox
            if chatbox is not None:
                chatbox.forget_captions()  # off means off: also for the words that still wait
        if (new.xs_sounds or new.xs_captions or new.xs_trouble) != (old.xs_sounds or old.xs_captions or old.xs_trouble):
            self._run(self._start_xsoverlay)
        if new.sounds != old.sounds or now.hears != before.hears:
            self._run(self._start_sounds)
        elif new.sounds_off != old.sounds_off:
            self._run(self._update_sounds)
        if new.model != old.model:
            self._fast = False
        if (new.model, new.safe_graphics) != (old.model, old.safe_graphics):
            self._run(self._start_speech)
        elif now[:3] != before[:3]:
            self._run(self._fit_speech)
        if (new.language, new.live, new.mic_language, new.retry_unclear) != (
                old.language, old.live, old.mic_language, old.retry_unclear):
            self._run(self._update_speech)
        if new.mic != old.mic:
            self._run(self._change_mic)
        if new.source != old.source or now.hears != before.hears:
            self._run(self._start_audio)

    def stop(self) -> None:
        with self._reply_lock:
            self._closing = True
            for reply in self._replies:  # the last moment for words that still wait
                if reply.news is None:
                    self._decide(reply)
        self._send_replies()
        with self._spoken_lock:
            self._forget_spoken()
        with self._times_lock:
            if self._times_timer:
                self._times_timer.cancel()
        self._trouble.stop()
        if microphone := self._microphone:
            microphone.open = False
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
                    self._fit_speech: ("speech", "The speech AI could not start."),
                    self._change_mic: ("speech", "The microphone could not start."),
                    self._start_sounds: ("sounds", "Sound labels could not start."),
                }.get(job, ("outputs", "VRChat or XSOverlay could not be connected."))
                self.bridge.status.emit(part, "error", message + " Close the program and open it again.")

        self._jobs.submit(guarded)

    def _stop_all(self) -> None:
        for stop in (*self._voice_downloads.values(), self._voice_search):
            if stop:
                stop.set()
        for name in ("_microphone", "_capture", "_pipeline", "_engine", "_translator", "_detector", "_chatbox", "_xsoverlay", "_vr", "_voice"):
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
        if s.xs_sounds or s.xs_captions or s.xs_trouble:
            self._xsoverlay = XSOverlayNotifier(self._status_from("xsoverlay"))

    def _start_vr(self) -> None:
        self._stop_part("_vr")
        if self.settings.vr_panel:
            self._vr = VrPanel(self.root, self.settings, self._on_vr_status)
        else:
            self.bridge.status.emit("vr", "off", "")

    def _start_voice(self) -> None:
        self._stop_part("_voice")
        if self.settings.voice and self.settings.vrchat:
            self._voice = TypedVoice(self.settings, self.bridge.voice_state.emit, self._tell_voice,
                                     self.root, self._hear_voice, self.settings.safe_graphics or self._safe)
        else:
            self.bridge.voice_state.emit(VoiceState())

    def _voice_speaks(self) -> bool:
        voice = self._voice
        return voice is not None and voice.echoes(self.settings.mic)

    def _own_words(self, text: str) -> None:
        """The person said this. The window sends it back through `say`, or puts it into the reply box first."""
        s, microphone = self.settings, self._microphone
        name = microphone.language if microphone else ""
        code = s.mic_language if s.mic_language != "auto" else code_of(name)
        self._said.append((text, code))
        self.bridge.spoken.emit(text)

    def _own_language(self, text: str) -> str:
        """The language of the person's own words, "" when it is not known."""
        return next((code for words, code in reversed(self._said)
                     if words == text or len(words) > 7 and words in text), self.settings.voice_language)

    def _tell_voice(self, news: Spoken) -> None:
        if not self._closing:
            self.bridge.voice_news.emit(news)

    def look_voice(self) -> None:
        """The person perhaps added a voice or a virtual microphone."""
        if voice := self._voice:
            voice.look()

    def _hear_voice(self, sound: np.ndarray, rate: int, code: str) -> str | None:
        """The speech AI writes down what an AI voice said, so that wrong words never leave this PC."""
        engine = self._engine
        if engine is None or not engine.ready or code not in LANGUAGES:
            return None
        if engine.fast and code not in WINDOWS_LANGUAGES and code != "no":
            return None     # the small AI knows these languages too badly to judge
        result = engine.translate(ai_voice.resample(sound, rate), code, detect=False, timestamps=False, english=False)
        return result.text if result else None

    def _look_ai_voices(self) -> None:
        for key in ai_voice.MODELS:
            if key not in self._voice_downloads:
                self.bridge.ai_voice.emit(AiVoiceState(key, "ready" if ai_voice.installed(self.root, key) else "missing"))
        self._tell_found()

    def _look_engines(self) -> None:
        for key in engines.ENGINES:
            if key not in self._voice_downloads:
                self.bridge.ai_voice.emit(AiVoiceState(key, "ready" if engines.installed(self.root, key) else
                                                       "missing" if engines.fits(key) else "unfit"))

    def _tell_found(self, state: str = "", message: str = "") -> None:
        state = state or ("looking" if self._voice_search else "ready" if self._found else "")
        if not self._closing:
            self.bridge.found_voices.emit(FoundVoices(tuple(found_voice.here(self.root)), self._found, state, message))

    def find_voices(self) -> None:
        """The person wants to see the voices on Hugging Face. Nothing that they typed goes there."""
        if self._voice_search is None:
            self._voice_search = threading.Event()
            threading.Thread(target=self._find_voices, args=(self._voice_search,), name="voice-search", daemon=True).start()

    def _find_voices(self, stop: threading.Event) -> None:
        self._tell_found()
        try:
            self._found = tuple(found_voice.search(stop))
            state, message = "ready", ""
        except translation_files._Cancelled:
            state, message = "", ""
        except Exception as error:
            known = isinstance(error, translation_files._Problem)
            log.warning("the search for voices did not work: %s", error if known else type(error).__name__)
            state, message = "error", f"{error if known else 'The search did not work.'} Try again."
        self._voice_search = None
        self._tell_found(state, message)

    @staticmethod
    def _voice_files(key: str):
        return found_voice if key.startswith("hf:") else engines if key in engines.ENGINES else ai_voice

    def ai_voice_files(self, key: str, action: str) -> None:
        """The person pressed a button of this AI voice: "download", "stop" or "remove"."""
        if action == "stop":
            if stop := self._voice_downloads.get(key):
                stop.set()
        elif action == "remove" and key not in self._voice_downloads:
            self._run(lambda: self._remove_ai_voice(key))
        elif action == "download" and key not in self._voice_downloads:
            waits = "Waiting for the other download." if self._voice_downloads else "Starting."
            stop = self._voice_downloads[key] = threading.Event()
            self.bridge.ai_voice.emit(AiVoiceState(key, "downloading", waits))
            threading.Thread(target=self._download_ai_voice, args=(key, stop), name="voice-download", daemon=True).start()

    def _download_ai_voice(self, key: str, stop: threading.Event) -> None:
        def status(state: str, message: str) -> None:
            if not self._closing and state != "ready":
                self.bridge.ai_voice.emit(AiVoiceState(key, {"checking": "downloading"}.get(state, state), message))
        try:
            self._voice_files(key).download(self.root, key, status, stop)
        finally:
            del self._voice_downloads[key]
        if not self._closing and self._voice_files(key).installed(self.root, key):
            self.bridge.ai_voice.emit(AiVoiceState(key, "ready"))
            if key in engines.ENGINES:
                self._new_engine(key)
                return
            self._tell_found()
            self.look_voice()

    def _new_engine(self, key: str) -> None:
        """The files of this engine came or went. Only a part that is set to it must start again."""
        if self.settings.graphics == key and not self._closing:
            self._run(self._start_voice)
            if self._needs().translator:
                self._restart_translator()

    def _remove_engine(self, key: str) -> None:
        if self.settings.graphics == key:   # Windows locks the files of a program that runs
            self._stop_part("_voice")
            self._stop_part("_translator")
        problem = ""
        try:
            engines.remove(self.root, key)
        except OSError as error:
            log.warning("could not delete the files of %s: %s", key, type(error).__name__)
            problem = "Not all files could be deleted. Please try again in a minute."
        self._look_engines()
        if problem:
            self.bridge.ai_voice.emit(AiVoiceState(key, "ready" if engines.installed(self.root, key) else "error", problem))
        self._new_engine(key)

    def _remove_ai_voice(self, key: str) -> None:
        if key in engines.ENGINES:
            self._remove_engine(key)
            return
        in_use = not key.startswith("hf:") or self._voice is not None and self._voice.uses(key)
        if in_use:
            self._stop_part("_voice")   # Windows locks the files of a program that runs
        try:
            self._voice_files(key).remove(self.root, key)
            self.bridge.ai_voice.emit(AiVoiceState(key))
        except OSError as error:
            log.warning("could not delete the files of an AI voice: %s", type(error).__name__)
        self._look_ai_voices()
        self._start_voice() if in_use else self.look_voice()

    def test_voice(self) -> None:
        if voice := self._voice:
            voice.say(0, "1, 2, 3, 4, 5", self.settings.spoken_language())   # every voice can read numbers

    def _on_vr_status(self, state: str, message: str) -> None:
        if state == "notice":
            self.bridge.status.emit("notice", "error", message)
        else:
            self.bridge.status.emit("vr", state, message)

    def pin_vr(self) -> None:
        """The person looks at the place where the panel has to stay."""
        if vr := self._vr:
            vr.pin()

    def test_vr(self) -> None:
        if vr := self._vr:
            vr.test()

    def _xs_free(self) -> bool:
        """Nothing shows twice in VR: while the own panel is there, XSOverlay stays quiet."""
        vr = self._vr
        return vr is None or not vr.showing

    def _caption(self, caption: Caption) -> None:
        self.bridge.caption.emit(caption)
        if (vr := self._vr) and self.settings.captions:     # also after Pause: the end of the last sentence
            vr.caption(caption)

    def _start_sounds(self) -> None:
        self._stop_part("_detector")
        if self.settings.sounds and self._needs().hears:
            self._detector = SoundDetector(
                self.root / "models", self._on_sound, self.settings.sounds_off
            )

    def _update_sounds(self) -> None:
        if self._detector is not None:
            self._detector.disabled = set(self.settings.sounds_off)

    def _start_speech(self) -> None:
        self._trouble.forget("speech")  # a new start is no trouble
        for name in ("_microphone", "_pipeline", "_engine"):
            self._stop_part(name)
        if not self._needs().speech:
            self.bridge.status.emit("speech", "off", "")
            return
        s = self.settings
        self._engine = SpeechEngine(
            self.root, "fast" if self._fast else s.model, self._on_speech_status, s.safe_graphics or self._safe,
            lambda message: self.bridge.status.emit("notice", "error", message),
        )
        with self._times_lock:
            self._times["speech"].clear()  # they were the times of another AI
        self._engine.took = partial(self._took, "speech")
        self._fit_pipelines()
        # Last: without a pipeline the engine must not run, or its "ok" would hide the error.
        self._engine.start()

    def _fit_speech(self) -> None:
        if self._needs().speech != (self._engine is not None):
            self._start_speech()
        else:
            self._fit_pipelines()

    def _fit_pipelines(self) -> None:
        """One speech AI works for other people's voices and for the person's own one."""
        engine, s = self._engine, self.settings
        if engine is None:
            return
        if not self._needs().hears:
            self._trouble.forget("speech")
            self._stop_part("_pipeline")
        elif self._pipeline is None:
            self._pipeline = SpeechPipeline(
                engine, self.root / "models" / "silero_vad.onnx",
                self._on_caption, self.bridge.talking.emit, s.language, s.live,
            )
            self._pipeline.retry_unclear = s.retry_unclear
            if engine.ready:
                self._trouble.news("speech", True)
        self._fit_mic()

    def _fit_mic(self) -> None:
        if self._needs().speaks:
            if self._microphone is None:
                s = self.settings
                self._microphone = Microphone(
                    self._engine, self.root / "models" / "silero_vad.onnx", s.mic, s.mic_language, s.live,
                    self.bridge.microphone.emit, self._own_words,
                    partial(self.typing, by="voice"), self.bridge.own_level.emit,
                )
                self._microphone.ignore = self._voice_speaks
            self._microphone.listen()
        elif self._microphone is not None:
            self._microphone.hush()
            if self.settings.vrchat and self.settings.speak and not self._microphone.finished():
                if time.monotonic() < self._mic_until:  # the last words still become text. Other jobs go on
                    if not self._mic_waits:
                        self._mic_waits = True
                        timer = threading.Timer(0.1, self._run, (self._look_at_mic,))
                        timer.daemon = True
                        timer.start()
                    return
                self.bridge.status.emit("notice", "error", WORDS_LOST)
            self._stop_part("_microphone")

    def _look_at_mic(self) -> None:
        self._mic_waits = False
        self._fit_mic()

    def _change_mic(self) -> None:
        self._stop_part("_microphone")
        self._fit_pipelines()

    def _update_speech(self) -> None:
        s = self.settings
        if self._pipeline is not None:
            self._pipeline.language = s.language
            self._pipeline.live = s.live
            self._pipeline.retry_unclear = s.retry_unclear
        if self._microphone is not None:
            self._microphone.set(s.mic_language, s.live)

    def repair_translation(self) -> None:
        if self._needs().translator:
            self._restart_translator(download=True)

    def _restart_translator(self, download: bool = False) -> None:
        download = download or self._translation_status[0] == "downloading"  # another choice must not end that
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
                self._ask_later()
                self._show_live()  # the second language can come now, or not any more

        with self._times_lock:
            self._times["translation"].clear()
        with self._spoken_lock:
            self._second_took.clear()
        self._live_words.fresh()
        if not self._needs().translator:
            status("off", "")
            return
        try:
            self._translator = Translator(self.root, status, settings.safe_graphics or self._safe, settings.graphics)
            self._translator.my_words = self._my_words
            self._translator.took = partial(self._took, "translation")
            self._translator.start(download)
        except Exception:
            self._translator = None
            status("error", "The translator could not start.")

    def _start_audio(self) -> None:
        self._stop_part("_capture")
        if not self._needs().hears:
            self._trouble.forget("audio")
            self._trouble.over()
            if vr := self._vr:
                vr.no_trouble()
            self.bridge.status.emit("audio", "off", "")
            return
        self._capture = AudioCapture(self.settings.source, self._on_block, self._on_audio_status)
        self._capture.start()

    def _status_from(self, part: str):
        return lambda state, message: self.bridge.status.emit(part, state, message)

    def _on_speech_status(self, state: str, message: str) -> None:
        self.bridge.status.emit("speech", state, message)
        if self._needs().hears:
            self._trouble.news("speech", state == "ok")
        engine = self._engine
        if engine is not None and engine.fast is True:
            self._fast = True  # also after a rest: the Best one had trouble on this PC
        if engine is not None and engine.safe and not (self._safe or self.settings.safe_graphics):
            self._safe = True  # the same driver runs the translator
            if self._needs().translator:
                self._restart_translator()
        if state != "waiting" and engine is not None:
            self.bridge.status.emit("engine", state, engine.summary)
            if state == "ok" and engine.experimental is True and not self._experimental_told:
                self._experimental_told = True
                self.bridge.status.emit("notice", "warning", SpeechEngine.EXPERIMENTAL)

    def _on_audio_status(self, state: str, message: str) -> None:
        self.bridge.status.emit("audio", state, message)
        self._trouble.news("audio", state != "error")  # "waiting" is normal: the chosen program is not open

    def _tell_trouble(self, stopped: bool) -> None:
        xsoverlay = self._xsoverlay
        free = self._xs_free()
        if (vr := self._vr) and not self._closing:
            vr.trouble(stopped)
        if free and xsoverlay is not None and self.settings.xs_trouble and not self._closing:
            xsoverlay.notify("Voice Captions", tr("Captions stopped. Trying again." if stopped else "Captions work again."), 5.0)

    def _on_busy(self, busy: bool) -> None:
        self.bridge.status.emit("live", "waiting" if busy else "ok", "")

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
        text = caption.text.replace(MISSED, "").replace(UNCLEAR, "").strip().removesuffix(UNSURE)
        first, *others = self.settings.caption_languages()
        if text:
            words, original = self._my_words, text
            text = words.correct(original)
            called = words.called(original) or (text != original and words.called(text))
            if text != original or called or first != "en":
                caption = replace(caption, text=caption.text.replace(original, text, 1),
                                  original=original, called=called)
        if not caption.final:
            sure = self._sure_words.heard(caption.id, text) if text and "en" in (first, *others) else ""
            later = False
            if language := self.settings.live_language():
                later = self._live_words.heard(caption, text, language, self._translator, "en" in others, first == "en")
            else:
                self._show_live(caption)
            if first == "en" and not (later and self.settings.vrchat_second):
                self._chat_live(caption, {"en": sure})
            return
        live_code = self.settings.live_language() or first
        ready, translated = self._live_words.end(caption, text, live_code)
        before = ""
        if chatbox := self._chatbox:
            chatbox.end_live(caption.id)
        with self._live_lock:
            if self._live and self._live.id == caption.id:
                before, self._live = self._live.second, None
        if not text:
            self._caption(caption)
            return
        translator = self._translator
        with self._spoken_lock:  # apply() changes the settings and forgets the lines with the same lock
            s = self.settings
            # No English in between when the window has these words in the caption language already.
            line = _Spoken(caption, text, s.caption_languages(), s.live and translator is not None and not translated)
            line.before, line.both = before, s.chats_both()
            if "en" in line.codes:
                line.answers["en"] = text
            for output, on in (("vrchat", s.vrchat and s.vrchat_captions), ("xsoverlay", s.xs_captions and self._xs_free())):
                if on and s.captions and not self._closing and not (output == "vrchat" and caption.recovered):
                    self._spoken[output].append(line)
            if len(line.codes) > 1:
                self._asked.append(line)
        self._show(line)  # the English line is there at once while we wait
        for place, code in enumerate(line.codes):
            if code == "en":
                continue
            done = partial(self._on_words, line, code, translator)
            if ready and code == live_code:
                done(ready)  # the last live words were the whole sentence
            elif translator is None or not translator.submit(text, code, done, "caption", place > 0):
                self._on_words(line, code, None, None)
        self._share(line)

    def _on_words(self, line: _Spoken, code: str, translator: Translator | None, result: str | None) -> None:
        """One translation of a finished line is there, or did not work (any thread).

        `translator` is None when none was asked, or when nobody waits for the answer any more.
        """
        if self._closing:
            return
        if translator is not self._translator or code not in self.settings.caption_languages():
            result = None
        with line.showing:
            if code in line.answers and (line.answers[code] or not result):
                return  # it was given up. Only when the person changed their mind again, the words are still good
            line.answers[code] = result
            if code == line.codes[0]:
                line.first_at = time.monotonic()
        if code != line.codes[0] and translator is not None and translator.ready:
            self._second_took.append(time.monotonic() - line.first_at)
        self._show(line)
        self._share(line)

    def _give_up(self) -> None:
        """The caption languages changed: no line goes on waiting for a language that nobody wants any more."""
        with self._live_lock:
            if self._live:
                self._live = replace(self._live, second="")
        self._show_live()
        with self._spoken_lock:
            lines = list(self._asked)
        for line in lines:
            for code in line.codes:
                if code not in self.settings.caption_languages():
                    self._on_words(line, code, None, None)

    def _second_can_come(self) -> bool:
        translator = self._translator
        return len(self.settings.caption_languages()) > 1 and translator is not None and translator.ready

    def _show_live(self, caption: Caption | None = None) -> None:
        """Words of someone who still talks. Without `caption`: the last ones again, when their "…" is wrong now."""
        with self._live_lock:
            words = caption or self._live
            if words is None:
                return
            # "…" keeps the place of the second language, so that nothing jumps when the line is finished.
            shown = replace(words, second_note="…" if self._second_can_come() and not words.second else "")
            if caption or shown != self._live:
                self._live = shown
                self._caption(shown)

    def _show(self, line: _Spoken) -> None:
        """Give the window the newest state of a finished line."""
        with line.showing:
            finished = line.codes[0] in line.answers
            if not finished and not line.early:
                return
            second, note = self._second(line)
            if second and line.caption.recovered:
                second += UNSURE
            shown = replace(line.caption, text=line.with_notes(line.main()), final=finished, second=second,
                            second_note=note, delay=line.caption.delay + (line.first_at - line.started))
            if shown != line.shown:
                line.shown = shown
                self._caption(shown)

    def _second(self, line: _Spoken) -> tuple[str, str]:
        """The second language of a line, and what stands in its place."""
        if len(line.codes) < 2:
            return "", ""
        first, second = line.codes
        translator = self._translator
        ready = translator is not None and translator.ready
        # Without the first language the English words are in its place, so English has to wait too.
        if second not in line.answers or second == "en" and first not in line.answers:
            before = line.before if ready and second != "en" else ""
            return before, "…" if ready and not before else ""
        if line.answers[second]:
            return line.second(), ""
        # When the translator is not ready, the window says that already, once and for all lines.
        wanted = ready and second in self.settings.caption_languages()
        return "", f"{CAPTION_LANGUAGES[second]}: not translated" if wanted else ""

    def _share(self, line: _Spoken) -> None:
        """Give VRChat and XSOverlay what is ready for them, after there was news about this line.

        They get both languages at once, or after a short wait the first one alone. VRChat waits only when it
        gets both. A line in two languages never leaves before an older one.
        """
        sent = counted = False
        with self._spoken_lock:
            if line.complete():
                line.stop_waiting()
                line.decided.update(SECOND_SECONDS)
                if line in self._asked:
                    self._asked.remove(line)
                    counted = line.codes == self.settings.caption_languages()  # else the person changed their mind
                    self._lines += counted
                    self._lines_missing += counted and not line.answers[line.codes[1]]
            quick = self._second_can_come() and (
                not self._second_took or _middle(self._second_took) <= SECOND_IS_SLOW)
            for output, lines in self._spoken.items():
                for old in list(lines):
                    alone = output == "vrchat" and not old.both
                    if output in old.decided or old.codes[0] in old.answers and (
                            alone or not quick and (output != "vrchat" or old.complete() or old.public())):
                        lines.remove(old)
                        sent |= self._give(output, old)
                    elif len(old.codes) > 1:
                        break
            if line.codes[0] in line.answers and not line.timers:
                for output in [output for output, lines in self._spoken.items() if line in lines]:
                    line.wait(SECOND_SECONDS[output], self._second_is_late, output)
        if sent:
            self._check_vrchat()
        if counted:
            self._tell_times()

    def _second_is_late(self, line: _Spoken, output: str) -> None:
        line.decided.add(output)
        self._share(line)

    def _give(self, output: str, line: _Spoken) -> bool:
        """Give a line to VRChat or XSOverlay. True when VRChat got words. Called with the lock held."""
        chatbox, xsoverlay = self._chatbox, self._xsoverlay
        if output == "xsoverlay":
            if xsoverlay is not None:
                title = ("★ " if line.caption.called else "") + tr(line.caption.language or "Someone")
                second = line.second()
                if second and line.caption.recovered:
                    second += UNSURE
                xsoverlay.caption(title, line.bare(line.main()), *filter(None, [second]))
            return False
        words = line.public()
        if not words or chatbox is None:
            return False
        chatbox.caption(line.bare(words[0]), *words[1:])
        return True

    def _chat_translated(self, caption: Caption, words: str, language: str) -> None:
        """The live translation has news: its words that came twice, "" for none (any thread)."""
        s = self.settings
        if s.caption_language == "en" and not s.vrchat_second:
            return  # VRChat has the English words already, and wants no others
        self._chat_live(caption, {language: words, "en": self._sure_words.of(caption.id)})

    def _chat_live(self, caption: Caption, words: dict[str, str]) -> None:
        """Words of someone who still talks, for VRChat (any thread). Only those that came twice get here."""
        words = {code: text for code, text in words.items() if len(text.split()) >= LIVE_CHAT_WORDS}
        if UNSURE in caption.text:
            return
        with self._spoken_lock:  # apply() takes the permission away with the same lock
            s, chatbox = self.settings, self._chatbox
            first, *others = s.caption_languages()
            if (chatbox is not None and not self._closing and s.chats_live() and first in words
                    and not self._spoken["vrchat"]):  # an older line comes first
                chatbox.live(caption.id, words[first],
                             *(words[code] for code in others if s.vrchat_second and code in words and code in LIVE_CHAT))

    def _forget_spoken(self) -> None:
        """Nothing that waits for a second language may leave any more. Called with the lock held."""
        for lines in self._spoken.values():
            for line in lines:
                line.stop_waiting()
            lines.clear()

    def _on_sound(self, event: SoundEvent) -> None:
        self.bridge.sound.emit(event)
        chatbox, xsoverlay, s = self._chatbox, self._xsoverlay, self.settings
        if vr := self._vr:
            vr.sound(event)
        with self._spoken_lock:
            waiting = [(output, line) for output, on in (("vrchat", s.vrchat and s.vrchat_sounds), ("xsoverlay", s.xs_sounds))
                       if on for line in self._spoken[output] if len(line.codes) > 1 and line.codes[0] in line.answers]
            for output, line in waiting:
                line.decided.add(output)
        if waiting:
            self._share(waiting[-1][1])
        text = f"{event.emoji} {event.label}"
        if chatbox is not None and s.vrchat and s.vrchat_sounds:
            chatbox.caption(text, spoken=False)
            self._check_vrchat()
        if xsoverlay is not None and s.xs_sounds and self._xs_free():
            xsoverlay.notify(f"{event.emoji} {tr(event.label)}", "", 2.0)

    def _check_vrchat(self) -> None:
        """Tell the person when VRChat does not get the captions, but not at every sentence."""
        now = time.monotonic()
        if is_listening(self.settings.vrchat_host, self.settings.vrchat_port):
            self._warn_at = 0.0
        elif now >= self._warn_at:
            self._warn_at = now + WARN_AGAIN
            self.bridge.status.emit("notice", "error", WORDS_NOT_SENT)

    # Numbers for a problem report

    def _took(self, what: str, seconds: float) -> None:
        """The speech AI or the translator needed this long for one request (any thread)."""
        with self._times_lock:
            self._times[what].append(seconds)
        self._tell_times()

    def _tell_times(self, waited: bool = False) -> None:
        """Tell the window when the numbers changed, but not again and again. The last news comes later then."""
        with self._times_lock:
            if waited:
                self._times_timer = None
            text = self._times_text()
            if self._closing or self._times_timer or text in ("", self._times_told):
                return
            wait = 0 if waited else self._times_at - time.monotonic()
            if wait > 0:
                self._times_timer = threading.Timer(wait, self._tell_times, (True,))
                self._times_timer.daemon = True
                self._times_timer.start()
                return
            self._times_told, self._times_at = text, time.monotonic() + TIMES_EVERY
        self.bridge.status.emit("times", "ok", text)

    def _times_text(self) -> str:
        times = [f"{what} {_middle(seconds):.2f} s" for what, seconds in self._times.items() if seconds]
        text = f"Usual times: {', '.join(times)}." if times else ""
        if self._lines:
            text += f" Second language missing in {self._lines_missing} of {self._lines} lines."
        return text.strip()

    # From the window

    def reply_in(self, code: str) -> None:
        """The next reply goes to this language, so the translator must run. "": it was sent, or the person changed
        their mind. The translator stays a little longer, see rest()."""
        before, self._reply_in = self._needs(), code
        self._borrowed = self._borrowed or bool(code)
        self._fit(before)

    def say(self, id: int, text: str, only: str = "") -> None:
        """Send typed words, translated when the person wants that. Returns at once, bridge.reply tells the rest.

        `only`: the language of this one reply, in place of the chosen ones.
        """
        s = self.settings
        if not s.vrchat:
            self.bridge.reply.emit(Reply(id, text, text, delivered=False))
            return
        codes = [only] if only else s.reply_languages()
        reply = _Typed(id, text, codes)
        if codes:
            self.bridge.reply.emit(Reply(id, text))  # first: another thread can have the next news at any moment
        else:
            with self._reply_lock:
                behind = any(older.news is None for older in self._replies)
            if behind:
                self.bridge.reply.emit(Reply(id, text, waits=True))
        with self._reply_lock:
            self._replies.append(reply)
            if not codes:
                self._decide(reply)
        if not codes:
            self._send_replies()
            return
        waits = bool(only) and self._translation_status[0] in STARTING
        reply.wait(START_SECONDS if waits else REPLY_SECONDS, self._time_is_over)
        translator = self._translator
        for place, code in enumerate(codes):
            if reply.news is not None:
                break  # it left already
            answer = partial(self._on_answer, reply, code)
            ready = text if wordless(text) else ready_phrase(text, code)
            if ready and (ready == text or not any(self._my_words.protected.matches(text))):
                answer(ready)
                continue
            if waits:
                self._later.append((reply, code))
                self._ask_later()  # it can be ready since a moment
                continue
            # A third language waits until the translator has done the first two of every reply.
            if translator is None or not translator.submit(text, code, answer, "reply", place > 1):
                answer(None)

    def _ask_later(self) -> None:
        """Translate the replies that waited for the start of the translator (any thread)."""
        state = self._translation_status[0]
        while state not in STARTING:
            try:
                reply, code = self._later.popleft()
            except IndexError:
                return
            translator, answer = self._translator, partial(self._on_answer, reply, code)
            if state != "ready" or translator is None or not translator.submit(reply.text, code, answer, "reply"):
                answer(None)

    def lends(self) -> bool:
        """The translator runs only for one reply, so it can stop soon."""
        return self._borrowed and not self.settings.needs_translator()

    def _on_answer(self, reply: _Typed, code: str, text: str | None) -> None:
        """One translation of a reply is there, or did not work (any thread)."""
        if text and same_language(reply.text, text, code != reply.codes[0]):
            text = reply.text
        with self._reply_lock:
            if reply.news is not None:
                return  # too late
            reply.answers[code] = text
            if not reply.complete():
                return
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
        reply.stop_waiting()
        words = [reply.answers.get(code) or "" for code in reply.codes]
        missing = tuple(CAPTION_LANGUAGES[code] for code, text in zip(reply.codes[1:], words[1:]) if not text)
        failed = bool(words) and not words[0]
        if words and words[0] != reply.text:
            reply.main = words[0]
        sent = [reply.main or reply.text]  # the person's own words take the place of a first language that failed
        for text in words[1:]:
            if text and text.casefold() not in map(str.casefold, sent):
                sent.append(text)
        reply.messages = compose(*sent)
        if reply.main or sent[1:]:  # the window shows the words as they left: a new row where a message ended
            sent = ["\n".join(compose(text)) for text in sent]
        reply.news = Reply(
            reply.id, reply.text, sent[0], CAPTION_LANGUAGES[reply.codes[0]] if reply.main else "", failed,
            more=tuple(sent[1:]), missing=missing, parts=len(reply.messages) or 1,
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
        if sent and (voice := self._voice):
            translated = reply.codes and not reply.news.failed      # else these are the person's own words
            voice.say(reply.id, reply.main or reply.text, reply.codes[0] if translated else self._own_language(reply.text))

        translator = self._translator
        if not (sent and reply.main) or translator is None or s.caption_language == reply.codes[0]:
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

    def typing(self, on: bool, by: str = "keys") -> None:
        if on and (voice := self._voice):
            voice.typing()
        (self._typing.add if on else self._typing.discard)(by)
        if self._chatbox is not None:
            self._chatbox.typing(bool(self._typing))

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        if self._resting and not paused:
            before, self._resting = self._needs(), False
            self._fit(before)

    def set_microphone(self, on: bool) -> None:
        before, self._mic_on = self._needs(), on
        self._warm = self._warm or on
        if not on:
            self._mic_until = time.monotonic() + LAST_WORDS
        microphone = self._microphone
        if not on and microphone is not None:
            microphone.open = False  # at once, also when the thread for slow jobs is busy
        self._fit(before)

    def rest(self) -> None:
        """The person has not used a part for a while: give its memory back to the game."""
        before = self._needs()
        self._resting = self.paused
        self._warm = self._mic_on
        if not self._reply_in and self._translation_status[0] != "downloading":
            self._borrowed = False
        self._fit(before)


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


def choices(s: Settings) -> str:
    """What is on, for the log. No names, and no language: it can say where a person comes from."""
    on = {"captions": s.captions, "live words": s.live, "live translation": s.live_translate,
          "live words in VRChat": s.vrchat_live, "two languages in VRChat": s.vrchat_second,
          "sounds": s.sounds,
          "translator": s.needs_translator(), "VRChat": s.vrchat, "microphone": s.speak, "voice": s.voice,
          "VR panel": s.vr_panel, "safe graphics": s.safe_graphics}
    return f"AI {s.model}, engine {s.graphics}, on: {', '.join(name for name, value in on.items() if value) or 'nothing'}"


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
        program_words.choose(Settings.load(root / "settings.json").program_language)
        QMessageBox.information(None, "Voice Captions", tr("Voice Captions is already open."))
        return 0

    set_up_log(root)
    bridge = Bridge()
    sender = ProblemLog(root, bridge.problem_log.emit)
    logging.getLogger("voicecaptions").addHandler(sender)
    before = sys.excepthook

    def problem(kind, error, place) -> None:   # in the window's thread. Never the words of the error, see problem_log.py
        log.error("the window had a problem: %s", problem_log.trace(error))
        before(kind, error, place)

    sys.excepthook = problem
    log.info("started: %s", pc.describe().replace("\n", " | "))
    onnxruntime.disable_telemetry_events()
    settings_path = root / "settings.json"
    settings = Settings.load(settings_path)
    if not settings_path.exists():
        settings.model = pc.suggested_model()

    log.info("choices: %s", choices(settings))
    program_words.choose(settings.program_language)
    controller = Controller(root, settings, bridge)
    window = CaptionWindow(settings, LANGUAGES, CATEGORIES, list_sources, list_microphones)
    updater = Updater(root, __version__, bridge.update.emit)

    bridge.caption.connect(window.show_caption)
    bridge.sound.connect(window.show_sound)
    bridge.status.connect(window.set_status)
    bridge.level.connect(window.set_level)
    bridge.talking.connect(window.set_talking)
    bridge.reply.connect(window.show_reply_news)
    bridge.update.connect(window.show_update)
    bridge.microphone.connect(window.set_microphone)
    bridge.own_level.connect(window.set_own_level)
    bridge.spoken.connect(window.hear_own_words)
    bridge.voice_state.connect(window.show_voice_state)
    bridge.voice_news.connect(window.show_voice_news)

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
        save(new)   # first, so that a "no" is never lost
        sender.set_on(new.send_logs)

    window.settings_changed.connect(changed)
    window.repair_requested.connect(controller.repair_translation)
    window.say.connect(controller.say)
    window.say_in.connect(controller.say)
    window.reply_in.connect(controller.reply_in)
    window.typing.connect(controller.typing)
    window.paused.connect(controller.set_paused)
    window.microphone.connect(controller.set_microphone)
    window.vr_pin.connect(controller.pin_vr)
    window.vr_test.connect(controller.test_vr)
    window.voice_look.connect(controller.look_voice)
    window.voice_test.connect(controller.test_voice)
    window.ai_voice.connect(controller.ai_voice_files)
    window.find_voices.connect(controller.find_voices)
    bridge.found_voices.connect(window.show_found_voices)
    bridge.ai_voice.connect(window.show_ai_voice)
    bridge.problem_log.connect(window.show_problem_log)
    window.delete_logs.connect(sender.delete)
    window.look_logs.connect(sender.look)
    window.open_link.connect(lambda link: QDesktopServices.openUrl(QUrl(link)))
    rest = QTimer(window, interval=REST_AFTER, singleShot=True)
    rest.timeout.connect(controller.rest)
    for signal in (window.paused, window.microphone, window.reply_in):
        signal.connect(lambda _on: rest.start())
    window.repair_requested.connect(lambda: rest.start())
    # After a download that took longer than the time of `rest`
    bridge.status.connect(lambda part, state, _: rest.start() if (part, state) == ("translation", "ready")
                          and controller.lends() else None)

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
    try:
        sender.start(settings.send_logs)
    except Exception:   # captions are more important
        log.exception("the problem log could not start")
    started.start()
    QTimer.singleShot(LOOK_AFTER, window, look_for_update)
    code = app.exec()
    controller.stop()
    sender.stop()
    logging.getLogger("voicecaptions").removeHandler(sender)
    sys.excepthook = before
    if not restart:
        updater.stop()
    elif not updater.launch():
        QMessageBox.warning(None, "Voice Captions", NOT_UPDATED)
    return code
