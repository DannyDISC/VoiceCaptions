"""Speak instead of typing: the person's own voice becomes text in its own language.

Off until the person presses the microphone button. The sound never leaves this PC and is never saved.
Only words that are clear are given to the program, because everyone near the person can read them in VRChat.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np

from .audio import AudioCapture
from .events import Caption
from .speech import MISSED, UNCLEAR, UNSURE, Result, SpeechEngine, SpeechPipeline, count_words

NOT_ALLOWED = ("The microphone does not work. In Windows, open Settings, Privacy & security, Microphone, and turn on "
               "\"Let desktop apps access your microphone\".")

LEVEL_EVERY = 1 / 15   # seconds between updates of the sound level

# Whisper learned from subtitles. In noise it can write the last line of a video, in any language. Nobody says these
# in a conversation, so they never go out in the person's name.
_CREDITS = re.compile("|".join((
    r"(sub)?titles? by .*|subtitled by .*|(thanks|thank you)( so much| very much)? for watching.*|please subscribe.*",
    r"untertitel(ung)?( im auftrag| der| von| des| :|:).*|(vielen )?dank fürs? zuschauen.*",
    r"sous-titr(es|age).*|merci d'avoir regardé.*|abonnez-vous.*",
    r"subtítulos .*|gracias por ver .*|suscríbete.*|legendas? (pela|por) .*|obrigad[oa] por assistir.*",
    r"sottotitoli .*|grazie per (la visione|aver guardato).*|ondertitel(s|ing|d) .*|bedankt voor het kijken.*",
    r"napisy (stworzone|wykonał|by).*|dziękuję za (oglądanie|uwagę).*|altyazı .*|izlediğiniz için teşekkür.*",
    r"(редактор )?субтитр(ы|ов) .*|продолжение следует.*|спасибо за просмотр.*|подписывайтесь на .*",
    r"ご視聴.*|チャンネル登録.*|字幕.*|請不吝點贊.*|请不吝点赞.*|感谢观看.*|謝謝觀看.*|谢谢观看.*|明镜与点点.*",
    r"시청해\s?주셔서.*|구독과 좋아요.*|한글\s?자막.*|mbc 뉴스.*|اشتركوا في القناة.*|ترجمة .*",
    r".*\bamara\s?\.\s?org.*|(https?:|www\.)\S+",
)), re.IGNORECASE)


def own_words(text: str) -> str:
    """The words that may go out in the person's name, "" if there are none."""
    kept = [sentence for sentence in re.split(r"(?<=[.!?…])\s+|(?<=[。！？])", text)
            if re.search(r"\w", sentence) and not _CREDITS.fullmatch(sentence.strip(" .!?…。！？\"'¡¿-"))]
    return " ".join(sentence.strip() for sentence in kept)


class _Writer:
    """The speech AI as SpeechPipeline knows it, but it writes the words down in their own language."""

    def __init__(self, engine: SpeechEngine) -> None:
        self._engine = engine

    @property
    def ready(self) -> bool:
        return self._engine.ready

    def translate(self, audio: np.ndarray, language: str = "auto", detect: bool = True,
                  timestamps: bool = True) -> Result | None:
        return self._engine.translate(audio, language, detect, timestamps, english=False)


class Microphone:
    """Listens to the person who uses this program.

    tell(state, text): "ok", "waiting" or "error" with a message; "words": what was heard so far;
    "unclear": words that are not good enough. said(text): a finished sentence.
    All of them come from worker threads.
    """

    def __init__(self, engine: SpeechEngine, vad_path: Path, source: str, language: str, live: bool,
                 tell: Callable[[str, str], None], said: Callable[[str], None],
                 talking: Callable[[bool], None], level: Callable[[float], None]) -> None:
        self.open = False        # False: sound is thrown away at once, also before the connection is closed
        self.ignore: Callable[[], bool] = lambda: False     # it hears the computer voice now
        self.language = ""       # English name of the language of the last words that were said
        self._over = False       # nothing is said any more
        self._source, self._tell, self._said, self._level = source, tell, said, level
        self._capture: AudioCapture | None = None
        self._pipeline = SpeechPipeline(_Writer(engine), vad_path, self._on_caption, talking, language, live,
                                        count_words)
        self._state = ("ok", "")   # what the connection said last
        self._level_time = self._peak = 0.0

    def set(self, language: str, live: bool) -> None:
        self._pipeline.language, self._pipeline.live = language, live

    def listen(self) -> None:
        self.open = True
        if self._capture is not None:
            self._tell(*self._state)   # turned off and on again so quickly that the connection stayed
        else:
            self._capture = AudioCapture(self._source, self._on_block, self._on_status, microphone=True)
            self._capture.start()

    def hush(self) -> None:
        """Close the connection to the microphone. What was said before can still become text."""
        self.open = False
        capture, self._capture = self._capture, None
        if capture:
            capture.stop()

    def finished(self) -> bool:
        """After hush(): whether the last words are text. A person can speak, and press the button right after it."""
        return not self._pipeline.finish()

    def stop(self) -> None:
        self._over = True   # the pipeline ends its open sentence now, and half a sentence must not go out
        self.hush()
        self._pipeline.stop()

    # ---- from the worker threads

    def _on_status(self, state: str, message: str) -> None:
        self._state = (state, NOT_ALLOWED if state == "error" else message if state == "waiting" else "")
        if state != "ok":
            self._pipeline.drop()   # half a sentence must not go out
        if not self._over and self.open:
            self._tell(*self._state)

    def _on_block(self, block: np.ndarray) -> None:
        if not self.open:
            return
        if self.ignore():
            block = np.zeros_like(block)
        self._pipeline.feed(block)
        self._peak = max(self._peak, float(np.sqrt(np.mean(block * block))))
        now = time.monotonic()
        if now - self._level_time >= LEVEL_EVERY:
            self._level(float(np.clip((20 * np.log10(max(self._peak, 1e-6)) + 60) / 50, 0.0, 1.0)))
            self._level_time, self._peak = now, 0.0

    def _on_caption(self, caption: Caption) -> None:
        if self._over:
            return
        text, works = caption.text, self._state[0] == "ok"   # else the window must go on saying what is wrong
        if not caption.final:
            if works:
                self._tell("words", text)
            return
        if MISSED in text or UNCLEAR in text or text.endswith(UNSURE):
            for note in (MISSED, UNCLEAR, UNSURE):
                text = text.replace(note, "")
            if works:
                self._tell("unclear", text.strip())
            return
        words = own_words(text)
        self._tell(*self._state)
        if words:
            self.language = caption.language
            self._said(words)
