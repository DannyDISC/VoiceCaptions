"""Speaking instead of typing: the microphone, the program without captions, and what the window shows.

"RealMicrophone" uses only Steam's virtual microphone, which nobody speaks into. Without it, it is skipped.
The person's own microphone is never opened by a test.
"""

from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "libs"), str(ROOT), str(ROOT / "tests")]

import numpy as np  # noqa: E402

import test_app  # noqa: E402
import test_ui  # noqa: E402
from voicecaptions import app, audio, mic, speech, ui  # noqa: E402
from voicecaptions.events import BLOCK, Caption, Reply, Source  # noqa: E402
from voicecaptions.settings import Settings  # noqa: E402

VIRTUAL = "Steam Streaming Microphone"


def wait_for(what, seconds: float = 5.0) -> bool:
    end = time.monotonic() + seconds
    while not what() and time.monotonic() < end:
        time.sleep(0.005)
    return bool(what())


def answer(text: str, language: str = "French", logprob: float = -0.1) -> speech.Result:
    return speech.Result(text, language, "fr", 0.99, 0.0, logprob, (speech.Piece(text, logprob, 0.0),), {"fr": 0.99})


class WordsTest(unittest.TestCase):
    def test_subtitle_credits_never_go_out(self) -> None:
        for text in ("Untertitel der Amara.org-Community", "Sous-titrage Société Radio-Canada", "Thanks for watching!",
                     "¡Suscríbete al canal!", "Субтитры сделал DimaTorzok", "ご視聴ありがとうございました", "시청해주셔서 감사합니다.",
                     "请不吝点赞 订阅 转发", "Napisy stworzone przez społeczność Amara.org", "Продолжение следует...", "www.example.com",
                     "...", "", "Merci d'avoir regardé cette vidéo !"):
            self.assertEqual(mic.own_words(text), "", text)

    def test_real_words_stay(self) -> None:
        for text in ("Hello, how are you?", "Merci beaucoup !", "Danke schön.", "Thank you. Bye.", "Das ist der Untertitel.",
                     "こんにちは。元気ですか？", "What the fuck?", "Yes", "Спасибо большое."):
            self.assertEqual(mic.own_words(text).replace(" ", ""), text.replace(" ", ""))
        self.assertEqual(mic.own_words("See you tomorrow. Thanks for watching!"), "See you tomorrow.")

    def test_words_are_counted_without_spaces_too(self) -> None:
        self.assertEqual(speech.count_words("I am here"), 3)
        self.assertEqual(speech.count_words("今日はとても良い天気ですね"), 6)
        self.assertEqual(speech.count_words(""), 0)


    def test_normal_text_is_no_endless_loop_in_any_writing(self) -> None:
        normal = ("मुझे लगता है कि आज मौसम बहुत अच्छा है और हम सब लोग शाम को बाहर घूमने जा सकते हैं, लेकिन पहले मुझे अपना काम पूरा करना "
                  "होगा क्योंकि कल सुबह जल्दी उठकर दफ्तर पहुँचना है और वहाँ बहुत सारे लोग मेरा इंतज़ार कर रहे होंगे",
                  "ผมคิดว่าวันนี้อากาศดีมากและพวกเราทุกคนสามารถออกไปเดินเล่นข้างนอกในตอนเย็นได้ แต่ก่อนอื่นผมต้องทำงานให้เสร็จก่อน"
                  "เพราะพรุ่งนี้ต้องตื่นแต่เช้าไปที่ทำงานและมีคนจำนวนมากรอผมอยู่ที่นั่น")
        for text in normal:
            self.assertFalse(speech._repeats_itself(text))
        for text in ("ご視聴ありがとう" * 10, "да, да, " * 12, "हाँ हाँ " * 12, "I know, I know, " * 8):
            self.assertTrue(speech._repeats_itself(text), text)


class LoudIsVoice:
    """In place of the voice detector: every block that is not silent is a voice."""

    def __init__(self, _path) -> None: ...

    def reset(self) -> None: ...

    def __call__(self, block: np.ndarray) -> float:
        return float(np.abs(block).max() > 0.1)


class MicrophoneTest(unittest.TestCase):
    def setUp(self) -> None:
        for target, name, value in ((speech, "VoiceDetector", LoudIsVoice), (mic, "AudioCapture", mock.Mock())):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.engine = mock.Mock(ready=True)
        self.engine.translate.return_value = answer("Bonjour à tous.")
        self.told, self.said, self.talking, self.levels = [], [], [], []
        self.mic = mic.Microphone(self.engine, Path("x"), "default", "fr", False, lambda *news: self.told.append(news),
                                  self.said.append, self.talking.append, self.levels.append)
        self.addCleanup(self.mic.stop)
        self.mic.listen()

    def speak(self, seconds: float = 1.0, quiet: float = 0.0) -> None:
        for loud, length in ((0.3, seconds), (0.0, quiet)):
            for _ in range(int(length * 16000 / BLOCK)):
                self.mic._on_block(np.full(BLOCK, loud, np.float32))

    def test_a_sentence_in_its_own_language(self) -> None:
        self.assertEqual(mic.AudioCapture.call_args.args[0], "default")
        self.assertEqual(mic.AudioCapture.call_args.kwargs, {"microphone": True})
        self.speak(quiet=1.0)
        self.assertTrue(wait_for(lambda: self.said))
        self.assertEqual(self.said, ["Bonjour à tous."])
        self.assertEqual(self.engine.translate.call_args.args[1], "fr")
        self.assertIs(self.engine.translate.call_args.kwargs["english"], False)
        self.assertEqual(self.talking, [True, False])
        self.assertTrue(self.levels and 0 < self.levels[0] <= 1)

    def test_words_that_are_not_clear_do_not_go_out(self) -> None:
        self.engine.translate.return_value = answer("Bonjour à tous.", logprob=-1.4)
        self.speak(quiet=1.0)
        self.assertTrue(wait_for(lambda: self.told))
        self.assertEqual((self.told[-1], self.said), (("unclear", "Bonjour à tous."), []))
        self.mic._on_caption(Caption(1, "Bonjour " + speech.MISSED, "", True, 0, 1, 0))
        self.assertEqual((self.told[-1], self.said), (("unclear", "Bonjour"), []))

    def test_the_last_sentence_still_goes_out_after_the_button(self) -> None:
        self.engine.ready = False                      # and also when the AI still starts
        self.speak()
        self.mic.hush()
        self.assertFalse(self.mic.finished())
        self.engine.ready = True
        self.assertTrue(wait_for(self.mic.finished))
        self.assertEqual(self.said, ["Bonjour à tous."])
        self.assertIs(self.engine.translate.call_args.args[3], False)   # it may be cut: the AI must not invent an end
        self.speak(quiet=1.0)                          # it is off: nothing is heard any more
        self.assertTrue(self.mic.finished())
        self.assertEqual(len(self.said), 1)

    def test_unplugged_in_the_middle(self) -> None:
        self.engine.ready = False
        self.speak(quiet=1.0)                          # a whole sentence, and then half of one
        self.speak()
        self.mic._on_status("waiting", "Headset is not connected")
        self.speak(0, quiet=1.0)
        self.engine.ready = True
        self.assertTrue(wait_for(lambda: self.said))
        time.sleep(0.2)
        self.assertEqual(self.said, ["Bonjour à tous."])
        self.assertEqual(self.told[-1], ("waiting", "Headset is not connected"))   # never "Speak now"
        self.mic.listen()
        self.assertEqual(self.told[-1], ("waiting", "Headset is not connected"))
        self.mic._on_status("ok", "Listening")
        self.assertEqual(self.told[-1], ("ok", ""))

    def test_stop_never_sends_half_a_sentence(self) -> None:
        self.mic.set("fr", True)
        self.speak(2.0)
        self.assertTrue(wait_for(lambda: ("words", "Bonjour à tous.") in self.told))
        self.mic.stop()
        self.assertEqual(self.said, [])

    def test_the_message_when_windows_does_not_allow_it(self) -> None:
        for state in ("waiting", "error", "ok"):
            self.mic._on_status(state, "text")
        self.assertEqual(self.told, [("waiting", "text"), ("error", mic.NOT_ALLOWED), ("ok", "")])


class NeedsTest(test_app.ControllerTest):
    """Only what is needed is loaded."""

    PARTS = test_app.ControllerTest.PARTS | {"Microphone": "mic", "Translator": "translator"}

    def begin(self, **settings) -> None:
        for name, value in ({"speak": True} | settings).items():
            setattr(self.settings, name, value)
        self.controller.settings = self.settings.__class__(**vars(self.settings))
        self.controller.start()
        self.settle()

    def after(self, act, *arguments) -> list:
        self.settle()
        self.journal.clear()
        act(*arguments)
        self.settle()
        return list(self.journal)

    def test_starts_everything_and_stops_sound_first(self) -> None:
        self.begin()
        self.assertNotIn(("mic", "new"), self.journal)          # off until the button is pressed
        self.assertNotIn(("translator", "new"), self.journal)
        self.controller.set_microphone(True)
        self.settle()
        self.journal.clear()
        self.controller.stop()
        self.assertEqual([name for name, what in self.journal][:4], ["mic", "audio", "pipeline", "engine"])

    def test_only_speaking(self) -> None:
        self.begin(captions=False, caption_language="fr", caption_second=True)
        self.assertEqual({name for name, _ in self.journal}, {"chatbox", "xsoverlay"})   # no AI at all
        self.assertIn(mock.call("speech", "off", ""), self.bridge.status.emit.call_args_list)
        self.assertIn(mock.call("audio", "off", ""), self.bridge.status.emit.call_args_list)
        self.assertEqual(self.after(self.controller.set_microphone, True), [("engine", "new"), ("mic", "new")])
        self.assertEqual(self.after(self.controller.set_microphone, False), [("mic", "stop")])
        self.parts["mic"].made[0].finished.assert_called_once()
        self.assertIs(self.parts["mic"].made[0].open, False)
        self.assertEqual(self.after(self.controller.set_microphone, True), [("mic", "new")])    # the AI was still there
        self.assertEqual(self.after(self.controller.rest), [])                             # not while it is on
        self.after(self.controller.set_microphone, False)
        self.assertEqual(self.after(self.controller.rest), [("engine", "stop")])

    def test_captions_off_and_on(self) -> None:
        self.begin()
        self.assertEqual(sorted(self.change(captions=False)), sorted(
            [("sounds", "stop"), ("pipeline", "stop"), ("engine", "stop"), ("audio", "stop")]))
        self.assertEqual(sorted(self.change(captions=True)), sorted(
            [("sounds", "new"), ("engine", "new"), ("pipeline", "new"), ("audio", "new")]))

    def test_captions_off_while_speaking_keeps_the_speech_ai(self) -> None:
        self.begin()
        self.assertEqual(self.after(self.controller.set_microphone, True), [("mic", "new")])
        self.assertEqual(sorted(self.change(captions=False)), [("audio", "stop"), ("pipeline", "stop"), ("sounds", "stop")])
        self.assertEqual(sorted(self.change(captions=True)), [("audio", "new"), ("pipeline", "new"), ("sounds", "new")])

    def test_a_long_pause_unloads_the_ai(self) -> None:
        self.begin(caption_language="fr")
        self.assertEqual(self.after(self.controller.rest), [])                             # nothing is paused
        self.assertEqual(self.after(self.controller.set_paused, True), [])
        self.assertEqual({name for name, _ in self.after(self.controller.rest)},
                         {"translator", "sounds", "pipeline", "engine", "audio"})
        self.assertEqual({what for _, what in self.journal}, {"stop"})
        self.assertEqual({what for _, what in self.after(self.controller.set_paused, False)}, {"new"})
        self.assertEqual(len(self.parts["engine"].made), 2)

    def test_a_pause_keeps_what_replies_and_the_microphone_need(self) -> None:
        self.begin(caption_language="fr", reply_translate=True, reply_language="ko")
        self.controller.set_microphone(True)
        self.controller.set_paused(True)
        self.assertEqual({name for name, _ in self.after(self.controller.rest)}, {"sounds", "pipeline", "audio"})

    def test_off_means_off(self) -> None:
        for change in ({"speak": False}, {"vrchat": False}):
            with self.subTest(change):
                self.begin(speak=True, vrchat=True)
                self.controller.set_microphone(True)
                self.change(**change)
                part = self.parts["mic"].made[-1]
                part.stop.assert_called_once()
                part.finished.assert_not_called()               # the person does not want it any more

    def test_the_last_words_hold_up_nothing(self) -> None:
        self.begin()
        self.controller.set_microphone(True)
        self.settle()
        part = self.parts["mic"].made[0]
        part.finished.return_value = False
        self.controller.set_microphone(False)
        begin = time.monotonic()
        self.assertEqual(self.change(sounds=False), [("sounds", "stop")])
        self.assertLess(time.monotonic() - begin, 0.5)
        part.stop.assert_not_called()
        part.finished.return_value = True
        self.assertTrue(wait_for(lambda: part.stop.called))
        self.assertNotIn(app.WORDS_LOST, str(self.bridge.status.emit.call_args_list))

    def test_last_words_that_are_lost_are_told(self) -> None:
        self.begin()
        self.controller.set_microphone(True)
        self.settle()
        part = self.parts["mic"].made[0]
        part.finished.return_value = False
        with mock.patch.object(app, "LAST_WORDS", 0.2):
            self.controller.set_microphone(False)
        self.assertTrue(wait_for(lambda: part.stop.called))
        self.bridge.status.emit.assert_called_with("notice", "error", app.WORDS_LOST)

    def test_the_fast_ai_stays_after_a_rest(self) -> None:
        self.begin()
        self.parts["engine"].made[0].fast = True           # the Best one had trouble
        self.controller._on_speech_status("ok", "")
        self.controller.set_paused(True)
        self.controller.rest()
        self.settle()
        self.controller.set_paused(False)
        self.settle()
        self.assertEqual(self.parts["engine"].made[1].arguments[1], "fast")
        self.change(model="fast")
        self.change(model="best")
        self.assertEqual(self.parts["engine"].made[-1].arguments[1], "best")

    def test_a_download_goes_on_during_a_long_pause(self) -> None:
        self.begin(caption_language="fr")
        self.controller._translation_status = ("downloading", "")
        self.controller.set_paused(True)
        self.assertNotIn(("translator", "stop"), self.after(self.controller.rest))

    def test_another_caption_language_during_a_long_pause(self) -> None:
        self.begin()
        self.controller.set_paused(True)
        self.controller.rest()
        self.change(caption_language="fr")
        self.assertIn(mock.call("translation", "off", ""), self.bridge.status.emit.call_args_list)

    def test_changes_reach_the_microphone(self) -> None:
        self.begin()
        self.controller.set_microphone(True)
        self.assertEqual(self.change(mic_language="ko"), [])
        self.parts["mic"].made[0].set.assert_called_with("ko", True)
        self.assertEqual(self.change(mic="mic:Other"), [("mic", "stop"), ("mic", "new")])
        self.assertEqual(self.parts["mic"].made[1].arguments[2:5], ("mic:Other", "ko", True))
        self.assertEqual(self.change(model="fast"), [("mic", "stop"), ("pipeline", "stop"), ("engine", "stop"),
                                                     ("engine", "new"), ("pipeline", "new"), ("mic", "new")])

    def test_the_dots_in_vrchat_stay_while_one_of_both_goes_on(self) -> None:
        self.begin()
        typing = self.parts["chatbox"].made[0].typing
        self.controller.typing(True)
        self.controller.typing(True, by="voice")
        self.controller.typing(False)
        typing.assert_called_with(True)
        self.controller.typing(False, by="voice")
        typing.assert_called_with(False)

    def test_no_pop_up_about_captions_that_nobody_wants(self) -> None:
        self.begin(captions=False)
        self.controller.set_microphone(True)
        self.settle()
        with mock.patch.object(self.controller._trouble, "news") as news:
            self.controller._on_speech_status("waiting", "")
        news.assert_not_called()

    def test_old_settings_files(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            path.write_text("{}", "utf-8")
            s = Settings.load(path)
        self.assertEqual((s.captions, s.speak, s.speak_send, s.mic, s.mic_language), (True, False, True, "default", "auto"))
        s.caption_language, s.captions = "fr", False
        self.assertFalse(s.needs_translator())
        self.assertTrue(s.needs_translator(True))


MICS = [Source("default", "Windows microphone", "default"), Source("mic:Headset", "Headset", "mic")]


class WindowTest(test_ui.WindowCase):
    def make(self, **settings):
        window = super().make(**({"speak": True} | settings))
        window.mic_page._list_sources = lambda: MICS
        window.pressed = []
        window.microphone.connect(window.pressed.append)
        window.set_status("audio", "ok", "")
        window.set_status("speech", "ok", "")
        return window

    def words(self, window) -> str:
        return window.speak.words.text()

    def test_hidden_until_wanted(self) -> None:
        w = self.make(speak=False)
        self.assertTrue(w.speak.isHidden())
        w.settings_page.switches["speak"].click()
        self.assertFalse(w.speak.isHidden())
        self.assertFalse(w.speak.button.isChecked())
        w.speak.button.click()
        self.assertEqual(w.pressed, [True])
        w.settings_page.switches["vrchat"].click()
        self.assertTrue(w.speak.isHidden())
        self.assertEqual(w.pressed, [True, False])             # it never stays on where nobody sees it

    def test_what_it_says(self) -> None:
        w = self.make()
        self.assertIn("Press the button", self.words(w))
        w.set_microphone("words", "late")
        self.assertIn("Press the button", self.words(w))
        w.speak.button.click()
        self.assertEqual(w.speak.button.text(), "Microphone on")
        w.set_microphone("ok", "")
        self.assertEqual(self.words(w), "Speak now")
        w.set_microphone("words", "Bonjour")
        self.assertEqual((self.words(w), w.speak.words.newest), ("Bonjour", True))
        w.set_microphone("unclear", "Bonj")
        self.assertIn("Not sent", self.words(w))
        w.set_microphone("ok", "")
        w.set_status("speech", "waiting", "Starting")
        self.assertIn("starting", self.words(w))
        w.set_microphone("error", mic.NOT_ALLOWED)
        self.assertIn("does not work", self.words(w))
        self.assertIn("Windows", w.banner.text())
        w.speak.button.click()
        self.assertIn("Press the button", self.words(w))
        self.assertNotIn("Windows", w.banner.text())

    def test_words_go_out_or_into_the_reply_box(self) -> None:
        w = self.make()
        w.hear_own_words("Bonjour")
        self.assertEqual(w.said, ["Bonjour"])
        w._change("speak_send", False)
        w.reply.edit.setPlainText("Hi")
        w.hear_own_words("Bonjour")
        self.assertEqual((w.said, w.reply.edit.toPlainText()), (["Bonjour"], "Hi Bonjour"))
        w.reply.button.click()
        self.assertEqual(w.said[-1], "Hi Bonjour")
        w._change("speak", False)
        w.hear_own_words("late")
        self.assertEqual((len(w.said), w.reply.edit.toPlainText()), (2, ""))

    def test_without_captions(self) -> None:
        w = self.make(captions=False, caption_language="fr", speak_send=False)
        w.set_status("audio", "off", "")
        w.set_status("speech", "off", "")
        w.set_status("translation", "missing", "")
        self.assertEqual((w.status.words.text(), w.status.light.state), ("Captions are off", "off"))
        self.assertFalse(w.status.pause.isEnabled())
        self.assertEqual(w.translation_notice.text(), "")
        page = w.settings_page
        self.assertFalse(page.caption_language.isEnabled() or page.switches["sounds"].isEnabled())
        page.switches["captions"].click()
        self.assertEqual(w.status.words.text(), "Starting")       # "off" was before
        self.assertTrue(page.caption_language.isEnabled() and w.status.pause.isEnabled())
        w.status.pause.click()
        page.switches["captions"].click()
        self.assertFalse(w.status.pause.isChecked())
        page.switches["speak_send"].click()
        self.assertTrue(w.settings.speak_send)

    def test_choosing_a_microphone_and_a_language(self) -> None:
        w = self.make()
        w.open_settings()
        w.settings_page.mic.click()
        self.assertIs(w.pages.currentWidget(), w.mic_page)
        w.mic_page.rows["mic:Headset"].click()
        self.assertEqual((w.settings.mic, w.settings_page.mic.note), ("mic:Headset", "Headset"))
        w.settings_page.own_language.click()
        w.own_language_page.rows["de"].click()
        self.assertEqual((w.settings.mic_language, w.settings_page.own_language.note), ("de", "German"))
        self.assertIs(w.pages.currentWidget(), w.settings_page)

    def test_everything_fits_into_a_small_window(self) -> None:
        w = self.make(width=400, height=300, caption_language="fr", reply_translate=True, reply_language="ko")
        w.set_status("translation", "missing", "")
        w.speak.button.click()
        w.set_microphone("error", mic.NOT_ALLOWED)
        test_ui.pump()
        self.assertEqual((w.width(), w.height()), (400, 530))
        self.assertLessEqual(w.reply.geometry().bottom(), 530)
        self.assertGreaterEqual(w.banner.height(), w.banner.heightForWidth(400))
        w._change("speak", False)
        self.assertEqual(w.minimumHeight(), 440)
        for width, height in ((400, 530), (740, 530), (900, 600)):
            w = self.make(width=width, height=height)
            w.speak.button.click()
            w.set_microphone("words", "a very long sentence that somebody says without any pause " * 4)
            test_ui.pump()
            self.assertEqual((w.width(), w.height()), (width, height))
            self.assertLessEqual(w.speak.geometry().right(), width)
            self.assertGreater(w.view.height(), 60)


class RealMicrophone(unittest.TestCase):
    def test_hears_the_virtual_one(self) -> None:
        with audio._com():
            device = next((d for d in audio._microphones() if VIRTUAL in d.name), None)
        if device is None:
            self.skipTest("Steam's virtual microphone is not on this PC")
        blocks, news = [], []
        capture = audio.AudioCapture(f"mic:{device.label}", blocks.append, lambda *status: news.append(status),
                                     microphone=True)
        capture.start()
        self.assertTrue(wait_for(lambda: len(blocks) > 60, 6))
        capture.stop()
        self.assertEqual(news[0], ("ok", f"Listening to {device.label}"))
        self.assertTrue(all(len(block) == BLOCK for block in blocks))

    def test_one_that_is_gone(self) -> None:
        news = []
        capture = audio.AudioCapture("mic:Nobody has this", lambda block: None, lambda *status: news.append(status),
                                     microphone=True)
        capture.start()
        self.assertTrue(wait_for(lambda: news))
        capture.stop()
        self.assertEqual(news, [("waiting", "Nobody has this is not connected")])

    def test_the_list(self) -> None:
        self.assertEqual(audio.list_microphones()[0], audio.WINDOWS_MIC)
        with mock.patch.object(audio, "_microphones", side_effect=OSError), self.assertLogs("voicecaptions.audio", "ERROR"):
            self.assertEqual(audio.list_microphones(), [audio.WINDOWS_MIC])


if __name__ == "__main__":
    unittest.main()
