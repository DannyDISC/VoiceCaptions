"""Voices of other people from Hugging Face. The site and the voices are stand-ins: no internet, no sound."""

from __future__ import annotations

import ctypes
import hashlib
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "libs"), str(ROOT), str(ROOT / "tests")]
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import numpy as np  # noqa: E402

import test_ui  # noqa: E402
import test_voice  # noqa: E402
from voicecaptions import ai_voice, found_voice, update_helper, voice, voice_process  # noqa: E402
from voicecaptions import translation_files as files  # noqa: E402
from voicecaptions.events import AiVoiceState, FoundVoice, FoundVoices, Voice, VoiceState  # noqa: E402
from voicecaptions.languages import CAPTION_LANGUAGES, choose  # noqa: E402
from voicecaptions.settings import Settings  # noqa: E402

ctypes.windll.kernel32.SetErrorMode(3)
wait_for = test_voice.wait_for
MODEL = b"a voice" * 1000
DIGEST = hashlib.sha256(MODEL).hexdigest()
LETTERS = {letter: number for number, letter in enumerate("kabcdefghijlmnopqrstuvwxyz '-äöüß")}
# Answers like voice_process.py, without a model: a tone of 1000 samples for each number that it gets.
STAND_IN = """
import json, struct, sys
out = sys.stdout.buffer
def tell(size, data=b""): out.write(struct.pack("<i", size) + data); out.flush()
tell(0)
for line in sys.stdin.buffer:
    count = len(json.loads(line)) * 1000
    tell(count * 2, struct.pack("<h", 9000) * count)
"""


def entry(id: str, *tags: str, **more) -> dict:
    return {"id": id, "sha": "a" * 40, "tags": list(tags), "gated": False, "private": False, "downloads": 5,
            "siblings": [{"rfilename": name} for name in found_voice._NEEDED], **more}


class Site:
    """Hugging Face, as found_voice._json sees it."""

    def __init__(self, *entries: dict) -> None:
        self.entries, self.asked = list(entries), []
        self.config = {"model_type": "vits", "sampling_rate": 16000, "num_speakers": 1}
        self.letters: dict[str, dict] = {}
        self.part = {"rfilename": found_voice._MODEL, "size": 114_000_000, "lfs": {"sha256": DIGEST}}

    def __call__(self, address: str, most: int = 0):
        self.asked.append(address)
        id = "/".join(address.removeprefix("https://huggingface.co/").removeprefix("api/models/").split("/")[:2])
        if "?filter" in address:
            return self.entries
        if address.endswith("tokenizer_config.json"):
            return self.letters.get(id, {})
        if address.endswith("config.json"):
            return self.config
        if address.endswith("vocab.json"):
            return LETTERS
        return {"siblings": [{"rfilename": "README.md"}, self.part]}


class SearchTest(unittest.TestCase):
    def look(self, *entries: dict, site: Site | None = None) -> list[FoundVoice]:
        self.site = site or Site()
        self.site.entries = list(entries)
        with mock.patch.object(found_voice, "_json", self.site), mock.patch.dict(found_voice._offered, clear=True):
            found = found_voice.search(threading.Event())
            self.assertEqual({voice.id for voice in found}, set(found_voice._offered))
            return found

    def test_what_the_person_sees(self) -> None:
        site = Site()
        site.letters["b/mms-tts-uzbek-girl-cyrl-onnx"] = {"language": "uzb-script_cyrillic"}
        found = self.look(entry("a/mms-tts-deu"), entry("b/mms-tts-uzbek-girl-cyrl-onnx"),
                          entry("c/mms-thai-male-podcast", "th", "license:cc-by-nc-4.0"),
                          entry("d/my-voice", "es", "license:mit"), site=site)
        self.assertEqual([(v.id, v.code, v.title, v.script, v.licence) for v in found], [
            ("hf:a/mms-tts-deu", "de", "MMS", "", "CC BY-NC 4.0"),
            ("hf:d/my-voice", "es", "My", "", "MIT"),
            ("hf:c/mms-thai-male-podcast", "th", "Male podcast", "", "CC BY-NC 4.0"),
            ("hf:b/mms-tts-uzbek-girl-cyrl-onnx", "uz", "Girl", "cyrillic", "CC BY-NC 4.0")])
        self.assertTrue(all(address.startswith("https://huggingface.co/") for address in site.asked))

    def test_the_licence(self) -> None:
        for tags, licence in (((), ""), (("license:mit",), "MIT"), (("license:other",), ""),
                              (("license:mit", "base_model:facebook/mms-tts-deu"), "CC BY-NC 4.0"),     # not theirs to give
                              (("license:cc-by-nc-sa-4.0", "base_model:x/mms-tts-deu"), "CC BY-NC-SA 4.0")):
            self.assertEqual(found_voice._licence(entry("a/voice", *tags)), licence, tags)
        self.assertEqual(self.look(entry("a/voice", "de")), [])         # nobody knows what is allowed

    def test_the_language(self) -> None:
        for id, tags, said, code in (("a/mms-tts-kaz", (), "", "kk-Cyrl"), ("a/mms-tts-ibo", (), "eng", ""),
                                     ("a/mms-tts-bengali", (), "ben", "bn"), ("a/voice", ("vits", "tts", "fr"), "deu", "fr"),
                                     ("a/voice", (), "", ""), ("a/traxlate-mms-tts-urd", (), "", "ur")):
            self.assertEqual(found_voice._language(entry(id, *tags), said), code, id)
        self.assertLessEqual(set(found_voice._CODES.values()), set(CAPTION_LANGUAGES))

    def test_one_of_many_copies(self) -> None:
        found = self.look(entry("a/mms-tts-eng", downloads=3), entry("b/mms-tts-eng-ONNX", downloads=9), entry("c/mms-tts-eng"))
        self.assertEqual([voice.id for voice in found], ["hf:b/mms-tts-eng-ONNX"])

    def test_what_cannot_work_is_not_shown(self) -> None:
        good = entry("a/mms-tts-deu")
        for bad in ({"gated": "auto"}, {"private": True}, {"sha": "../main"}, {"id": "a/../../mms-tts-deu"}, {"id": "a/mms-tts-deu."},
                    {"id": "a/mms-tts-deu/x"}, {"siblings": [{"rfilename": "model.safetensors"}]}, {"siblings": None},
                    {"siblings": [*good["siblings"], {"rfilename": "onnx/model.onnx_data"}]}):
            self.assertEqual(self.look({**good, **bad}), [], bad)
        self.assertEqual(self.look("nonsense", None, 3), [])
        for name, value in (("num_speakers", 44), ("model_type", "bert"), ("sampling_rate", 1), ("sampling_rate", None)):
            site = Site()
            site.config[name] = value
            self.assertEqual(self.look(good, site=site), [], name)
        for name in ("phonemize", "is_uroman"):
            site = Site()
            site.letters["a/mms-tts-deu"] = {name: True}
            self.assertEqual(self.look(good, site=site), [], name)
        for part in ({"size": 500_000}, {"size": 9_000_000_000}, {"lfs": None}, {"lfs": {"sha256": "x"}}):
            site = Site()
            site.part.update(part)
            self.assertEqual(self.look(good, site=site), [], part)

    def test_one_strange_repository_hides_no_other(self) -> None:
        for error in (RecursionError, OverflowError, UnicodeError):
            site = Site()

            def strange(address, most=0, site=site, error=error):
                if "/bad/" in address:
                    raise error
                return site(address)
            site.entries = [entry("bad/mms-tts-deu"), entry("a/mms-tts-eng")]
            with mock.patch.object(found_voice, "_json", strange):
                self.assertEqual([voice.id for voice in found_voice.search(threading.Event())], ["hf:a/mms-tts-eng"])

    def test_problems_have_words(self) -> None:
        def broken(*_):
            raise error
        for error, words in ((urllib.error.URLError("C:/Users/Somebody"), "internet"), (ValueError("x"), "strange"),
                             (files._Problem("Hugging Face is busy."), "busy")):
            with mock.patch.object(found_voice, "_json", broken), self.assertRaisesRegex(files._Problem, words):
                found_voice.search(threading.Event())
        only_list = Site(entry("a/mms-tts-deu"))
        with (mock.patch.object(found_voice, "_json", lambda url, most=0: only_list(url) if "?filter" in url else broken()),
              self.assertRaisesRegex(files._Problem, "busy")):
            found_voice.search(threading.Event())
        stop = threading.Event()
        stop.set()
        with mock.patch.object(found_voice, "_json", only_list), self.assertRaises(files._Cancelled):
            found_voice.search(stop)

    def test_the_connection(self) -> None:
        opener = mock.Mock()
        with mock.patch.object(found_voice.urllib.request, "build_opener", return_value=opener):
            opener.open.return_value = io.BytesIO(b"[1]")
            self.assertEqual(found_voice._json("https://huggingface.co/x"), [1])
            opener.open.return_value = io.BytesIO(b" " * 20)
            self.assertRaisesRegex(files._Problem, "too much", found_voice._json, "https://huggingface.co/x", 10)
            for code, words in ((429, "Wait 5 minutes"), (500, "did not answer")):
                opener.open.side_effect = urllib.error.HTTPError("", code, "", {}, None)
                self.assertRaisesRegex(files._Problem, words, found_voice._json, "https://huggingface.co/x")


class HereCase(unittest.TestCase):
    """A folder with the voice a/mms-tts-deu, made by the real download from the stand-in site."""

    KEY = "hf:a/mms-tts-deu"

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.root / "models" / "voices" / "a--mms-tts-deu"
        self.site = Site(entry("a/mms-tts-deu"))
        self.site.part["size"] = len(MODEL)
        self.told: list[tuple[str, str]] = []
        self.code = STAND_IN
        self.stop = threading.Event()
        self.enterContext(mock.patch.multiple(found_voice, _json=self.site, _SIZES=range(10, 10**9)))
        self.enterContext(mock.patch.dict(found_voice._offered, clear=True))
        self.enterContext(mock.patch.object(files, "_download", self.fetch))
        self.enterContext(mock.patch.object(found_voice.Speaker, "_CODE", new_callable=mock.PropertyMock, side_effect=lambda: self.code))
        found_voice.search(self.stop)

    def fetch(self, path: Path, item, status, stop) -> None:
        self.assertEqual((item.size, item.sha256), (len(MODEL), DIGEST))
        self.assertEqual(item.url, f"https://huggingface.co/a/mms-tts-deu/resolve/{'a' * 40}/onnx/model.onnx")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(MODEL)

    def get(self) -> bool:
        return found_voice.download(self.root, self.KEY, lambda *news: self.told.append(news), self.stop)


class FilesTest(HereCase):
    def test_download_and_delete(self) -> None:
        self.assertFalse(found_voice.installed(self.root, self.KEY))
        self.assertTrue(self.get(), self.told)
        self.assertEqual(self.told[-1], ("ready", ""))
        self.assertEqual({path.name for path in self.folder.iterdir()}, {"model.onnx", "about.json"})
        self.assertEqual(found_voice.voices(self.root), [Voice(self.KEY, "MMS", "de", False, found_voice.KIND)])
        self.assertEqual(found_voice.here(self.root), [found_voice._offered[self.KEY]])
        found_voice.remove(self.root, self.KEY)
        self.assertFalse(self.folder.exists())
        self.assertEqual(found_voice.here(self.root), [])

    def test_a_voice_that_does_not_work_is_deleted(self) -> None:
        self.code = STAND_IN.replace("9000", "0")
        with self.assertLogs("voicecaptions.ai_voice", "WARNING"):
            self.assertFalse(self.get())
        self.assertIn("does not work in this program", self.told[-1][1])
        self.assertFalse(self.folder.exists())

    def test_a_busy_pc_does_not_delete_a_voice(self) -> None:
        for self.code in ("import sys; sys.exit(1)", STAND_IN.replace("count * 2", "-1")):
            with self.assertLogs("voicecaptions.ai_voice", "WARNING"):
                self.assertFalse(self.get())
            self.assertIn("could not be tried now", self.told[-1][1])
            self.assertTrue((self.folder / "model.onnx").exists())
            self.assertEqual(found_voice.here(self.root), [])
        self.code = STAND_IN
        with mock.patch.object(files, "_download", side_effect=AssertionError("not again")):
            self.assertTrue(self.get(), self.told)

    def test_stop_during_the_try(self) -> None:
        with mock.patch.object(found_voice.Speaker, "try_out", lambda _: self.stop.set()):
            self.assertFalse(self.get())
        self.assertEqual(self.told[-1][0], "missing")
        self.assertEqual(found_voice.here(self.root), [])

    def test_strange_files_end_the_download(self) -> None:
        with mock.patch.object(found_voice, "_settings", side_effect=RecursionError), self.assertLogs("voicecaptions.ai_voice", "WARNING"):
            self.assertFalse(self.get())
        self.assertEqual(self.told[-1][0], "error")

    def test_a_download_that_waits_can_stop(self) -> None:
        with ai_voice._downloads:
            threading.Timer(0.1, self.stop.set).start()
            self.assertFalse(self.get())
        self.assertEqual(self.told[-1][0], "missing")

    def test_only_voices_that_the_person_saw(self) -> None:
        found_voice._offered.clear()
        with self.assertLogs("voicecaptions.ai_voice", "WARNING"):
            self.assertFalse(self.get())
        self.assertFalse(self.folder.exists())

    def test_no_way_out_of_the_folder(self) -> None:
        for key in ("hf:../..", "hf:a/..", "hf:a/b/c", "hf:C:/x", "hf:a", "hf:", "hf:a/b."):
            self.assertRaises(ValueError, found_voice.remove, self.root, key)

    def test_damaged_files_do_not_stop_the_program(self) -> None:
        self.assertTrue(self.get())
        about = json.loads((self.folder / "about.json").read_text("utf-8"))
        self.folder.with_name("empty").mkdir()
        for bad in ("", "[]", "{}", json.dumps({**about, "voice": {**about["voice"], "id": "hf:b/other"}}),
                    json.dumps({**about, "voice": {**about["voice"], "code": "xx"}})):
            (self.folder / "about.json").write_text(bad, "utf-8")
            with self.assertLogs("voicecaptions.found_voice", "WARNING"):
                self.assertEqual(found_voice.here(self.root), [])
            self.assertRaises(ai_voice.Unusable, found_voice.Speaker(self.root, self.KEY).start)
        (self.folder / "about.json").write_text(json.dumps(about), "utf-8")
        (self.folder / "model.onnx").write_bytes(b"half")
        self.assertEqual(found_voice.here(self.root), [])

    def test_an_update_keeps_the_voices(self) -> None:
        for name in ("models/voices/a--b/model.onnx", "models/voices/a--b/about.json"):
            self.assertTrue(update_helper.protected(name))
        self.assertFalse(update_helper.protected("models/silero_vad.onnx"))


class SpeakerTest(HereCase):
    def setUp(self) -> None:
        super().setUp()
        self.assertTrue(self.get(), self.told)
        self.speaker = found_voice.Speaker(self.root, self.KEY)
        self.addCleanup(self.speaker.stop)

    def test_the_real_program_talks_like_the_stand_in(self) -> None:
        session = mock.Mock()
        session.run.return_value = [np.array([[0.5, -2, np.nan]], np.float32)]
        out = mock.Mock(buffer=io.BytesIO())
        with (mock.patch.object(voice_process.onnxruntime, "InferenceSession", return_value=session),
              mock.patch.object(sys, "stdin", mock.Mock(buffer=io.BytesIO(b"[0, 5, 0]\nnonsense\n"))), mock.patch.object(sys, "stdout", out)):
            voice_process.main("model")
        self.assertEqual(out.buffer.getvalue(), struct.pack("<ii3hi", 0, 6, 16383, -32767, 0, -1))
        self.assertEqual(session.run.call_args.args[1]["input_ids"].tolist(), [[0, 5, 0]])

    def test_the_microsoft_files_come_from_our_folder(self) -> None:
        """Not every PC has them in Windows."""
        code = ("import sys; sys.path[:0] = sys.argv[1:3]; from voicecaptions import voice_process; import ctypes; "
                "k = ctypes.WinDLL('kernel32'); k.GetModuleHandleW.restype = ctypes.c_void_p\n"
                "for name in ('msvcp140.dll', 'msvcp140_1.dll'):\n"
                "    path = ctypes.create_unicode_buffer(999); k.GetModuleFileNameW(ctypes.c_void_p(k.GetModuleHandleW(name)), path, 999)\n"
                "    print(path.value)")
        out = subprocess.run([sys.executable, "-I", "-c", code, str(ROOT / "libs"), str(ROOT)], capture_output=True, text=True,
                             creationflags=subprocess.CREATE_NO_WINDOW).stdout.split("\n")
        self.assertEqual([line.lower().count("pyside6") for line in out if line.strip()], [1, 1], out)

    def test_the_program_finds_its_parts(self) -> None:
        """The real process, with a file that is no voice: it must end by itself, not hang."""
        self.code = ("import sys; sys.path[:0] = sys.argv[1:3]; from voicecaptions import voice_process; "
                     "voice_process.main(sys.argv[3])")
        speaker = found_voice.Speaker(ROOT, self.KEY)
        speaker._letters = LETTERS
        self.assertRaisesRegex(ai_voice.Unusable, "did not start", speaker.start)
        self.assertFalse(speaker.runs)

    def test_letters(self) -> None:
        def text(words: str) -> str:
            names = {number: letter for letter, number in LETTERS.items()}
            return "".join(names[number] for number in self.speaker._numbers(words)[1::2])
        self.assertEqual(text("Hallo, WELT!"), "hallo welt")
        self.assertEqual(text("Käse im Café"), "käse im cafe")
        self.assertEqual(text("scho\u0308n"), "schön")       # two signs for one letter
        self.assertEqual(text("Wie geht’s – gut"), "wie geht's   gut")
        self.assertEqual(self.speaker.left_out, [])
        self.assertEqual(text("Hallo mein Freund, das ж kostet €"), "hallo mein freund das  kostet ")
        self.assertEqual(self.speaker.left_out, ["ж", "€"])
        self.assertEqual(self.speaker._numbers("ab"), [0, LETTERS["a"], 0, LETTERS["b"], 0])
        for strange in ("Привет", "Hallo Привет", "...", ""):
            self.assertRaises(ai_voice.Unusable, self.speaker._numbers, strange)

    def test_the_best_of_a_few_tries(self) -> None:
        heard = iter(["Tschüss", "Halo", "nie"])
        sound, rate = self.speaker.speak("Hallo", self.KEY, lambda *_: next(heard))
        self.assertEqual((rate, next(heard)), (16000, "nie"))
        self.assertEqual(len(sound), (2 * len("  hallo  ") + 1) * 1000 + 4000)
        tries = []
        self.assertRaisesRegex(ai_voice.Unusable, "clear", self.speaker.speak, "Hallo", self.KEY, lambda *_: tries.append(1) or "xyz")
        self.assertEqual(len(tries), 6)
        for number in ("3", "½", "๓"):
            self.assertRaisesRegex(ai_voice.Unusable, "numbers", self.speaker.speak, f"Ich habe {number} Katzen", self.KEY, lambda *_: None)
        with mock.patch.object(found_voice, "sentence", return_value=""):       # a language that we did not test
            self.speaker.speak("Hallo", self.KEY, lambda *_: "xyz")

    def test_sentences(self) -> None:
        said = []
        with mock.patch.object(self.speaker, "_say", lambda numbers: said.append(len(numbers) // 2) or np.ones(10, np.float32)):
            self.speaker.speak("Hallo. Ich bin taub, also schreibe ich! Ja.", self.KEY, lambda *_: None)
            self.assertEqual(said, [len("Hallo Ich bin taub also schreibe ich Ja")])
            said.clear()
            self.speaker.speak("Guten Morgen Welt. Wie geht es dir heute?", self.KEY, lambda *_: None)
            self.assertEqual(said, [len("Guten Morgen Welt"), len("Wie geht es dir heute")])

    def test_it_ends_and_starts_again(self) -> None:
        self.speaker.start()
        process = self.speaker._process
        self.assertTrue(self.speaker.runs)
        process.kill()
        process.wait(5)
        self.speaker.speak("Hallo Welt", self.KEY, lambda *_: None)
        self.assertIsNot(self.speaker._process, process)
        self.speaker.close()
        self.assertRaises(ai_voice.Unusable, self.speaker.speak, "Hallo Welt", self.KEY, lambda *_: None)
        self.speaker.stop()
        self.assertFalse(self.speaker.runs)

    def test_a_voice_that_hangs(self) -> None:
        self.code = "import struct, sys, time; sys.stdout.buffer.write(struct.pack('<i', 0)); sys.stdout.flush(); time.sleep(60)"
        speaker = found_voice.Speaker(self.root, self.KEY)
        with mock.patch.object(found_voice.Speaker, "_SPEAK_SECONDS", 0.3):
            self.assertRaisesRegex(ai_voice.Unusable, "answer", speaker.speak, "Hallo Welt", self.KEY, lambda *_: None)
        self.assertFalse(speaker.runs)


class TypedTest(HereCase):
    """The voice thread with a found voice. The cable is the stand-in of test_voice.py."""

    def setUp(self) -> None:
        super().setUp()
        self.assertTrue(self.get(), self.told)
        test_voice.SpeakingTest.setUp(self)
        self.voice.stop()

    def begin(self, **settings) -> None:
        self.states.clear()
        self.voice = voice.TypedVoice(Settings(**settings), self.states.append, self.news.append, self.root)
        self.addCleanup(self.voice.stop)
        self.assertTrue(wait_for(lambda: self.states))

    end_of = test_voice.SpeakingTest.end_of

    def test_it_speaks_when_it_is_the_only_one(self) -> None:
        self.begin(voice_language="de")
        self.assertTrue(wait_for(lambda: self.states[-1].ai == found_voice.Speaker.ready))
        self.assertRegex(self.end_of("Hallo Welt", "de").text, "^Spoken by MMS, 2 s")
        self.assertEqual(self.end_of("Hello you").text, "Spoken by George, 1 s")
        self.assertIn("cannot read these numbers", self.end_of("Ich habe 3 Katzen", "de").text)
        self.assertIn("cannot read these letters", self.end_of("Привет", "de").text)
        self.assertRegex(self.end_of("Hallo meine liebe Welt ж", "de").text, "^Spoken by MMS, .*, but not these letters: ж$")
        self.assertTrue(self.voice.uses(self.KEY))
        self.assertFalse(self.voice.uses("hf:b/c"))

    def test_the_test_button(self) -> None:
        self.begin(voice_language="de")
        with mock.patch.object(found_voice.Speaker, "speak", autospec=True, return_value=(test_voice.TONE, 16000)) as speak:
            self.voice.say(0, "1, 2, 3, 4, 5", "de")
            self.assertTrue(wait_for(lambda: self.news and self.news[-1].state in ("done", "problem")))
            self.assertEqual(speak.call_args.args[1], found_voice.sentence("de"))
            self.news.clear()
            with mock.patch.object(found_voice, "sentence", return_value=""):
                self.voice.say(0, "1, 2, 3, 4, 5", "de")
                self.assertTrue(wait_for(lambda: self.news and self.news[-1].state == "problem"))
                self.assertIn("Write a German sentence", self.news[-1].text)

    def test_the_order(self) -> None:
        mine = found_voice.voices(self.root)
        windows = [Voice("k", "Katja", "de-DE", True)]
        self.assertEqual(choose("de", windows + mine, []).id, "k")
        self.assertEqual(choose("de", windows + mine, [self.KEY]).id, self.KEY)
        self.assertEqual(choose("de", windows + mine, [self.KEY, "k"]).id, "k")         # the newest choice
        with mock.patch.object(found_voice, "here", return_value=some(("a/x", "MMS", "zh"))):
            self.assertIsNotNone(choose("zh", found_voice.voices(self.root), []))


class ControllerTest(test_voice.ControllerTest):
    def found(self) -> list[FoundVoices]:
        return [call.args[0] for call in self.bridge.found_voices.emit.call_args_list]

    def test_search_download_delete(self) -> None:
        one = FoundVoice("hf:a/b", "a" * 40, "MMS", "de", "", "MIT", 5, DIGEST, 1)
        self.controller.start()
        self.settle()
        self.assertFalse(self.found()[-1].found)
        go = threading.Event()
        with mock.patch.object(found_voice, "search", side_effect=lambda stop: go.wait(5) and [one]) as search:
            self.controller.find_voices()
            self.controller.find_voices()
            self.assertTrue(wait_for(lambda: self.found()[-1].state == "looking"))
            go.set()
            self.assertTrue(wait_for(lambda: self.found()[-1].state == "ready"))
            self.assertEqual(self.found()[-1].found, (one,))
            search.assert_called_once()
            for error, words in ((files._Problem("Check your internet connection."), "internet"), (KeyError("C:/Users/x"), "did not work")):
                search.side_effect = error
                with self.assertLogs("voicecaptions.app", "WARNING") as log:
                    self.controller.find_voices()
                    self.assertTrue(wait_for(lambda: self.found()[-1].state == "error" and words in self.found()[-1].message))
                self.assertNotIn("Users", str(log.output))
        here = []
        with mock.patch.multiple(found_voice, download=lambda root, key, status, stop: here.append(one) or status("ready", ""),
                                 here=lambda root: list(here), remove=lambda root, key: here.clear()):
            self.controller.ai_voice_files("hf:a/b", "download")
            self.assertTrue(wait_for(lambda: self.found()[-1].here == (one,)))
            self.assertEqual(self.found()[-1].state, "ready")
            self.assertTrue(wait_for(lambda: "hf:a/b" not in self.controller._voice_downloads))
            for in_use in (False, True):        # the voice that speaks now goes on when another one is deleted
                here[:] = [one]
                self.voice.stop.reset_mock()
                self.voice.uses.return_value = in_use
                self.controller.ai_voice_files("hf:a/b", "remove")
                self.settle()
                self.assertEqual((here, self.voice.stop.called), ([], in_use))

    def test_the_second_download_says_that_it_waits(self) -> None:
        go = threading.Event()
        self.addCleanup(go.set)
        with mock.patch.object(found_voice, "download", side_effect=lambda *_: go.wait(5)):
            for key in ("hf:a/b", "hf:a/c"):
                self.controller.ai_voice_files(key, "download")
            states = [call.args[0] for call in self.bridge.ai_voice.emit.call_args_list]
            self.assertEqual([(s.key, s.state, s.message) for s in states], [
                ("hf:a/b", "downloading", "Starting."), ("hf:a/c", "downloading", "Waiting for the other download.")])
            go.set()
            self.assertTrue(wait_for(lambda: not self.controller._voice_downloads))

    def test_the_end_stops_a_search(self) -> None:
        seen = []
        with mock.patch.object(found_voice, "search", side_effect=lambda stop: seen.append(stop.wait(5)) or []):
            self.controller.find_voices()
            self.assertTrue(wait_for(lambda: self.controller._voice_search is not None))
            self.controller._stop_all()
            self.assertTrue(wait_for(lambda: seen == [True]))


def some(*what: tuple[str, str, str]) -> tuple[FoundVoice, ...]:
    return tuple(FoundVoice("hf:" + id, "a" * 40, title, code, "", "CC BY-NC 4.0", 114_000_000, DIGEST, 1) for id, title, code in what)


class WindowTest(test_ui.WindowCase):
    LIST = some(("a/mms-tts-deu", "MMS", "de"), ("b/mms-tts-eng", "MMS", "en"), ("c/thai-podcast", "Podcast", "th"))

    def page(self, **settings):
        window = self.make(voice=True, vrchat=True, **settings)
        window.open_settings()
        window.settings_page.find_voices.click()
        self.assertIs(window.pages.currentWidget(), window.find_voices_page)
        return window, window.find_voices_page

    def shown(self, page) -> list[str]:
        return [id for id, box in page.boxes.items() if not box.isHidden()]

    def test_nothing_is_asked_before_the_button(self) -> None:
        window, page = self.page()
        asked = []
        window.find_voices.connect(lambda: asked.append(1))
        page.search.setText("german")
        self.assertEqual((asked, page.boxes), ([], {}))
        page.button.click()
        self.assertEqual(asked, [1])
        window.show_found_voices(FoundVoices(state="looking"))
        self.assertFalse(page.button.isEnabled())
        self.assertIn("Looking", page.message.text())

    def test_the_search_field(self) -> None:
        window, page = self.page()
        window.show_found_voices(FoundVoices((), self.LIST, "ready"))
        self.assertEqual(len(self.shown(page)), 3)
        self.assertIn("3 voices", page.message.text())
        for words, found in (("GERMAN", ["hf:a/mms-tts-deu"]), ("thai pod", ["hf:c/thai-podcast"]), ("klingon", [])):
            page.search.setText(words)
            self.assertEqual(self.shown(page), found)
        self.assertIn("No voice fits", page.message.text())
        window.show_found_voices(FoundVoices((), self.LIST, "error", "Check your internet connection."))
        self.assertIn("internet", page.message.text())

    def test_the_buttons(self) -> None:
        window, page = self.page(voice_language="en", voices=["x"])
        window.show_voice_state(VoiceState("ok", (Voice("h", "Hazel", "en-GB", True),), "Cable"))
        window.show_found_voices(FoundVoices((), self.LIST, "ready"))
        id, pressed = "hf:b/mms-tts-eng", []
        window.ai_voice.connect(lambda *what: pressed.append(what))
        box = page.boxes[id]
        texts = " ".join(label.text() for label in box.findChildren(test_ui.QLabel)).replace("\u200b", "")
        for part in ("English", "114 MB", "CC BY-NC 4.0: you may not earn money with it", "b/mms-tts-eng"):
            self.assertIn(part, texts)
        self.assertTrue(box.use.isHidden())
        box.button.click()
        window.show_ai_voice(AiVoiceState(id, "downloading", "model.onnx\n5% downloaded."))
        self.assertEqual(box.state.text(), "5% downloaded.")
        box.button.click()
        window.show_ai_voice(AiVoiceState(id, "ready"))
        window.show_found_voices(FoundVoices(self.LIST[1:2], self.LIST, "ready"))
        box = page.boxes[id]
        self.assertEqual((list(page.boxes)[0], box.button.text(), box.use.isHidden()), (id, "Delete", False))
        box.button.click()
        self.assertEqual(pressed, [(id, "download"), (id, "stop"), (id, "remove")])
        box.use.click()
        self.assertEqual(window.settings.voices, ["x", id])
        self.assertIn("speaks your words now", box.state.text())
        hazel = window.settings_page.voice_state.voices[0]
        window._picked_voice(hazel.id)          # another choice on another page
        self.assertEqual(box.state.text(), "")
        page.search.setText("english")
        self.assertIn("already on your PC", page.message.text())

    def test_a_voice_for_another_language(self) -> None:
        window, page = self.page(voice_language="en")
        window.show_found_voices(FoundVoices(self.LIST[:1]))
        page.boxes["hf:a/mms-tts-deu"].use.click()
        self.assertIn("choose German under", page.boxes["hf:a/mms-tts-deu"].state.text())
        self.assertEqual(window.settings.voices, ["hf:a/mms-tts-deu"])

    def test_the_page_stays_during_a_download(self) -> None:
        window, page = self.page()
        window.show_found_voices(FoundVoices((), self.LIST, "ready"))
        boxes = dict(page.boxes)
        window.show_ai_voice(AiVoiceState("hf:a/mms-tts-deu", "downloading", "5%"))
        window.show_found_voices(FoundVoices((), self.LIST, "ready"))
        self.assertEqual(page.boxes, boxes)
        self.assertEqual(boxes["hf:a/mms-tts-deu"].button.text(), "Stop the download")

    def test_everything_fits_into_a_small_window(self) -> None:
        window, page = self.page()
        window.resize(400, 560)
        window.show_found_voices(FoundVoices((), some(("some-long-owner-name/a-very-long-name_of-a.voice-that-somebody-made-onnx",
                                                       "Teclado fonologico catala", "my")), "ready"))
        window.show_found_voices(FoundVoices(page._news.found, page._news.found, "ready"))
        window.show()
        test_ui.pump()
        for widget in (page.button, page.message, *(part for box in page.boxes.values() for part in box.findChildren(test_ui.QWidget)
                                                      if part.isVisible())):
            right = widget.mapTo(page.area.viewport(), widget.rect().topRight()).x()
            self.assertLessEqual(right, page.area.viewport().width(), getattr(widget, "text", str)())


del test_voice.ControllerTest       # its tests run once here, as part of the class above
if __name__ == "__main__":
    unittest.main()
