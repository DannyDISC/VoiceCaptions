"""Optional offline translator. One worker owns one local server. Every request brings its own language."""

from __future__ import annotations

import ctypes
import http.client
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import threading
import time
import unicodedata
from collections import Counter, deque
from collections.abc import Callable, Iterable, Iterator
from difflib import SequenceMatcher
from pathlib import Path
from typing import NamedTuple

from . import engines, pc, translation_files as files
from .languages import CAPTION_LANGUAGES
from .my_words import MyWords
from .speech import _TiedProcesses

log = logging.getLogger("voicecaptions.translation")


# ---- Requests ----------------------------------------------------------------

class _Lane(NamedTuple):
    size: int            # requests that may wait
    wait: float          # seconds; older requests get no answer
    drops: bool = False  # a new request replaces the oldest one. Size 1 keeps only the newest


# The first lane goes first. Inside a lane the order stays.
# The words are already on the screen while they wait, so a slow graphics card gets time to finish.
_LANES = {
    "reply": _Lane(8, 6.0),         # what the person typed: someone waits for it
    "reply+": _Lane(8, 6.0),        # the same in a third language
    "caption": _Lane(4, 5.0),
    "caption+": _Lane(4, 8.0, True),  # a finished line in the second language: never before the first one of any line
    "check": _Lane(2, 10.0, True),  # a sent reply, translated back
    "live": _Lane(1, 1.5, True),    # words of someone who still talks: only the newest ones, and after all others
}


class _Request(NamedTuple):
    since: float
    text: str
    language: str
    done: Callable[[str | None], None]
    kind: str
    lane: str


_ANSWER_SECONDS = 8.0
_LIVE_SECONDS = 2.0  # live words are old by then. The next ones come soon
_BAD_IN_A_ROW = 3  # a server can say that it is well while its graphics card hangs

# In tests the English prompt gave Tamil and Arabic for these two. The makers' Chinese prompt works.
_CHINESE_PROMPT = {"zh-TR": "繁体中文", "kk": "阿拉伯字母哈萨克语"}


# ---- Words that must not change ----------------------------------------------

_DIGITS = "zero one two three four five six seven eight nine".split()
_DIGIT = "(?:" + "|".join(_DIGITS) + ")"
_CODE = re.compile(rf"\b{_DIGIT}(?:\s+{_DIGIT}){{2,}}\b", re.I)
# Preserve gamer tags with both digits and letters, also right before a Korean or Japanese ending.
_LATIN = "0-9A-Za-z_\u00c0-\u024f"
_TAG = re.compile(rf"(?<![{_LATIN}])(?=[A-Za-z0-9_]*[A-Za-z])(?=[A-Za-z0-9_]*[0-9])[A-Za-z0-9_]+(?![{_LATIN}])")
# These have digits and letters too, but they are words: 1st, 5pm, 10min, 17h30.
_COUNT = re.compile(r"\d+(?:st|nd|rd|th|am|pm|h|hrs?|mins?|secs?|s|h\d\d)", re.I)
# In replies the model takes "l8r" for the name of a game and "2day" for two days, so it gets the full words.
# Not here: "no1", because "you are no1" is praise and "you are no one" is an insult.
_SLANG = {"l8r": "later", "gr8": "great", "m8": "mate", "b4": "before", "w8": "wait", "2nite": "tonight",
          "2day": "today", "any1": "anyone", "some1": "someone", "every1": "everyone",
          "str8": "straight", "h8": "hate", "2moro": "tomorrow"}
_PLACE = re.compile(r"\b(?:room|level|floor|gate|at)\s+$", re.I)  # "room b4" is a place too
_MARKER = re.compile(r"\[X[0-9]+\]")
# Faces such as :D and xD are not words. Without words around them the model changes them.
_FACE = re.compile(r"(?<!\w)(?:[:;=][-'^]?[DPO]|XD+)(?!\w)", re.I)
# These words can be toned down by the model. Keep the speaker's wording visible.
_STRONG = re.compile(
    r"\b(?:(?:mother)?fuck\w*|(?:bull|horse|dog)?shit\w*|bitch\w*|cunt\w*|assholes?|"
    r"bastards?|dicks?|piss\w*|damn\w*|goddamn\w*|ass|crap|hell|twats?|wankers?|bollocks)\b", re.I)


# ---- Numbers -----------------------------------------------------------------

# Point, comma, apostrophes, spaces and the Arabic marks can stand inside one number: "1 000" or "1'000".
_NUMBER = re.compile("\\d+(?:[.,'\u2019 \u00a0\u2007\u2009\u202f\u066b\u066c]\\d+)*")
# Codes: long numbers without separators, and a zero in front. Not "05:30", "17h00" or "1 000".
_EXACT = re.compile(r"(?<!\d)(?:\d{5,}(?!\d)|(?<!\d[\Wh])0\d+(?!\d|[:h.,]\d))", re.I)
_DATE = re.compile(r"(?<!\d)(?:\d{4}([-/.])\d\d?\1\d\d?|\d\d?([-/.])\d\d?\2\d{4}|\d\d?/\d\d?)(?![\d/])")
# Only a time may change by 12 hours: 5 pm is also 17:00.
_CLOCK = re.compile(r"\d\s?(?:[ap]\.?\s?m\b|[:h]\d\d|h\b|o'clock|uhr|[點点]|[時时시](?![間间간])|ч(?:ас|\b))", re.I)
# These hours are never in the afternoon: "5 am", "午前5時", and "5h" or "5 hours", which can be how long it takes.
_EARLY = re.compile(r"(?<!\d)(\d\d?)(?:[:h.]\d\d)?\s?(?:a\.?\s?m\b|h(?:(?:ou)?rs?)?\b|[時时시][間间간]|小[时時])|"
                    r"(?:午前|上午|오전)\s?(\d\d?)", re.I)
# With another number in the text, the answer can write these with digits too: "3 hours a day" is "1日3時間".
_IN_WORDS = {"a": 1, "an": 1, "each": 1, "one": 1, "once": 1, "two": 2, "twice": 2, "both": 2, "three": 3, "four": 4,
             "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "dozen": 12,
             "quarter": 15, "half": 30}  # "half past 5" is "5:30"
_UNITS = {"百": 100, "백": 100, "千": 1000, "천": 1000, "万": 10**4, "萬": 10**4, "만": 10**4,
          "亿": 10**8, "億": 10**8, "억": 10**8, "thousand": 1000, "million": 10**6, "billion": 10**9}
_COUNTED = re.compile(r"(\d+)(?:[.,](\d{1,2}))?\s?([百백千천万萬만亿億억]{1,3}|(?:thousand|million|billion)(?=s?\b))", re.I)


def _in_full(text: str) -> str:
    """Write "2万" and "1.5 million" with all their zeros."""
    def zeros(m: re.Match) -> str:
        size = 1
        for unit in [m[3].lower()] if m[3].isascii() else m[3]:
            size *= _UNITS[unit]
        part = m[2] or ""
        return str(int(m[1] + part) * size // 10 ** len(part))

    return _COUNTED.sub(zeros, text)


def _numbers(text: str) -> list[list[str]]:
    """Each number as its groups of digits: "1,000 or 3.5" gives [["1", "000"], ["3", "5"]]."""
    return [re.findall(r"\d+", number[0]) for number in _NUMBER.finditer(text)]


def _joined(groups: list[str]) -> set[str]:
    """Groups side by side can be one number, or several: "in room 5 100 people"."""
    return {"".join(groups[a:b]) for a in range(len(groups)) for b in range(a + 1, min(a + 12, len(groups)) + 1)}


def _both_forms(numbers: Iterable[int]) -> set[str]:
    return {form for number in numbers for form in (str(number), f"{number:02}")}


def _other_hours(source: str, answer: str, words: Counter[int]) -> Iterator[int]:
    """The hours that a time of the source may become: 5 pm is 17:00.

    Only an hour that is gone has changed. In "17時" and "5:17" it is still there, so the 5 is wrong.
    """
    here, there = (Counter(int(n) for groups in _numbers(text) for n in groups if len(n) < 3) for text in (source, answer))
    early, early_there = (Counter(int(a or b) for a, b in _EARLY.findall(text)) for text in (source, answer))
    for hour in here:
        count = here[hour] + words[hour]
        if hour > 24 or there[hour] >= count:
            continue
        for other in (hour - 12, hour + 12):
            wrong = early_there[other] if other < hour else early[hour] >= count
            if 0 <= other <= 24 and (hour % 12 == 0 or not wrong):  # 12 am is 0:00
                yield other


def _same_numbers(source: str, answer: str) -> bool:
    """No new numbers, and codes are exact. A number may become a word."""
    source, answer = (re.sub(r"\d", lambda m: str(int(m[0])), text) for text in (source, answer))
    known = {n for text in (source, _in_full(source)) for groups in _numbers(text) for n in _joined(groups)}
    if not known:
        return True  # "twenty people" may become "20"
    words = Counter(_IN_WORDS[word] for word in re.findall(r"[a-z]+", source.lower()) if word in _IN_WORDS)
    dates = " ".join(m[0] for m in _DATE.finditer(source))
    known |= {"00", *map(str, words), *_both_forms(map(int, re.findall(r"\d+", dates)))}  # "5" may become "5:00"
    if _CLOCK.search(source) or _CLOCK.search(answer):
        known |= _both_forms(int(n) for n in known if len(n) < 3 and int(n) <= 24)
        known |= _both_forms(_other_hours(source, answer, words))
    found = set()
    for groups in _numbers(_in_full(answer)):
        found |= _joined(groups)
        good = [True]  # good[n]: the first n groups are numbers of the source
        for end in range(1, len(groups) + 1):
            good.append(any(good[start] and "".join(groups[start:end]) in known
                            for start in range(max(0, end - 12), end)))
        if not good[-1]:
            return False
    return found.issuperset(_EXACT.findall(_DATE.sub(" ", source)))


# ---- Letters -----------------------------------------------------------------

# The letters that an answer needs, as Unicode names them. Everything that is not here uses Latin letters.
_SCRIPTS = {code: scripts.split() for scripts, codes in {
    "CYRILLIC": "ru uk be bg mk ky tg ba tt kk-Cyrl mn-Cyrl", "ARABIC": "ar fa ur ps ug sd ckb kk",
    "HEBREW": "he yi", "GREEK": "el", "ARMENIAN": "hy", "GEORGIAN": "ka", "ETHIOPIC": "am",
    "DEVANAGARI": "hi mr ne sa", "BENGALI": "bn as", "GURMUKHI": "pa", "GUJARATI": "gu", "ORIYA": "or",
    "TAMIL": "ta", "TELUGU": "te", "KANNADA": "kn", "MALAYALAM": "ml", "SINHALA": "si",
    "THAI": "th", "LAO": "lo", "KHMER": "km", "MYANMAR": "my", "TIBETAN": "bo",
    "HANGUL": "ko", "HIRAGANA KATAKANA CJK": "ja", "CJK": "zh zh-TR yue",
    "": "sr az uz tk ku mn",  # two scripts: no check
}.items() for code in codes.split()}
_NO_SPACES = {"CJK", "HIRAGANA", "KATAKANA", "THAI", "LAO", "KHMER", "MYANMAR", "TIBETAN"}


def _scripts(text: str) -> list[str]:
    """The script of each letter: "LATIN", "HANGUL"."""
    return [unicodedata.name(c, "?").split()[0] for c in text if c.isalpha()]


def _words(text: str) -> int:
    """How many words, about. Two letters are a word where people write no spaces."""
    return max(sum(any(map(str.isalpha, word)) for word in text.split()),
               sum(script in _NO_SPACES for script in _scripts(text)) // 2)


_SAME_WORDS = 0.85   # how alike a translation and the typed words are when these already were in that language
_SAME_SECOND = 0.6   # enough for the second language, when most words are the same too
_IN_EVERY_LANGUAGE = re.compile(_TAG.pattern + r"|\d+|vrchat", re.I)  # names and numbers


def same_language(typed: str, answer: str, second: bool = False) -> bool:
    """Whether the typed words already were in the language of the answer. Then the person's own spelling stays.

    `second`: the answer is only extra help, so a slightly different text is good enough.
    """
    # Without names: "nein, Night_Fox2" is not English, but most letters of "no, Night_Fox2" are the same.
    typed, answer = (" ".join(_IN_EVERY_LANGUAGE.sub(" ", text.casefold()).split()) for text in (typed, answer))
    words, others = (re.findall(r"\w+", text) for text in (typed, answer))
    if _words(typed) < 3:  # "moment" and "momento" look alike too
        return words == others
    alike = SequenceMatcher(None, answer, typed, autojunk=False).ratio()
    if alike >= _SAME_WORDS or not second or alike < _SAME_SECOND:
        return alike >= _SAME_WORDS
    # Slang is written out in the answer, so less must do. But "Sehr lang" and "Very long" look alike too.
    return 2 * sum(word in others for word in words) > len(words)


# ---- Rules for answers -------------------------------------------------------

_LOOP = re.compile(r"(.{1,24}?)\1{5,}")


def _protect(text: str, kind: str = "caption", words: MyWords | None = None) -> tuple[str, list[str]]:
    """Protect codes and names from extra digits or spelling changes. Only typed words have slang:
    in the captions "B4" is a room."""
    tags = []

    def keep(name: str) -> str:
        tags.append(name)
        return f"[X{len(tags)}]"

    def mark(m: re.Match) -> str:
        word = _SLANG.get(m[0].lower())
        place = len(m[0]) == 2 and (m[0][0].isupper() or _PLACE.search(m.string[:m.start()]))
        if word and kind == "reply" and not place:
            return word
        if _COUNT.fullmatch(m[0]):
            return m[0]
        return keep(m[0])

    def ordinary(part: str) -> str:
        part = _CODE.sub(lambda m: "".join(str(_DIGITS.index(x)) for x in m[0].lower().split()), part)
        return _TAG.sub(mark, part)

    # Never pass the placeholders for a person's names through the gamer tag or slang rules.
    parts, start = [], 0
    if words:
        for match in words.protected.matches(text):
            parts.extend((ordinary(text[start:match.start()]), keep(match[0])))
            start = match.end()
    return "".join([*parts, ordinary(text[start:])]), tags


def _restore(source: str, prepared: str, tags: list[str], code: str, answer: dict,
             kind: str = "caption") -> str | None:
    """None always means use the existing words. Never display partial output."""
    choice = answer["choices"][0]
    if choice.get("finish_reason") != "stop":
        return None
    raw = choice["message"]["content"]
    if not isinstance(raw, str) or "\ufffd" in raw or "<|" in raw:
        return None
    line = " ".join(raw.split())
    out = line
    if kind != "caption" and "\n" in source.strip():
        out = "\n".join(" ".join(each.split()) for each in raw.strip().splitlines())
    # Chinese, Japanese and Korean need two or three times fewer letters.
    size = len(source) + 2 * sum(c >= "\u2e80" for c in source)
    if not re.search(r"\w", line) or len(line) > max(48, 4 * size + 12):
        return None
    if line.casefold().startswith(("here is the translation", "the translation is", "translate the following text")):
        return None
    if _LOOP.search(line) and not _LOOP.search(" ".join(source.split())):
        return None
    words = _words(_MARKER.sub("", prepared))
    if kind == "caption" and words > 3 and line.casefold() == " ".join(source.split()).casefold():
        return None
    # "lol" or "VRChat" may stay as it is, but nothing else in the wrong letters.
    needed = _SCRIPTS.get(code, ["LATIN"])
    if needed and not set(needed).intersection(_scripts(_MARKER.sub("", line))):
        kept = set(re.findall(r"\w+", (source + " " + prepared).casefold()))
        if words > 2 or not kept.issuperset(re.findall(r"\w+", line.casefold())):
            return None
    # The order can change in another language, but every name must be there once.
    if sorted(_MARKER.findall(line)) != sorted(f"[X{i+1}]" for i in range(len(tags))):
        return None
    if not _same_numbers(_MARKER.sub(" ", prepared), _MARKER.sub(" ", line)):
        return None
    out = _MARKER.sub(lambda m: tags[int(m[0][2:-1]) - 1], out)
    # A translation may soften strong language. Include the untouched line when that happens.
    # Not in a reply: the person knows what they typed, and it goes to other people.
    if kind == "caption" and _STRONG.search(source) and not all(word in out for word in _STRONG.findall(source)):
        out += "  [" + source + "]"
    return out


def without_source(source: str, result: str) -> str:
    """The translation without the English line that _restore added to it."""
    return result.removesuffix("  [" + source + "]") if _STRONG.search(source) else result


def public_translation(source: str, result: str) -> str:
    """Do not send a second full copy of the English line to the public chatbox."""
    suffix = "  [" + source + "]"
    if result.endswith(suffix) and _STRONG.search(source):
        return result.removesuffix(suffix) + " [" + " ".join(_STRONG.findall(source)) + "]"
    return result


def wordless(text: str) -> bool:
    """Only emoji, numbers or a smile: the same in every language."""
    return not any(map(str.isalpha, _FACE.sub("", text)))


class Translator:
    """Gives None on failure, even while the server starts, restarts or stops."""

    def __init__(self, root: Path, status: Callable[[str, str], None], safe: bool = False,
                 engine: str = engines.VULKAN) -> None:
        self.root = root
        self.my_words: MyWords | None = None
        self._engine = engine
        self._failed = ""  # the engine that did not work, so Vulkan does it
        self._worked = False  # since the last start of the server
        self._status = status
        self._safe = safe
        self._stop = threading.Event()
        self._ready = False
        self._wake = threading.Condition()  # guards the lanes, _ready and _process
        self._lanes: dict[str, deque[_Request]] = {kind: deque() for kind in _LANES}
        self.took: Callable[[float], None] = lambda seconds: None  # hears how long each request took
        self.live_seconds = 0.3  # how long live words take now, about. Without the waiting for others
        self._thread: threading.Thread | None = None
        self._process: subprocess.Popen | None = None
        self._key = ""
        self._port = 0

    def start(self, download: bool = False) -> None:
        if self._thread:
            return
        ctypes.windll.kernel32.SetErrorMode(0x8003)
        self._thread = threading.Thread(target=self._run, args=(download,), daemon=True,
                                        name="caption-translator")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._wake:
            self._ready = False
            process = self._process
            self._wake.notify_all()
        if process is not None and process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(2)
        self._answer_all()

    @property
    def ready(self) -> bool:
        return self._ready and not self._stop.is_set()

    def submit(self, text: str, language: str, done: Callable[[str | None], None], kind: str = "caption",
               extra: bool = False) -> bool:
        """Never block the speech thread. Each accepted text has exactly one callback, perhaps at once.

        `extra`: a text that already goes to its first language, so this one waits for the others.
        False means that the text was not accepted. Then there is no callback.
        """
        name = kind + "+" * extra
        if (not text.strip() or len(text) > 1200 or _MARKER.search(text) or language not in CAPTION_LANGUAGES
                or name not in _LANES or self._stop.is_set()):
            return False
        if kind not in ("caption", "live") and wordless(text):
            self._complete(done, text)
            return True
        dropped = None
        with self._wake:
            if not self.ready:
                return False
            lane, rule = self._lanes[name], _LANES[name]
            if len(lane) >= rule.size:
                if not rule.drops:
                    return False
                dropped = lane.popleft()
            lane.append(_Request(time.monotonic(), text, language, done, kind, name))
            self._wake.notify()
        if dropped:
            self._complete(dropped.done, None)
        return True

    def _next(self) -> _Request | None:
        """The next request, or None after a short wait, so that the end of the server is noticed."""
        with self._wake:
            if not any(self._lanes.values()):
                self._wake.wait(0.15)
            return next((lane.popleft() for lane in self._lanes.values() if lane), None)

    def _answer_all(self) -> None:
        """Every accepted request gets its callback, also when the server is gone."""
        with self._wake:
            waiting = [request for lane in self._lanes.values() for request in lane]
            for lane in self._lanes.values():
                lane.clear()
        for request in waiting:
            self._complete(request.done, None)

    def _tell(self, state: str, message: str) -> None:
        if not self._stop.is_set():
            self._status(state, message)

    def _run(self, download: bool) -> None:
        failures = crashes = 0
        while not self._stop.is_set():
            try:
                if not files.prepare(self.root, self._tell, self._stop, download=download):
                    return
                download = False
                if self._stop.is_set():
                    return
                self._engine = engines.usable(self.root, self._engine)
                self._tell("waiting", "Starting the translator.")
                started = time.monotonic()
                self._worked = False
                try:
                    self._serve()
                finally:
                    if time.monotonic() - started > 120:
                        failures = 0
            except Exception as error:
                # Never log a response, request, command line or a caption: only the kind of problem.
                if not self._stop.is_set():
                    log.warning("the translator stopped (%s)", type(error).__name__)
            finally:
                with self._wake:
                    self._ready = False
                    self._process = None
                self._answer_all()
            if self._stop.is_set():
                return
            failures += 1
            if self._engine != engines.VULKAN:
                crashes += 1        # also when hours are between them
                if crashes >= 2 or not self._worked:
                    log.warning("%s did not work for the translator, so it uses Vulkan", engines.name(self._engine))
                    self._failed, self._engine, failures = self._engine, engines.VULKAN, 0
                    continue
            if failures >= 3:
                self._tell("error", "The translator could not start. "
                           "Try closing a game to free graphics memory, then try again.")
                return
            self._tell("waiting", "Restarting the translator.")
            self._stop.wait(failures)

    @staticmethod
    def _complete(done: Callable, result: str | float | None) -> None:
        try:
            done(result)
        except Exception:
            # A closed window or output must not kill the worker.
            pass

    @staticmethod
    def _device(exe: Path, env: dict[str, str]) -> str:
        """Prefer a discrete card on a PC with several graphics chips."""
        other = exe.parent.name in engines.ENGINES
        try:
            listing = subprocess.run([str(exe), "--list-devices"], cwd=exe.parent, env=env,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     creationflags=subprocess.CREATE_NO_WINDOW, timeout=60 if other else 12)
        except subprocess.TimeoutExpired:
            raise OSError("the list of graphics cards did not come") from None
        memory = {c.name: c.memory for c in pc.cards()}
        devices = re.findall(r"((?:Vulkan|ROCm|CUDA)[0-9]+): (.+?) \(([0-9]+) MiB, ([0-9]+) MiB free\)",
                             listing.stdout.decode("utf-8", "replace"))
        if not devices:
            if other:
                raise OSError("no graphics card for this engine")
            return "Vulkan0"

        def rank(device):
            _, name, size, free = device
            return (memory.get(name, 0) >= pc.GB, int(free), int(size))
        return max(devices, key=rank)[0]

    def _serve(self) -> None:
        exe = engines.folder(self.root, self._engine) / "llama-server.exe"
        model = files.model_path(self.root)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self._port = probe.getsockname()[1]
        self._key = secrets.token_hex(32)
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("LLAMA_", "GGML_", "HF_"))}
        env.update(DISABLE_LAYER_AMD_SWITCHABLE_GRAPHICS_1="1", DISABLE_LAYER_NV_OPTIMUS_1="1")
        if self._safe:
            env.update(GGML_VK_DISABLE_COOPMAT="1", GGML_VK_DISABLE_COOPMAT2="1")
        # Do not use a cloud model, a browser interface, saved prompts or the speaker's text in logs.
        device = self._device(exe, env)
        if self._stop.is_set():
            return
        env["LLAMA_API_KEY"] = self._key
        args = [str(exe), "-m", model.name, "--alias", "translate", "--host", "127.0.0.1",
                "--port", str(self._port), "--device", device, "--offline", "--log-disable",
                "--no-ui", "--no-agent", "--no-slots", "--no-cache-prompt", "--cache-ram", "0",
                "--no-mmproj", "--no-chat-input-special", "--parallel", "1", "--ctx-size", "2048",
                "--threads", "4", "-ngl", "all", "--split-mode", "none", "--jinja"]
        if self._safe:
            args += ["--flash-attn", "off"]
        job = _TiedProcesses()
        process = None
        try:
            process = subprocess.Popen(args, cwd=model.parent, env=env, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       creationflags=subprocess.CREATE_NO_WINDOW)
            job.add(process)
            with self._wake:
                self._process = process
            limit = time.monotonic() + 120
            while not self._stop.is_set() and process.poll() is None:
                if time.monotonic() >= limit:
                    return
                if self._healthy():
                    break
                self._stop.wait(0.15)
            else:
                return
            # Check the authenticated endpoint before the first caption.
            self._request("/v1/models", timeout=3)
            # A fixed warm-up absorbs first-use shader compilation before real captions arrive.
            self._translate("Welcome back!", "fr", timeout=45)
            with self._wake:
                self._ready = not self._stop.is_set()
            self._worked = True
            log.info("the translator is ready with %s", engines.name(self._engine))
            self._tell("ready", "The translator is ready." + (
                f" It uses {engines.name(self._engine)}." if self._engine != engines.VULKAN else
                f" It uses Vulkan, because {engines.name(self._failed)} did not work." if self._failed else ""))
            self._work(process)
        finally:
            job.close()
            if process is not None:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=3)

    def _request(self, path: str, payload: dict | None = None, timeout: float = 2.5) -> dict:
        connection = http.client.HTTPConnection("127.0.0.1", self._port, timeout=timeout)
        try:
            headers = {"Content-Type": "application/json", "Authorization": "Bearer " + self._key}
            connection.request("GET" if payload is None else "POST", path,
                               None if payload is None else json.dumps(payload).encode(), headers)
            reply = connection.getresponse()
            if reply.status != 200:
                raise ValueError("Translator unavailable")
            data = json.loads(reply.read(65536))
            if not isinstance(data, dict):
                raise ValueError("Invalid response")
            return data
        finally:
            connection.close()

    def _healthy(self) -> bool:
        try:
            return self._request("/health", timeout=1).get("status") == "ok"
        except (OSError, ValueError, http.client.HTTPException):
            return False

    def _alive(self, process: subprocess.Popen) -> bool:
        """After a failed request: give a crashed server a moment to end, and a busy one three chances."""
        for _ in range(3):
            if self._stop.wait(0.1) or process.poll() is not None:
                return False
            if self._healthy():
                return True
        return False

    def _work(self, process: subprocess.Popen) -> None:
        """Answer requests until the server ends or does not work any more."""
        bad = 0  # failed requests in a row
        while not self._stop.is_set() and process.poll() is None:
            request = self._next()
            if request is None:
                continue
            result = seconds = None
            live = request.kind == "live"
            begin = time.perf_counter()
            try:
                if time.monotonic() - request.since <= _LANES[request.lane].wait:
                    # The same request as for a finished line, so that its answer can be used for that line too.
                    result = self._translate(request.text, request.language, "caption" if live else request.kind,
                                             _LIVE_SECONDS if live else 0)
                    seconds = time.perf_counter() - begin
                    bad = 0
                    if live:
                        self._took_live(seconds)
            except Exception as error:
                # A late answer for live words says only that the graphics card is busy.
                late = live and isinstance(error, TimeoutError)
                bad += not late
                if live:
                    self._took_live(_LIVE_SECONDS)
                if late:
                    continue  # after `finally`, which answers with None
                if not self._stop.is_set():
                    log.warning("a translation failed (%s)", type(error).__name__)
            finally:
                self._complete(request.done, None if self._stop.is_set() else result)
                del request, result
            if seconds is not None:
                self._complete(self.took, seconds)
            # One slow answer is no reason for a new server, which would take many seconds.
            if bad and (bad >= _BAD_IN_A_ROW or not self._alive(process)):
                raise ConnectionError

    def _took_live(self, seconds: float) -> None:
        self.live_seconds += 0.3 * (min(seconds, _LIVE_SECONDS) - self.live_seconds)

    def _translate(self, text: str, language: str, kind: str = "caption", timeout: float = 0) -> str | None:
        prepared, tags = _protect(text, kind, self.my_words)
        if tags and not re.search(r"\w", _MARKER.sub("", prepared)):
            return text
        if language in _CHINESE_PROMPT:
            prompt = f"将以下文本翻译为{_CHINESE_PROMPT[language]}，注意只需要输出翻译后的结果，不要额外解释：\n\n{prepared}"
        else:
            prompt = (f"Translate the following text into {CAPTION_LANGUAGES[language]}. "
                      "Note that you should only output the translated result without any additional explanation:"
                      f"\n\n{prepared}")
        data = self._request("/v1/chat/completions", {
            "model": "translate", "messages": [{"role": "user", "content": prompt}],
            "temperature": 0, "top_p": 0.6, "top_k": 20, "repeat_penalty": 1.05,
            # Khmer, Lao and Odia need more than two tokens for each English letter.
            "max_tokens": min(1024, max(128, len(text) * 4)), "cache_prompt": False, "stream": False,
        }, timeout or _ANSWER_SECONDS)
        return _restore(text, prepared, tags, language, data, kind)
