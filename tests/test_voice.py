"""The computer voice. Nothing is played: every sound device here is a pretend one."""

import ctypes
import os
import socket
import sys
import threading
import time
import unittest
from contextlib import nullcontext
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "libs"), str(ROOT), str(ROOT / "tests")]

import numpy as np  # noqa: E402

import test_app  # noqa: E402
import test_ui  # noqa: E402
from voicecaptions import app, languages, mic, voice  # noqa: E402
from voicecaptions.audio import _Device  # noqa: E402
from voicecaptions.events import Reply, Spoken, Voice, VoiceState  # noqa: E402
from voicecaptions.languages import CAPTION_LANGUAGES  # noqa: E402
from voicecaptions.settings import Settings  # noqa: E402

ctypes.windll.kernel32.SetErrorMode(3)

GEORGE, HAZEL = Voice("g", "George", "en-GB", False), Voice("h", "Hazel", "en-GB", True)
HORTENSE, HANHAN = Voice("z", "Hortense", "fr-FR", True), Voice("t", "Hanhan", "zh-TW", True)
VOICES = [GEORGE, HAZEL, HORTENSE, HANHAN]
CABLE = voice.Cable(_Device("p", "CABLE Input (VB-Audio Virtual Cable)", 0, 0),
                    _Device("r", "CABLE Output (VB-Audio Virtual Cable)", 0, 0), ("p", "16ch"))
TONE = (np.sin(np.arange(1600) / 5) * 0.3).astype(np.float32)


def wait_for(ready, seconds=5.0) -> bool:
    end = time.monotonic() + seconds
    while not ready() and time.monotonic() < end:
        time.sleep(0.01)
    return bool(ready())


class ChoiceTest(unittest.TestCase):
    def test_only_a_voice_of_the_same_language(self) -> None:
        self.assertEqual(languages.voices_for("en", VOICES), [GEORGE, HAZEL])
        self.assertEqual(languages.choose("en", VOICES, []), GEORGE)
        self.assertEqual(languages.choose("en", VOICES, ["z", "h"]), HAZEL)
        self.assertEqual(languages.choose("zh-TR", VOICES, []), HANHAN)
        for code in ("sw", "zh", "yue", "e", "de"):
            self.assertIsNone(languages.choose(code, VOICES, ["g"]), code)
        self.assertLessEqual(languages.WINDOWS_LANGUAGES, set(CAPTION_LANGUAGES))

    def test_letters_that_the_voice_leaves_out(self) -> None:
        self.assertEqual(voice.strange_words("Hello こんにちは friend", "en"), ["こんにちは"])
        self.assertEqual(voice.strange_words("OK VRChat グーグル 日本 ー", "ja"), [])
        self.assertEqual(voice.strange_words("Hej, 3 µm! Привет 👍", "sv"), ["Привет"])
        self.assertEqual(voice.strange_words("안녕 hello", "ko"), [])
        self.assertEqual(voice.strange_words("人々", "ja"), [])
        self.assertEqual(voice.strange_words("I am 𝓐𝓷𝓷", "en"), ["𝓐𝓷𝓷"])

    def test_always_equally_loud_without_silence(self) -> None:
        for strength in (0.1, 3.0):
            sound = voice.fit(np.concatenate([np.zeros(16000, np.float32), TONE * strength, np.zeros(16000, np.float32)]), 16000)
            self.assertLess(len(sound), 16000)
            self.assertFalse(sound[:3000].any())              # the start is not cut off in VRChat
            self.assertAlmostEqual(float(np.abs(sound).max()), 0.14, delta=0.02)
        self.assertIsNone(voice.fit(np.zeros(16000, np.float32), 16000))
        self.assertIsNone(voice.fit(np.zeros(0, np.float32), 16000))
        click = TONE.copy() * 0.05
        click[800] = 1.0
        self.assertLessEqual(float(np.abs(voice.fit(click, 16000)).max()), voice.PEAK + 0.001)

    def test_the_virtual_microphone(self) -> None:
        def device(name):
            return _Device(name, name, 0, 0)
        steam = device("Speakers (Steam Streaming Microphone)"), device("Mikrofon (Steam Streaming Microphone)")
        outputs = [device("Speakers (Realtek)"), steam[0], device("CABLE In 16ch (VB-Audio Virtual Cable)"), CABLE.play]
        inputs = [device("Microphone (Logi)"), steam[1], CABLE.record]
        for outs, ins, found in ((outputs, inputs, CABLE._replace(ways_in=(outputs[2].name, "p"))),
                                 (outputs[:3], inputs, voice.Cable(*steam, (steam[0].name,))),
                                 (outputs[:1], inputs, None), (outputs, inputs[:1], None)):
            with mock.patch.object(voice, "_output_devices", lambda: outs), mock.patch.object(voice, "_microphones", lambda: ins):
                self.assertEqual(voice.find_cable(), found)


class WindowsVoiceTest(unittest.TestCase):
    """The real voices of this PC. They only make sound in memory."""

    def test_speech_in_memory(self) -> None:
        with voice._com():
            voices = voice.list_voices()
            if not voices:
                self.skipTest("Windows has no voices here")
            self.assertTrue(all(each.name and each.id and "-" in each.language for each in voices))
            sound, rate = voice.make_speech("1, 2, 3 😀 \U0001F600", voices[0].id)
            self.assertGreater(len(sound), rate // 2)
            self.assertGreater(float(np.abs(sound).max()), 0.05)
            with self.assertRaises(OSError):
                voice.make_speech("Hello", "a voice that is gone")

    def test_broken_sound_files(self) -> None:
        for data in (b"", b"RIFF", b"RIFF0000WAVEdata\0\0\0\0", b"nonsense" * 9):
            with self.assertRaises(OSError):
                voice.read_wave(data)


class GameTest(unittest.TestCase):
    """With a pretend VRChat."""

    def ask(self, answers: dict[str, list[bytes]]) -> tuple[float | None, bool | None]:
        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:
                left = answers.get(self.path.rpartition("/")[2])
                data = (left.pop(0) if len(left) > 1 else left[0]) if left else b""
                self.send_response(200 if left else 404)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_) -> None:
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
            with mock.patch.object(voice, "_vrchat_ports", return_value=[server.server_port]):
                game = voice._Game()
                time.sleep(0.4)
                game.finish()
            server.shutdown()
        self.assertFalse(game.is_alive())
        return game.level, game.muted

    def test_answers(self) -> None:
        value = lambda text: b'{"VALUE":[' + text + b"]}"
        self.assertEqual(self.ask({"Voice": [value(b"0.0"), value(b"0.5"), value(b"0.0")], "MuteSelf": [value(b"false")]}),
                         (0.5, False))
        self.assertEqual(self.ask({"Voice": [value(b"0.0")], "MuteSelf": [value(b"true")]}), (0.0, True))
        for wrong in ({}, {"Voice": [b"nonsense"]}, {"Voice": [b"[]"]}, {"Voice": [value(b'"loud"')]}, {"Voice": [b"{}"]}):
            self.assertEqual(self.ask(wrong), (None, None))

    def test_ports(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as server:
            process = mock.Mock(exe="VRChat.exe")
            with mock.patch.object(voice, "_processes", return_value={os.getpid(): process}):
                self.assertIn(server.getsockname()[1], voice._vrchat_ports())
            with mock.patch.object(voice, "_processes", return_value={}):
                self.assertEqual(voice._vrchat_ports(), [])


class SpeakingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.states, self.news, self.played = [], [], []
        self.ear, self.stuck, self.default, self.default_mic = 0.3, False, "headset", "logi"
        self.voices, self.cable = list(VOICES), CABLE
        self.gate = threading.Event()
        self.gate.set()
        test = self

        class Output:
            def __init__(self, device, rate):
                test.assertEqual(device, test.cable.play)
                self.sound, self.closed = [], False
                test.played.append(self)

            def write(self, sound):
                if test.stuck:
                    return 0
                test.gate.wait(5)
                self.sound.append(sound[:4000])
                return len(sound[:4000])

            def waiting(self):
                return 5 if test.stuck else 0

            def start(self):
                pass

            def close(self):
                self.closed = True

        class Ear:
            def __init__(self, device):
                test.assertEqual(device, test.cable.record)
                if test.ear is None:
                    raise OSError("Windows forbids microphones")

            def read(self):
                return np.full(10, test.ear, np.float32)

            def close(self):
                pass

        self.level, self.muted = None, None                   # what VRChat says
        self.make = mock.Mock(return_value=(TONE, 16000))
        game = lambda: mock.Mock(level=self.level, muted=self.muted, is_alive=lambda: False)
        for name, value in (("_Output", Output), ("_Game", game), ("_MicReader", Ear), ("make_speech", self.make), ("_com", nullcontext),
                            ("list_voices", lambda: list(self.voices)), ("find_cable", lambda: self.cable),
                            ("_default_output_id", lambda flow=0: self.default_mic if flow else self.default), ("STUCK", 0.2)):
            patch = mock.patch.object(voice, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.voice = voice.TypedVoice(Settings(voices=["h"]), self.states.append, self.news.append)
        self.addCleanup(self.voice.stop)
        self.assertTrue(wait_for(lambda: self.states))

    def end_of(self, text, code="en", id=1) -> Spoken:
        self.news.clear()
        self.voice.say(id, text, code)
        self.assertTrue(wait_for(lambda: self.news and self.news[-1].id == id and self.news[-1].state != "speaking"))
        return self.news[-1]

    def test_speaks(self) -> None:
        self.assertEqual(self.states[0], VoiceState("ok", tuple(VOICES), CABLE.record.label))
        self.assertEqual(self.end_of("Hello\nyou"), Spoken(1, "done", "Spoken by Hazel, 1 s"))
        self.make.assert_called_once_with("Hello you", "h")
        self.assertEqual(self.news[0], Spoken(1, "speaking", "Hazel speaks now"))
        self.assertGreater(len(np.concatenate(self.played[0].sound)), len(TONE))
        self.assertTrue(self.played[0].closed)
        self.assertTrue(self.voice.echoes(f"mic:{CABLE.record.label}"))   # a moment longer than the sound
        self.assertFalse(self.voice.echoes("default"))        # a real microphone never hears it
        self.default_mic = CABLE.record.id
        self.end_of("Hello")
        self.assertTrue(self.voice.echoes("default"))
        self.end_of("I am 𝓐𝓷𝓷")
        self.make.assert_called_with("I am Ann", "h")

    def test_says_when_it_does_not_work(self) -> None:
        self.assertIn("no voice for Swahili", self.end_of("Habari", "sw").text)
        self.assertEqual(self.end_of("Hello 日本").text, "Spoken by Hazel, 1 s, but not these letters: 日本")
        self.ear = 0.0
        self.assertIn("did not arrive", self.end_of("Hello", id=2).text)
        self.ear = None                                       # then VRChat perhaps hears nothing too
        self.assertIn("Privacy", self.end_of("Hello", id=3).text)
        self.ear = 0.3
        self.assertIn("not clear", self.end_of("Labas", "").text)
        self.make.return_value = (np.zeros(5, np.float32), 16000)
        self.assertIn("no sound", self.end_of("...", id=4).text)
        self.make.side_effect = ValueError("secret words")
        with self.assertLogs("voicecaptions.voice", "WARNING") as log:
            self.assertEqual(self.end_of("secret words", id=5).state, "problem")
        self.assertNotIn("secret", str(log.output))
        self.make.side_effect, self.make.return_value, self.stuck = None, (TONE, 16000), True
        with self.assertLogs("voicecaptions.voice", "WARNING"):
            self.assertEqual(self.end_of("Hello", id=6).state, "problem")
        self.stuck, self.cable = False, None
        self.assertIn("there is no virtual microphone", self.end_of("Hello", id=7).text)

    def test_says_what_vrchat_heard(self) -> None:
        self.level, self.muted = 0.4, False
        self.assertEqual(self.end_of("Hello"), Spoken(1, "done", "Spoken by Hazel, 1 s. VRChat heard it."))
        self.level = 0.0
        self.assertIn("no sound", self.end_of("Hello").text)
        self.assertIn(CABLE.record.label, self.news[-1].text)
        self.muted = True
        self.assertIn("you are muted", self.end_of("Hello").text)
        self.assertEqual(self.news[-1].state, "problem")

    def test_never_when_the_whole_pc_would_be_heard(self) -> None:
        before = len(self.played)
        for self.default in CABLE.ways_in:
            self.assertIn("as the output", self.end_of("Hello").text)
        self.assertEqual(len(self.played), before)
        self.assertIn("output", self.states[-1].problem)

    def test_a_new_voice_is_there_at_once(self) -> None:
        self.voices.append(Voice("k", "Heami", "ko-KR", True))
        self.assertEqual(self.end_of("안녕", "ko").state, "done")

    def test_one_after_the_other_and_not_too_many(self) -> None:
        self.gate.clear()
        self.voice.say(1, "first", "en")
        self.assertTrue(wait_for(lambda: self.played))
        for id in range(2, 9):
            self.voice.say(id, "more", "en")
        self.assertEqual([news.id for news in self.news if news.state == "problem"], [7, 8])
        self.gate.set()
        self.assertTrue(wait_for(lambda: self.news[-1] == Spoken(6, "done", "Spoken by Hazel, 1 s")))
        self.assertEqual([news.id for news in self.news if news.state == "done"], [1, 2, 3, 4, 5, 6])

    def test_stops_in_the_middle(self) -> None:
        self.make.return_value = (np.tile(TONE, 1000), 16000)
        self.voice.say(1, "long", "en")
        self.assertTrue(wait_for(lambda: self.played))
        self.voice.say(2, "waits", "en")
        begin = time.monotonic()
        self.voice.stop()
        self.assertLess(time.monotonic() - begin, 1.0)
        self.assertTrue(self.played[0].closed)
        self.assertEqual({news.id: news.text for news in self.news},
                         {1: "The voice was turned off before the end.", 2: "Not spoken: the voice was turned off."})


class ControllerTest(test_app.ControllerTest):
    """Also runs all the tests of the program with the voice turned on."""

    def setUp(self) -> None:
        super().setUp()
        self.voice = mock.Mock()
        patch = mock.patch.object(app, "TypedVoice", mock.Mock(return_value=self.voice))
        self.made = patch.start()
        self.addCleanup(patch.stop)
        self.settings.voice = True
        self.controller.settings = replace(self.settings)

    def reply(self, answers, **settings):
        for name, value in settings.items():
            setattr(self.settings, name, value)
        self.controller.settings = replace(self.settings)
        self.controller.start()
        self.settle()
        translator = mock.Mock()
        translator.submit = lambda text, code, answer, *_: answer(answers.get(code)) or True
        self.controller._translator = translator
        self.controller.say(3, "Hello")
        return self.voice.say.call_args_list

    def test_own_words(self) -> None:
        self.assertEqual(self.reply({}, voice_language="de"), [mock.call(3, "Hello", "de")])

    def test_spoken_words_keep_their_language(self) -> None:
        self.reply({}, voice_language="en")
        for spoken, setting, code in (("German", "auto", "de"), ("", "auto", ""), ("", "fr", "fr"), ("Klingon", "auto", "")):
            self.controller._microphone = mock.Mock(language=spoken)
            self.controller.settings.mic_language = setting
            self.controller._own_words(f"{spoken}{setting} words")
            self.controller.say(4, f"{spoken}{setting} words")
            self.assertEqual(self.voice.say.call_args, mock.call(4, f"{spoken}{setting} words", code))
        self.controller._microphone = None

    def test_translated_words(self) -> None:
        self.assertEqual(self.reply({"fr": "Bonjour", "en": "Hello"}, reply_translate=True, reply_language="fr",
                                    reply_second=True), [mock.call(3, "Bonjour", "fr")])

    def test_a_failed_translation_is_never_read_by_the_wrong_voice(self) -> None:
        self.assertEqual(self.reply({}, reply_translate=True, reply_language="fr"), [mock.call(3, "Hello", "en")])

    def test_on_and_off(self) -> None:
        self.controller.start()
        self.settle()
        self.assertEqual(self.made.call_count, 1)
        self.change(voices=["h"])
        self.voice.set.assert_called_once_with(self.settings)
        self.change(vrchat=False)
        self.voice.stop.assert_called_once_with()
        self.assertEqual(self.bridge.voice_state.emit.call_args.args, (VoiceState(),))
        self.controller.test_voice()
        self.voice.say.assert_not_called()


class MicrophoneTest(unittest.TestCase):
    def test_the_computer_voice_is_not_the_person(self) -> None:
        microphone = mic.Microphone.__new__(mic.Microphone)
        microphone.open, microphone._pipeline, microphone._peak = True, mock.Mock(), 0.0
        microphone._level_time, microphone._level = time.monotonic(), mock.Mock()
        for speaks in (True, False):
            microphone.ignore = lambda: speaks
            microphone._on_block(TONE)
            self.assertEqual(bool(microphone._pipeline.feed.call_args.args[0].any()), not speaks)


class WindowTest(test_ui.WindowCase):
    def make(self, *size, **settings):
        window = super().make(*size, **{"voice": True, **settings})
        window.show_voice_state(VoiceState("ok", tuple(VOICES), CABLE.record.label))
        self.links = []
        window.open_link.connect(self.links.append)
        return window

    def test_the_settings_say_what_to_do(self) -> None:
        window = self.make()
        page = window.settings_page
        self.assertIn(CABLE.record.label, page.voice_text.text())
        self.assertEqual(page.voice.note, "English: \u2068George\u2069, man, United Kingdom")
        self.assertTrue(page.voice_cable.isHidden())
        self.assertTrue(page.voice_try.isEnabled())
        window.show_voice_state(VoiceState("ok", tuple(VOICES), ""))
        self.assertFalse(page.voice_try.isEnabled())
        page.voice_cable.click()
        page.voice_add.click()
        self.assertEqual(self.links, ["https://vb-audio.com/Cable/", "ms-settings:speech"])
        for code, words in (("ko", "choose Korean"), ("sw", "Download an AI voice below"), ("lt", "There is no Lithuanian voice yet. Perhaps you find one under Find more voices")):
            window._change("reply_translate", True)
            window._change("reply_language", code)
            self.assertIn(words, page.voice_text.text())
        self.assertEqual(window.typed_language_page.rows["sw"].note, "Only an AI voice speaks it")
        self.assertEqual(window.typed_language_page.rows["lt"].note, "Perhaps under Find more voices")
        self.assertEqual(window.typed_language_page.rows["sv"].note, "")
        window.show_voice_state(VoiceState("error", tuple(VOICES), CABLE.record.label, "Windows plays all sound into it."))
        self.assertIn("Windows plays all sound", page.voice_text.text())
        window._change("vrchat", False)
        self.assertFalse(page.switches["voice"].isEnabled())
        self.assertTrue(page.voice_text.isHidden())

    def test_choosing_a_voice_keeps_the_other_languages(self) -> None:
        window = self.make(voices=["g", "z"])
        window.settings_page.voice.click()
        self.assertIs(window.pages.currentWidget(), window.voice_page)
        self.assertEqual(set(window.voice_page.rows), {"g", "h"})
        window.voice_page.rows["h"].click()
        self.assertEqual(window.settings.voices, ["z", "h"])
        self.assertIs(window.pages.currentWidget(), window.settings_page)
        self.assertIn("Hazel", window.settings_page.voice.note)

    def test_the_note_under_a_reply(self) -> None:
        window = self.make()
        window._send_reply("Hello")
        line = window.view._lines[-1]
        window.show_voice_news(Spoken(1, "speaking", "Hazel speaks now"))
        window.show_reply_news(Reply(1, "Hello", "Hello"))
        self.assertEqual(line.notes, [("Hazel speaks now", "note")])
        window.show_voice_news(Spoken(1, "problem", "Not spoken: no voice for French."))
        window.show_reply_news(Reply(1, "Hello", "Hello", parts=2))
        self.assertEqual(line.notes, [("Sent in 2 parts", "note"), ("Not spoken: no voice for French.", "problem")])
        window.show_voice_news(Spoken(99, "done", "a line that is gone"))
        window.show_voice_news(Spoken(0, "done", "Spoken by George, 2 s"))
        self.assertEqual(window.settings_page.voice_answer.text(), "Spoken by George, 2 s")

    def test_everything_fits_into_a_small_window(self) -> None:
        window = self.make(400, 560, reply_translate=True, reply_language="ko")
        window.show_voice_state(VoiceState("ok", (), ""))
        window.open_settings()
        test_ui.pump()
        page = window.settings_page
        for widget in (page.voice_text, page.voice_add, page.voice_try, page.voice, page.typed_language):
            right = widget.mapTo(page.area.viewport(), widget.rect().topRight()).x()
            self.assertLessEqual(right, page.area.viewport().width())


if __name__ == "__main__":
    unittest.main()
