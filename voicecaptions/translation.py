"""Optional offline translator. One worker owns one local server and a short queue of finished text."""

from __future__ import annotations

import ctypes
import http.client
import json
import logging
import os
import queue
import re
import secrets
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from . import pc, translation_files as files
from .languages import CAPTION_LANGUAGES
from .speech import _TiedProcesses

log = logging.getLogger("voicecaptions.translation")

_DIGITS = "zero one two three four five six seven eight nine".split()
_DIGIT = "(?:" + "|".join(_DIGITS) + ")"
_CODE = re.compile(rf"\b{_DIGIT}(?:\s+{_DIGIT}){{2,}}\b", re.I)
# Preserve gamer tags with both digits and letters. Avoid changing ordinary numbers into names.
_TAG = re.compile(r"\b(?=[A-Za-z0-9_]*[A-Za-z])(?=[A-Za-z0-9_]*[0-9])[A-Za-z0-9_]+\b")
_NUMBER = re.compile(r"[0-9]+")
_MARKER = re.compile(r"\[X[0-9]+\]")
# These words can be toned down by the model. Keep the speaker's wording visible.
_STRONG = re.compile(
    r"\b(?:(?:mother)?fuck\w*|(?:bull|horse|dog)?shit\w*|bitch\w*|cunt\w*|assholes?|"
    r"bastards?|dicks?|piss\w*|damn\w*|goddamn\w*|ass|crap|hell|twats?|wankers?|bollocks)\b", re.I)
# English is already on the screen while a line waits, so a slow graphics card gets time to finish.
# A request that takes longer than this ends the server and starts a new one.
_ANSWER_SECONDS = 8.0
_WAIT_SECONDS = 5.0   # older lines in the queue stay in English
_LOOP = re.compile(r"(.{1,24}?)\1{5,}")
_SCRIPT = {"ko": re.compile("[가-힣]"), "ja": re.compile("[ぁ-ヿ一-鿿]"),
           "zh": re.compile("[一-鿿]"), "zh-TR": re.compile("[一-鿿]")}


def _protect(text: str) -> tuple[str, list[str]]:
    """Protect codes and names from extra digits or spelling changes."""
    text = _CODE.sub(lambda m: "".join(str(_DIGITS.index(x)) for x in m[0].lower().split()), text)
    tags = []

    def mark(m: re.Match) -> str:
        tags.append(m[0])
        return f"[X{len(tags)}]"

    return _TAG.sub(mark, text), tags


def _restore(source: str, prepared: str, tags: list[str], code: str, answer: dict) -> str | None:
    """None always means use the existing English caption. Never display partial output."""
    choice = answer["choices"][0]
    if choice.get("finish_reason") != "stop":
        return None
    raw = choice["message"]["content"]
    if not isinstance(raw, str) or "\ufffd" in raw or "<|" in raw:
        return None
    out = " ".join(raw.split())
    if not out or not re.search(r"\w", out) or len(out) > max(48, 4 * len(source) + 12):
        return None
    if out.casefold().startswith(("here is the translation", "the translation is", "translate the following text")):
        return None
    if _LOOP.search(out) or out.casefold() == source.casefold():
        return None
    if code in _SCRIPT and not _SCRIPT[code].search(out):
        return None
    if _MARKER.findall(out) != [f"[X{i+1}]" for i in range(len(tags))]:
        return None
    for i, value in enumerate(tags, 1):
        out = out.replace(f"[X{i}]", value)
    # Compare exact digits, including leading zeroes, after restoring gamer tags.
    expected = _NUMBER.findall(_MARKER.sub("", prepared))
    actual = _NUMBER.findall(_MARKER.sub("", " ".join(raw.split())))
    if expected and sorted(expected) != sorted(actual):
        return None
    # A translation may soften strong language. Include the untouched line when that happens.
    if _STRONG.search(source) and not all(word in out for word in _STRONG.findall(source)):
        out += "  [" + source + "]"
    return out


def public_translation(source: str, result: str) -> str:
    """Do not send a second full copy of the English line to the public chatbox."""
    suffix = "  [" + source + "]"
    if result.endswith(suffix) and _STRONG.search(source):
        return result.removesuffix(suffix) + " [" + " ".join(_STRONG.findall(source)) + "]"
    return result


class Translator:
    """Return English on failure, even while the server starts, restarts or stops."""

    def __init__(self, root: Path, language: str, status: Callable[[str, str], None],
                 safe: bool = False) -> None:
        self.root = root
        self.language = language
        self._status = status
        self._safe = safe
        self._stop = threading.Event()
        self._ready = False
        self._lock = threading.Lock()
        self._requests: queue.Queue[tuple[float, str, Callable]] = queue.Queue(4)
        self._thread: threading.Thread | None = None
        self._process: subprocess.Popen | None = None
        self._key = ""
        self._port = 0

    def start(self, download: bool = False) -> None:
        if self.language == "en" or self.language not in CAPTION_LANGUAGES or self._thread:
            return
        ctypes.windll.kernel32.SetErrorMode(0x8003)
        self._thread = threading.Thread(target=self._run, args=(download,), daemon=True,
                                        name="caption-translator")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            self._ready = False
            process = self._process
        if process is not None and process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(2)

    def submit(self, text: str, done: Callable[[str | None], None]) -> bool:
        """Never block the speech thread. Each accepted sentence has exactly one callback."""
        if not text or len(text) > 1200 or _MARKER.search(text):
            return False
        with self._lock:
            if self._ready and not self._stop.is_set():
                try:
                    self._requests.put_nowait((time.monotonic(), text, done))
                    return True
                except queue.Full:
                    pass
        return False

    def _tell(self, state: str, message: str) -> None:
        if not self._stop.is_set():
            self._status(state, message)

    def _run(self, download: bool) -> None:
        failures = 0
        while not self._stop.is_set():
            try:
                if not files.prepare(self.root, self._tell, self._stop, download=download):
                    return
                download = False
                if self._stop.is_set():
                    return
                self._tell("waiting", "Starting translation. English captions are on.")
                started = time.monotonic()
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
                with self._lock:
                    self._ready = False
                    self._process = None
                while not self._requests.empty():
                    _, _, done = self._requests.get_nowait()
                    self._complete(done, None)
            if self._stop.is_set():
                return
            failures += 1
            if failures >= 3:
                self._tell("error", "Translation could not start. English captions are on. "
                           "Try closing a game to free graphics memory, then try again.")
                return
            self._tell("waiting", "Restarting translation. English captions are on.")
            self._stop.wait(failures)

    @staticmethod
    def _complete(done: Callable, result: str | None) -> None:
        try:
            done(result)
        except Exception:
            # A closed window or output must not kill the worker.
            pass

    @staticmethod
    def _device(exe: Path, env: dict[str, str]) -> str:
        """Prefer a discrete Vulkan card on a PC with several graphics chips."""
        listing = subprocess.run([str(exe), "--list-devices"], cwd=exe.parent, env=env,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 creationflags=subprocess.CREATE_NO_WINDOW, timeout=12)
        memory = {c.name: c.memory for c in pc.cards()}
        devices = re.findall(r"(Vulkan[0-9]+): (.+?) \(([0-9]+) MiB, ([0-9]+) MiB free\)",
                             listing.stdout.decode("utf-8", "replace"))
        if not devices:
            return "Vulkan0"

        def rank(device):
            _, name, size, free = device
            return (memory.get(name, 0) >= pc.GB, int(free), int(size))
        return max(devices, key=rank)[0]

    def _serve(self) -> None:
        exe = files.runtime_dir(self.root) / "llama-server.exe"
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
            with self._lock:
                self._process = process
            limit = time.monotonic() + 120
            while not self._stop.is_set() and process.poll() is None:
                if time.monotonic() >= limit:
                    return
                try:
                    if self._request("/health", timeout=1).get("status") == "ok":
                        break
                except (OSError, ValueError, http.client.HTTPException):
                    pass
                self._stop.wait(0.15)
            else:
                return
            # Check the authenticated endpoint before the first caption.
            self._request("/v1/models", timeout=3)
            # A fixed warm-up absorbs first-use shader compilation before real captions arrive.
            self._translate("Welcome back!", timeout=45)
            with self._lock:
                self._ready = not self._stop.is_set()
            self._tell("ready", CAPTION_LANGUAGES[self.language] + " captions are ready.")
            while not self._stop.is_set() and process.poll() is None:
                try:
                    queued, text, done = self._requests.get(timeout=0.15)
                except queue.Empty:
                    continue
                result = None
                try:
                    if time.monotonic() - queued <= _WAIT_SECONDS:
                        result = self._translate(text)
                finally:
                    self._complete(done, None if self._stop.is_set() else result)
                    del text, done, result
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

    def _translate(self, text: str, timeout: float = _ANSWER_SECONDS) -> str | None:
        prepared, tags = _protect(text)
        prompt = (f"Translate the following text into {CAPTION_LANGUAGES[self.language]}. "
                  "Note that you should only output the translated result without any additional explanation:"
                  f"\n\n{prepared}")
        data = self._request("/v1/chat/completions", {
            "model": "translate", "messages": [{"role": "user", "content": prompt}],
            "temperature": 0, "top_p": 0.6, "top_k": 20, "repeat_penalty": 1.05,
            "max_tokens": min(512, max(64, len(text) * 2)), "cache_prompt": False, "stream": False,
        }, timeout)
        return _restore(text, prepared, tags, self.language, data)

