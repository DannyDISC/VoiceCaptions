"""The AI voices, without the big files: the voice program is a stand-in. Nothing plays and nothing is downloaded."""

from __future__ import annotations

import ctypes
import os
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "libs"), str(ROOT), str(ROOT / "tests")]
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import numpy as np  # noqa: E402

import test_app  # noqa: E402
import test_ui  # noqa: E402
import test_voice  # noqa: E402
from voicecaptions import ai_voice, app, pc, voice  # noqa: E402
from voicecaptions import translation_files as files  # noqa: E402
from voicecaptions.events import AiVoiceState, VoiceState  # noqa: E402
from voicecaptions.languages import AI_VOICES, CAPTION_LANGUAGES, choose, voices_for  # noqa: E402
from voicecaptions.settings import Settings  # noqa: E402

ctypes.windll.kernel32.SetErrorMode(3)
RATE = 44100
wait_for = test_voice.wait_for


def tone(seconds: float) -> np.ndarray:
    return (np.sin(np.arange(int(seconds * RATE)) / 9) * 0.3).astype(np.float32)


def quiet(seconds: float) -> np.ndarray:
    return np.zeros(int(seconds * RATE), np.float32)


def install(root: Path, *keys: str) -> None:
    """Files with the right size that take no room on the disk are not possible everywhere, so the sizes change."""
    (files.runtime_dir(root)).mkdir(parents=True, exist_ok=True)
    (files.runtime_dir(root) / "llama-server.exe").touch()
    (root / "models").mkdir(exist_ok=True)
    for key in keys:
        for path in ai_voice._paths(root, key):
            path.write_bytes(b"x")


def small_models():
    """The same models with files of one byte."""
    return mock.patch.dict(ai_voice.MODELS, {key: replace(model, parts=tuple(replace(p, size=1) for p in model.parts))
                                             for key, model in ai_voice.MODELS.items()})


class PartsTest(unittest.TestCase):
    def test_every_language_has_its_samples(self) -> None:
        sentences = ai_voice.json.loads((ai_voice.SAMPLES / "sentences.json").read_text(encoding="utf-8"))
        self.assertEqual(set(sentences), set(AI_VOICES["zonos"].languages))
        self.assertTrue(all(len(text) > 5 for text in sentences.values()))
        for code in AI_VOICES["zonos"].languages:
            for who, _ in ai_voice.PEOPLE:
                self.assertGreater((ai_voice.SAMPLES / f"{who}_{code}.mp3").stat().st_size, 5000, code)
        for info in AI_VOICES.values():
            self.assertLessEqual(set(info.languages), set(CAPTION_LANGUAGES))
        self.assertEqual(set(AI_VOICES), set(ai_voice.MODELS))

    def test_the_words_in_the_window_are_right(self) -> None:
        for key, info in AI_VOICES.items():
            size = sum(part.size for part in ai_voice.MODELS[key].parts)
            self.assertIn(f"{size / 1e9:.1f} GB", info.download)
            self.assertIn(f"{len(info.languages)} languages", info.about)
            self.assertIn(f"{ai_voice.MODELS[key].memory / pc.GB:.1f} GB", info.about)
            for part in ai_voice.MODELS[key].parts:
                self.assertRegex(part.sha256, "^[0-9a-f]{64}$")
                self.assertTrue(part.url.startswith("https://huggingface.co/ggml-org/"))

    def test_voices_for_each_language(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with small_models():
            self.assertEqual(ai_voice.voices(root), [])
            install(root, "vox")
            self.assertEqual({v.ai for v in ai_voice.voices(root)}, {"big AI voice"})
            install(root, "zonos")
            found = ai_voice.voices(root) + test_voice.VOICES
            self.assertEqual(choose("de", found, []).id, "zonos:man:de")
            self.assertEqual(choose("de", found, ["vox:woman:de", "zonos:woman:fr"]).id, "vox:woman:de")
            self.assertEqual(choose("sw", found, []).id, "vox:man:sw")
            self.assertEqual({v.id for v in voices_for("zh-TR", found)}, {"t", *(f"{k}:{w}:zh" for k in AI_VOICES for w in ("man", "woman"))})
            self.assertIsNone(choose("lt", found, []))
            ai_voice.remove(root, "zonos")
            self.assertEqual({v.ai for v in ai_voice.voices(root)}, {"big AI voice"})

    def test_the_first_word_of_two_sentences(self) -> None:
        sound = np.concatenate([quiet(0.3), tone(0.4), quiet(0.3), tone(1.0), quiet(0.2)])
        part = ai_voice.first_part(sound, RATE)
        self.assertAlmostEqual(len(part) / RATE, 0.53, delta=0.05)
        self.assertGreater(np.abs(part).max(), 0.2)
        for bad in (np.concatenate([tone(1.5), quiet(0.5)]), quiet(1), tone(1), quiet(0)):   # no pause between the sentences
            self.assertIsNone(ai_voice.first_part(bad, RATE))

    def test_how_alike(self) -> None:
        self.assertEqual(ai_voice.alike("Hello, YOU!", "hello you"), 1)
        self.assertEqual(ai_voice.alike("はい。", "はい"), 1)
        self.assertLess(ai_voice.alike("Yes", "Which years?"), ai_voice.GOOD)
        self.assertLess(ai_voice.alike("Hello, how are you?", "감사합니다"), ai_voice.POOR)

    def test_another_rate(self) -> None:
        low = np.sin(2 * np.pi * 440 * np.arange(RATE) / RATE).astype(np.float32)
        new = ai_voice.resample(low, RATE)
        self.assertEqual(len(new), 16000)
        self.assertLess(np.abs(new - np.sin(2 * np.pi * 440 * np.arange(16000) / 16000)).max(), 0.01)


class DownloadTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.told: list[tuple[str, str]] = []
        self.got: list[str] = []
        self.stop = threading.Event()
        self.enterContext(small_models())
        self.enterContext(mock.patch.multiple(files, runtime_missing=lambda root, stop: ([], {}), _good=lambda *_: False,
                                              _download=self.fetch))

    def fetch(self, path, item, status, stop) -> None:
        files._check(stop)
        self.got.append(path.name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")

    def run_it(self) -> bool:
        return ai_voice.download(self.root, "zonos", lambda *news: self.told.append(news), self.stop)

    def test_gets_only_these_files(self) -> None:
        install(self.root)
        self.assertTrue(self.run_it())
        self.assertEqual(self.got, [ai_voice.MODELS["zonos"].model, ai_voice.MODELS["zonos"].decoder])
        self.assertEqual(self.told[-1][0], "ready")
        self.assertTrue(ai_voice.installed(self.root, "zonos"))
        self.assertFalse(ai_voice.installed(self.root, "vox"))

    def test_stop_and_problems(self) -> None:
        self.stop.set()
        self.assertFalse(self.run_it())
        self.assertEqual(self.told[-1][0], "missing")
        self.stop.clear()
        for error, words in ((files._Problem("It failed its safety check."), "safety check"), (TimeoutError(), "internet"),
                             (PermissionError(r"C:\Users\Somebody"), "free space")):
            with (self.subTest(words), mock.patch.object(files, "_download", side_effect=error),
                  self.assertLogs("voicecaptions.ai_voice", "WARNING") as log):
                self.assertFalse(self.run_it())
                self.assertEqual(self.told[-1][0], "error")
                self.assertIn(words, self.told[-1][1])
                self.assertNotIn("Somebody", str(log.output) + self.told[-1][1])


class SpeakTest(unittest.TestCase):
    """What the program asks the voice AI for, and what it does with the answers."""

    def setUp(self) -> None:
        self.ai = ai_voice.AiVoice(ROOT, "zonos")
        self.free = 12 * pc.GB
        self.started: list[bool] = []
        self.asked: list[tuple] = []
        self.sounds = lambda text: tone(1.0)

        def start(card: bool) -> None:
            self.started.append(card)
            self.ai.on_card = card
            self.ai._process = mock.Mock(poll=lambda: None)

        def ask(text, code, who, seed, limit, speed, timeout):
            self.asked.append((text, code, who, seed, speed))
            answer = self.sounds(text)
            if isinstance(answer, Exception):
                raise answer
            return answer
        self.enterContext(mock.patch.multiple(self.ai, _start=start, _ask=ask, _free=lambda: self.free))
        self.enterContext(mock.patch.object(pc, "has_vulkan", lambda: True))

    def test_the_best_of_a_few_tries(self) -> None:
        heard = iter(["Goodbye all", "Hello my old fried", "Hello my friend"])
        sound, rate = self.ai.speak("Hello my friend", "zonos:man:en", lambda *_: next(heard))
        self.assertEqual([a[3] for a in self.asked], [1, 2])          # the second one is good enough
        self.assertEqual(rate, RATE)
        self.asked.clear()
        self.assertRaises(ai_voice.Unusable, self.ai.speak, "Hello my friend", "zonos:man:en", lambda *_: "감사합니다")
        self.assertEqual(len(self.asked), 3)

    def test_a_short_word_gets_a_sentence_behind_it(self) -> None:
        self.sounds = lambda text: np.concatenate([tone(0.4), quiet(0.3), tone(1.0)]) if " " in text else tone(0.4)
        sound, _ = self.ai.speak("Yes", "zonos:woman:en", lambda *_: "Yes.")
        self.assertLess(len(sound) / RATE, 0.6)
        self.assertRegex(self.asked[0][0], r"^Yes\. .{10,}")
        self.sounds = lambda text: tone(1.4)                            # no pause: then the word alone
        self.asked.clear()
        self.ai.speak("Yes", "zonos:woman:en", lambda *_: "Yes")
        self.assertEqual(self.asked[-1][0], "Yes.")

    def test_numbers_and_a_speech_ai_that_does_not_run(self) -> None:
        for text, heard in (("It costs 3 euros and 50 cents", "three fifty"), ("Hello my friend", None)):
            self.asked.clear()
            self.ai.speak(text, "zonos:man:en", lambda *_: heard)
            self.assertEqual(len(self.asked), 1)

    def test_slower(self) -> None:
        self.ai.speak("Hello my friend", "zonos:man:en", lambda *_: None, slow=True)
        self.assertEqual(self.asked[0][4], 0.8)

    def test_where_it_runs(self) -> None:
        self.ai.start()
        self.ai.start()
        self.assertEqual(self.started, [True])
        self.free = 0.2 * pc.GB                     # a game took the rest
        self.ai.start()
        self.assertEqual(self.started, [True, False])
        self.free = 15 * pc.GB                      # it does not go back and forth
        self.ai.stop()
        self.ai.start()
        self.assertEqual(self.started[-1], False)
        for free in (4 * pc.GB, None):
            other = ai_voice.AiVoice(ROOT, "vox")
            with mock.patch.object(other, "_free", lambda: free):
                self.assertRaisesRegex(ai_voice.Unusable, "memory", other.start)

    def test_a_crash_on_the_graphics_card(self) -> None:
        def crash(text):
            if self.ai.on_card:
                self.ai._process.poll = lambda: 1
                return ConnectionError()
            return tone(1.0)
        self.sounds = crash
        with self.assertLogs("voicecaptions.ai_voice", "WARNING"):
            self.ai.speak("Hello my friend", "zonos:man:en", lambda *_: None)
        self.assertEqual(self.started, [True, False])

    def test_the_end_comes_in_the_middle(self) -> None:
        def closed(text):
            self.ai.close()
            return ConnectionError()
        self.sounds = closed
        self.assertRaises(ai_voice.Unusable, self.ai.speak, "Hello my friend", "zonos:man:en", lambda *_: None)
        self.assertRaises(ai_voice.Unusable, self.ai.start)


class ProgramTest(unittest.TestCase):
    def test_the_command_keeps_the_words_on_this_pc(self) -> None:
        ai = ai_voice.AiVoice(ROOT, "zonos", safe=True)
        for card in (True, False):
            with (mock.patch.object(ai_voice.subprocess, "Popen") as popen, mock.patch.object(ai_voice, "_TiedProcesses"),
                  mock.patch.object(ai_voice.Translator, "_device", return_value="Vulkan1"),
                  mock.patch.object(ai, "_healthy", return_value=True), mock.patch.object(ai, "_ask"),
                  mock.patch.dict(os.environ, {"LLAMA_ARG_HOST": "0.0.0.0"})):
                ai._start(card)
            args, env = popen.call_args.args[0], popen.call_args.kwargs["env"]
            self.assertEqual(args[args.index("--host") + 1], "127.0.0.1")
            self.assertLessEqual({"--offline", "--log-disable", "--no-ui"}, set(args))
            self.assertEqual(args[args.index("--device") + 1], "Vulkan1" if card else "none")
            self.assertEqual(args[args.index("--threads") + 1], "1" if card else "4")
            self.assertNotIn("LLAMA_ARG_HOST", env)
            self.assertEqual(len(env["LLAMA_API_KEY"]), 64)
            self.assertNotIn(env["LLAMA_API_KEY"], args)
            self.assertEqual(env["GGML_VK_DISABLE_COOPMAT"], "1")
            self.assertTrue(popen.call_args.kwargs["creationflags"] & 0x08000000)     # no window


class TypedAiVoiceTest(test_voice.SpeakingTest):
    """The voice thread with AI voices. Also runs its tests with the voices of Windows again."""

    def setUp(self) -> None:
        self.fails: dict[str, str] = {}
        self.log: list[tuple] = []
        test = self

        class Ai:
            ready = "The AI voice is ready."

            def __init__(self, root, key, safe, engine="vulkan"):
                self.key, self.runs, self.on_card = key, False, True

            def start(self):
                if test.fails.get(self.key):
                    raise ai_voice.Unusable(test.fails[self.key])
                test.log.append(("start", self.key)) if not self.runs else None
                self.runs = True

            def speak(self, text, id, check, slow):
                self.start()
                test.log.append((id, text, slow))
                return test_voice.TONE, 16000

            def stop(self):
                if self.runs:
                    test.log.append(("stop", self.key))
                self.runs = False

            close = stop
        self.ai_voices: list = []
        self.enterContext(mock.patch.multiple(ai_voice, AiVoice=Ai, voices=lambda root: list(self.ai_voices)))
        super().setUp()

    def restart(self, *keys: str, **settings) -> None:
        self.voice.stop()
        with small_models(), tempfile.TemporaryDirectory() as folder:
            install(Path(folder), *keys)
            real = [ai_voice.Voice(f"{k}:{w}:{c}", n, c, w == "woman", AI_VOICES[k].name) for k in keys
                    for w, n in ai_voice.PEOPLE for c in ("en", "de", "ko")]
        self.ai_voices = real
        self.states.clear()
        self.voice = voice.TypedVoice(Settings(**settings), self.states.append, self.news.append, ROOT)
        self.addCleanup(self.voice.stop)
        self.assertTrue(wait_for(lambda: self.states))

    def test_the_ai_speaks(self) -> None:
        self.restart("zonos", voice_slow=True)
        self.assertTrue(wait_for(lambda: self.states[-1].ai.startswith("The AI voice is ready")))   # before any words
        self.assertEqual(self.end_of("Hello you").text, "Spoken by Milo, 1 s")
        self.assertEqual(self.log, [("start", "zonos"), ("zonos:man:en", "Hello you", True)])
        self.voice.stop()
        self.assertEqual(self.log[-1], ("stop", "zonos"))

    def test_another_voice_when_the_ai_cannot(self) -> None:
        self.fails["zonos"] = "the words were not clear"
        self.restart("zonos")
        self.assertEqual(self.end_of("Hello you").text, "Spoken by George, 1 s")
        self.assertIn("could not say this clearly", self.end_of("Hallo", "de").text)     # no Windows voice for it

    def test_too_little_memory_for_the_big_one(self) -> None:
        self.fails["vox"] = "not enough free graphics memory"
        self.restart("zonos", "vox", voices=["vox:woman:en"])
        for _ in range(3):
            self.assertEqual(self.end_of("Hello you").text, "Spoken by Milo, 1 s")
        self.assertEqual([entry for entry in self.log if entry[0] == "start"], [("start", "zonos")])   # not again and again

    def test_it_rests_and_wakes(self) -> None:
        with mock.patch.object(voice, "IDLE", 0.05):
            self.restart("zonos")
            self.assertTrue(wait_for(lambda: self.log[-1:] == [("stop", "zonos")]))
            self.assertIn("rests", self.states[-1].ai)
        self.voice.typing()
        self.assertTrue(wait_for(lambda: self.log[-1] == ("start", "zonos")))
        self.assertEqual(self.end_of("Hello you").state, "done")

    def test_a_strange_error_does_not_end_the_voice(self) -> None:
        with mock.patch.object(voice.TypedVoice, "_start_ai", side_effect=KeyError), self.assertLogs("voicecaptions.voice", "WARNING"):
            self.restart("zonos")
            self.assertEqual(self.end_of("Hello you").state, "done")

    def test_a_windows_voice_ends_the_ai(self) -> None:
        self.restart("zonos")
        self.assertTrue(wait_for(lambda: self.log))
        self.voice.set(Settings(voices=["h"]))
        self.assertTrue(wait_for(lambda: self.log[-1] == ("stop", "zonos")))
        self.assertEqual(self.end_of("Hello you").text, "Spoken by Hazel, 1 s")


class ControllerTest(test_voice.ControllerTest):
    def news(self) -> list[AiVoiceState]:
        return [call.args[0] for call in self.bridge.ai_voice.emit.call_args_list]

    def test_download_stop_and_delete(self) -> None:
        with mock.patch.object(ai_voice, "installed", return_value=False):
            self.controller.start()
            self.settle()
        self.assertEqual(self.news()[:2], [AiVoiceState("zonos"), AiVoiceState("vox")])     # then the graphics engines
        here, asked = set(), []

        def download(root, key, status, stop):
            asked.append(key)
            status("checking", "Checking")
            self.assertTrue(stop.wait(5))
            here.add(key)
            status("ready", "")
        with (mock.patch.object(ai_voice, "download", download), mock.patch.object(ai_voice, "remove", lambda root, key: here.remove(key)),
              mock.patch.object(ai_voice, "installed", lambda root, key: key in here)):
            self.controller.ai_voice_files("zonos", "download")
            self.controller.ai_voice_files("zonos", "download")
            self.controller.ai_voice_files("zonos", "remove")                # not while it is downloaded
            self.assertTrue(wait_for(lambda: self.news()[-1] == AiVoiceState("zonos", "downloading", "Checking")))
            self.controller.ai_voice_files("zonos", "stop")
            self.assertTrue(wait_for(lambda: self.news()[-1] == AiVoiceState("zonos", "ready")))
            self.assertTrue(wait_for(lambda: self.voice.look.called))
            self.assertEqual(asked, ["zonos"])
            self.controller.ai_voice_files("zonos", "remove")
            self.settle()
            self.assertEqual(here, set())
            self.voice.stop.assert_called_once_with()
            self.assertEqual(self.made.call_count, 2)

    def test_the_speech_ai_hears_the_voice(self) -> None:
        sound = np.zeros(4410, np.float32)
        self.controller._engine = None
        self.assertIsNone(self.controller._hear_voice(sound, 44100, "en"))
        engine = self.controller._engine = mock.Mock(ready=True, fast=False)
        engine.translate.return_value.text = "Hello"
        self.assertEqual(self.controller._hear_voice(sound, 44100, "en"), "Hello")
        self.assertEqual(len(engine.translate.call_args.args[0]), 1600)
        self.assertEqual(engine.translate.call_args.kwargs["english"], False)
        engine.fast = True
        self.assertIsNone(self.controller._hear_voice(sound, 44100, "ka"))
        self.assertEqual(self.controller._hear_voice(sound, 44100, "no"), "Hello")
        self.assertIsNone(self.controller._hear_voice(sound, 44100, "xx"))
        self.controller._engine = None


class WindowTest(test_ui.WindowCase):
    def test_the_buttons_of_an_ai_voice(self) -> None:
        window = self.make(voice=True, vrchat=True)
        pressed = []
        window.ai_voice.connect(lambda *what: pressed.append(what))
        box = window.settings_page.ai_voices["zonos"]
        self.assertIn("2.0 GB", box.about.text())
        for state, message, button in (("missing", "", "Download"), ("downloading", "5% downloaded.", "Stop the download"),
                                       ("error", "Try again.", "Download"), ("ready", "", "Delete these files")):
            window.show_ai_voice(AiVoiceState("zonos", state, message))
            self.assertEqual(box.button.text(), button)
            self.assertIn(message, box.state.text())
            box.button.click()
        self.assertEqual(pressed, [("zonos", "download"), ("zonos", "stop"), ("zonos", "download"), ("zonos", "remove")])
        window._change("voice", False)
        self.assertTrue(box.isHidden())

    def test_the_chosen_ai_voice(self) -> None:
        window = self.make(voice=True, vrchat=True)
        page = window.settings_page
        milo = ai_voice.Voice("zonos:man:en", "Milo", "en", False, "fast AI voice")
        window.show_voice_state(VoiceState("ok", (milo, *test_voice.VOICES), "Cable", "", "The AI voice is ready."))
        self.assertEqual(page.voice.note, "English: \u2068Milo\u2069, man, fast AI voice")
        self.assertIn("The AI voice is ready.", page.voice_text.text())
        self.assertFalse(page.switches["voice_slow"].isHidden())
        window._change("voices", ["g"])
        page._show_voice()
        self.assertTrue(page.switches["voice_slow"].isHidden())


del test_voice.SpeakingTest, test_voice.ControllerTest      # their tests run once here, as part of the classes above
if __name__ == "__main__":
    unittest.main()
