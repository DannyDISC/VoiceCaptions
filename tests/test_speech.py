"""Tests for voicecaptions/speech.py.

Run with:  python -I tests/test_speech.py

These need no graphics card and take a few seconds. Two extra tests use the real speech AI:
set VOICECAPTIONS_ENGINE_TEST=1 and VOICECAPTIONS_CLIPS=<folder with 16 kHz mono WAV files such as de_de_1581.wav>.
"""

from __future__ import annotations

import ctypes
import http.server
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "libs"), str(ROOT)]

import numpy as np

from voicecaptions import pc, speech
from voicecaptions.events import BLOCK, SAMPLE_RATE
from voicecaptions.speech import MISSED, UNCLEAR, UNSURE, Piece, Result, Segmenter, SpeechEngine, SpeechPipeline

VAD = ROOT / "models" / "silero_vad.onnx"


def result(text: str, logprob: float = -0.2, no_speech: float = 0.02, code: str = "en",
           probabilities: dict[str, float] | None = None) -> Result:
    probabilities = {code: 0.98} if probabilities is None else probabilities
    return Result(text, speech.LANGUAGES[code], code, probabilities.get(code, 0.0), no_speech, logprob,
                  (Piece(text, logprob, no_speech),), probabilities)


def blocks(seconds: float, value: float) -> list[np.ndarray]:
    return [np.full(BLOCK, value, np.float32) for _ in range(round(seconds / speech.BLOCK_SECONDS))]


def wait_for(condition, seconds: float = 5.0) -> bool:
    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        if condition():
            return True
        time.sleep(0.005)
    return bool(condition())


class ReadableTest(unittest.TestCase):
    """Which texts are shown."""

    def shown(self, text: str, seconds: float = 3.0, certainty: float = 0.97, **evidence) -> str:
        return speech.readable(result(text, **evidence), seconds, certainty)[0]

    def test_clear_words_stay(self):
        for text in ("Thank you.", "Thank you for watching.", "You", "Bye.", "No.", "Yes.", "I'm sorry.", "Okay.",
                     "See you next time!", "No, no, no, no!"):
            self.assertEqual(self.shown(text, seconds=0.6, logprob=-0.2), text)

    def test_ordinary_talk_is_not_mistaken_for_video_text(self):
        for text in ("See you next week.", "It was translated by the AI, not by me.", "The captions are too small.",
                     "Thank you for the cake.", "I like your new avatar.", "Did you subscribe to Peter?",
                     "Hit the button!", "Like, you have to press the button.", "Like in that one video.",
                     "Captions by Google are so bad.", "Translated by my phone.",
                     "Translated by an AI, he can't hear you.", "Like, I was watching this video.",
                     "Thank you for watching my cat while I was away."):
            self.assertEqual(self.shown(text, logprob=-0.6), text)

    def test_invented_lines_go_when_the_evidence_is_weak(self):
        # These numbers were measured on noise, coughs and silence with both models.
        for text, logprob, no_speech in (("Thank you for watching.", -0.54, 0.90), ("Thanks for watching!", -0.47, 0.89),
                                         ("Thank you for watching. Always be happy.", -0.39, 0.24),
                                         ("And that's it for this video.", -0.90, 0.10),
                                         ("you", -0.48, 0.71), ("Okay.", -0.69, 0.53),
                                         ("I'm sorry. I'm sorry.", -1.27, 0.25),
                                         ("Subtitles by the Amara.org community", -0.32, 0.04)):
            self.assertEqual(self.shown(text, seconds=0.6, certainty=0.55, logprob=logprob, no_speech=no_speech), "", text)

    def test_only_the_invented_end_goes(self):
        self.assertEqual(self.shown("We should go now. Please subscribe to my channel.", logprob=-0.6),
                         "We should go now.")

    def test_tags_are_not_speech(self):
        for text in ("[Music]", "*coughing*", "*fart noise* *fart noise*", "(high pitched tone)", "♪ ♪", "♪♪",
                     "[BLANK_AUDIO]", "(laughs)", "(birds are singing in the tree)", "[Music", "."):
            self.assertEqual(self.shown(text, seconds=1.0), "", text)
        self.assertEqual(self.shown("[laughs] That was funny. *burp*"), "That was funny.")
        self.assertEqual(self.shown("♪ my cat sings all night ♪"), "my cat sings all night")

    def test_tags_about_talking_mean_unclear_speech(self):
        for text in ("[SIDE CONVERSATION]", "[INTERPOSING VOICES]", "(overlapping chatter)", "[Mumbling]"):
            self.assertEqual(self.shown(text), UNCLEAR, text)
            self.assertEqual(self.shown(text, seconds=0.8), "", text)

    def test_remarks_and_swearing_stay(self):
        text = "The house has 12 rooms (the biggest one is the kitchen) and is old."
        self.assertEqual(self.shown(text), text)
        self.assertEqual(self.shown("What the f*** is this s***?"), "What the f*** is this s***?")

    def test_unclear_speech_is_marked(self):
        self.assertEqual(self.shown("He said that he also used the door.", logprob=-0.95),
                         "He said that he also used the door." + UNSURE)

    def test_wrong_translations_in_noise_are_marked(self):
        # Measured: these came from speech with voices behind it, and were wrong.
        for text, logprob, no_speech in (("There were people who were pushing the car seat.", -0.80, 0.31),
                                         ("Hope to finalize a final on the", -0.82, 0.11)):
            self.assertEqual(self.shown(text, logprob=logprob, no_speech=no_speech), text + UNSURE)

    def test_the_person_is_told_when_speech_gave_no_text(self):
        self.assertEqual(self.shown("[inaudible]"), UNCLEAR)
        self.assertEqual(self.shown("(speaking in foreign language)"), UNCLEAR)
        self.assertEqual(self.shown(""), UNCLEAR)
        self.assertEqual(self.shown("Thanks for watching!", seconds=6.6, logprob=-0.74), UNCLEAR)
        self.assertEqual(self.shown("[Music]"), "")                       # music is not speech
        self.assertEqual(self.shown("", seconds=0.5), "")
        self.assertEqual(self.shown("[inaudible]", certainty=0.6), "")

    def test_almost_surely_invented_text_goes(self):
        self.assertEqual(self.shown("I'm going to make a fire.", seconds=1.0, certainty=0.55, logprob=-1.48,
                                    no_speech=0.35, probabilities={"nn": 0.41}, code="nn"), "")

    def test_endless_repeats(self):
        loop = "The first was the best. " * 30
        text = self.shown(loop.strip(), logprob=-0.3)
        self.assertLess(len(text), 120)
        self.assertTrue(text.endswith(UNSURE))
        self.assertEqual(self.shown("go " * 9 + "now", seconds=2), "go go go go… now")
        self.assertLess(len(self.shown("Yeah, " + "ha" * 200)), 30)

    def test_too_many_words_for_the_time(self):
        text = "This is a very long sentence that nobody can say in so little time at all"
        self.assertTrue(self.shown(text, seconds=0.4).endswith(UNSURE))
        self.assertEqual(self.shown(text, seconds=4), text)


class AnswerTest(unittest.TestCase):
    def test_pieces_that_split_a_word(self):
        answer = speech._read_answer({
            "segments": [{"text": " The largest is our kitc", "avg_logprob": -0.2, "no_speech_prob": 0.1},
                         {"text": "hen,\n which is big.", "avg_logprob": -0.4, "no_speech_prob": 0.3}],
            "language_probabilities": {"ja": 0.9, "en": 0.05, "zz": 0.01}}, "auto")
        self.assertEqual(answer.text, "The largest is our kitchen, which is big.")
        self.assertEqual((answer.language, answer.language_code, answer.language_probability), ("Japanese", "ja", 0.9))
        self.assertEqual(answer.no_speech_prob, 0.3)
        self.assertTrue(-0.4 < answer.avg_logprob < -0.2)

    def test_nothing_was_heard(self):
        answer = speech._read_answer({"segments": []}, "de")
        self.assertEqual((answer.text, answer.language, answer.no_speech_prob), ("", "German", 1.0))

    def test_languages(self):
        self.assertEqual(len(speech.LANGUAGES), 100)
        self.assertEqual(speech.LANGUAGES["de"], "German")


class SegmenterTest(unittest.TestCase):
    """Sentences are cut in the right places and no block is lost or sent twice."""

    def run_through(self, pattern: list[tuple[float, float]], loud=lambda i: 0.3):
        """pattern: (seconds, voice probability). Each block carries its own number."""
        segmenter, ended, number = Segmenter(), [], 0
        self.fed = []
        for seconds, probability in pattern:
            for _ in range(round(seconds / speech.BLOCK_SECONDS)):
                block = np.full(BLOCK, loud(number), np.float32)
                block[0] = number * 1e-6   # too small to count as loud
                self.fed.append(probability)
                done = segmenter.push(block, probability, 1000 + number * 0.032, number * 0.032)
                if done:
                    ended.append(done)
                number += 1
        return segmenter, ended

    def numbers(self, sentence) -> list[int]:
        return [round(float(n) * 1e6) for n in sentence.audio()[::BLOCK]]

    def test_one_sentence_with_sound_from_before(self):
        _, ended = self.run_through([(1, 0), (2, 0.9), (1, 0)])
        self.assertEqual(len(ended), 1)
        self.assertAlmostEqual(ended[0].seconds, 2, delta=0.05)
        numbers = self.numbers(ended[0])
        self.assertEqual(numbers[0], 31 - Segmenter.LEAD)
        self.assertEqual(len(numbers), Segmenter.LEAD + 62 + Segmenter.TAIL)
        self.assertAlmostEqual(ended[0].started, 1000 + 31 * 0.032 - 0.032, places=3)

    def test_blips_are_dropped_and_short_words_are_kept(self):
        self.assertEqual(self.run_through([(1, 0), (0.13, 0.7), (1, 0)])[1], [])
        self.assertEqual(len(self.run_through([(1, 0), (0.32, 0.95), (1, 0)])[1]), 1)

    def test_short_gap_inside_a_sentence(self):
        self.assertEqual(len(self.run_through([(1, 0.9), (0.4, 0), (1, 0.9), (1, 0)])[1]), 1)
        self.assertEqual(len(self.run_through([(1, 0.9), (0.7, 0), (1, 0.9), (1, 0)])[1]), 2)

    def test_long_speech_is_cut_without_loss(self):
        quiet = {i for i in range(330, 335)}
        segmenter, ended = self.run_through([(0.5, 0), (40, 0.95), (1, 0)],
                                            loud=lambda i: 0.001 if i in quiet else 0.3)
        self.assertGreaterEqual(len(ended), 4)
        self.assertTrue(all(s.length <= Segmenter.LIMIT for s in ended))
        self.assertTrue(330 <= self.numbers(ended[0])[-1] <= 335)     # cut in the quiet place
        joined = [n for s in ended for n in self.numbers(s)]
        self.assertEqual(joined, list(range(joined[0], joined[-1] + 1)))   # every block once, in order
        voiced = [i for i, p in enumerate(self.fed) if p > 0.5]
        self.assertTrue(set(voiced) <= set(joined))
        self.assertTrue(ended[0].cut)
        self.assertFalse(any(s.seconds < 0.4 for s in ended))

    def test_small_gap_is_enough_after_a_long_time(self):
        _, ended = self.run_through([(10, 0.95), (0.13, 0.1), (3, 0.95), (1, 0)])
        self.assertEqual(len(ended), 2)
        joined = [n for s in ended for n in self.numbers(s)]
        self.assertEqual(len(joined), len(set(joined)))

    def test_flush(self):
        segmenter, _ = self.run_through([(1, 0.9)])
        self.assertIsNotNone(segmenter.flush())
        self.assertIsNone(segmenter.speech)
        self.assertIsNone(segmenter.flush())


class FakeEngine:
    """Answers at once, or as told. It records every request."""

    def __init__(self, answer=None) -> None:
        self.ready = True
        self.requests: list[tuple[int, str, bool, bool]] = []
        self.answer = answer or (lambda audio, language: result("Hello there."))
        self.busy = 0
        self.overlap = False
        self.pause = 0.0

    def translate(self, audio, language="auto", detect=True, timestamps=True):
        self.busy += 1
        self.overlap |= self.busy > 1
        self.requests.append((len(audio) // BLOCK, language, detect, timestamps))
        if self.pause:
            time.sleep(self.pause)
        try:
            return self.answer(audio, language)
        finally:
            self.busy -= 1


class PipelineTest(unittest.TestCase):
    def setUp(self):
        class LoudIsVoice:
            def __init__(self, path): pass
            def reset(self): pass
            def __call__(self, block): return 0.97 if abs(block[1]) > 0.01 else 0.0
        patch = mock.patch.object(speech, "VoiceDetector", LoudIsVoice)
        patch.start()
        self.addCleanup(patch.stop)
        self.captions = []
        self.talking = []

    def make(self, engine, **options) -> SpeechPipeline:
        pipeline = SpeechPipeline(engine, VAD, self.captions.append, self.talking.append, **options)
        self.addCleanup(pipeline.stop)
        return pipeline

    def feed(self, pipeline, seconds, value=0.3, pace=0.0):
        for block in blocks(seconds, value):
            pipeline.feed(block)
            if pace:
                time.sleep(pace)

    @property
    def finals(self):
        return [c for c in self.captions if c.final]

    def test_live_then_final_with_one_id(self):
        engine = FakeEngine(lambda audio, language: result(f"Words {len(audio) // BLOCK}."))
        pipeline = self.make(engine)
        self.feed(pipeline, 3, pace=0.002)
        self.feed(pipeline, 1, 0.0, pace=0.002)
        self.assertTrue(wait_for(lambda: self.finals))
        self.assertGreater(len(self.captions), 2)
        self.assertEqual(len({c.id for c in self.captions}), 1)
        self.assertEqual([c.final for c in self.captions], [False] * (len(self.captions) - 1) + [True])
        self.assertEqual(self.finals[0].language, "English")
        self.assertAlmostEqual(self.finals[0].seconds, 3, delta=0.05)
        self.assertEqual(self.talking, [True, False])
        self.assertFalse(engine.overlap)

    def test_the_answer_from_the_pause_is_used_again(self):
        engine = FakeEngine()
        pipeline = self.make(engine, live=False)
        self.feed(pipeline, 1)
        self.feed(pipeline, 0.3, 0.0)
        self.assertTrue(wait_for(lambda: len(engine.requests) == 1))
        self.feed(pipeline, 0.6, 0.0)
        self.assertTrue(wait_for(lambda: self.finals))
        self.assertEqual(len(engine.requests), 1)
        self.assertEqual(len(self.captions), 1)     # live is off: only the final text

    def test_not_speech_removes_the_live_line(self):
        engine = FakeEngine(lambda audio, language: result("Hello.") if len(audio) < 60 * BLOCK else result("[Music]"))
        pipeline = self.make(engine)
        self.feed(pipeline, 1.5)
        self.assertTrue(wait_for(lambda: self.captions))
        self.feed(pipeline, 2)
        self.feed(pipeline, 1, 0.0)
        self.assertTrue(wait_for(lambda: self.finals))
        self.assertEqual(self.finals[0].text, "")

    def test_nothing_is_sent_for_a_cough(self):
        engine = FakeEngine(lambda audio, language: result("*coughing*"))
        pipeline = self.make(engine)
        self.feed(pipeline, 0.5)
        self.feed(pipeline, 1, 0.0)
        self.assertTrue(wait_for(lambda: engine.requests))
        time.sleep(0.1)
        self.assertEqual(self.captions, [])

    def test_feed_never_waits_and_sentences_stay_in_order(self):
        count = iter(range(1000))
        engine = FakeEngine(lambda audio, language: result(f"Number {next(count)}."))
        engine.pause = 0.15
        pipeline = self.make(engine)
        begin = time.perf_counter()
        for _ in range(8):
            self.feed(pipeline, 1)
            self.feed(pipeline, 0.7, 0.0)
        self.assertLess(time.perf_counter() - begin, 0.6)
        self.assertTrue(wait_for(lambda: len(self.finals) == 8))
        ids = [c.id for c in self.finals]
        self.assertEqual(ids, sorted(ids))
        self.assertFalse(engine.overlap)
        self.assertLessEqual(len(engine.requests), 10)   # no old live work

    def test_speech_waits_until_the_engine_is_ready(self):
        engine = FakeEngine()
        engine.ready = False
        pipeline = self.make(engine)
        self.feed(pipeline, 1)
        self.feed(pipeline, 1, 0.0)
        time.sleep(0.2)
        self.assertEqual((self.captions, engine.requests), ([], []))
        engine.ready = True
        self.assertTrue(wait_for(lambda: self.finals))
        self.assertEqual(self.finals[0].text, "Hello there.")

    def test_a_failed_sentence_is_tried_again(self):
        answers = [None, None, result("At last.")]
        engine = FakeEngine(lambda audio, language: answers.pop(0))
        pipeline = self.make(engine, live=False)
        self.feed(pipeline, 1)
        self.feed(pipeline, 0.7, 0.0)
        self.assertTrue(wait_for(lambda: self.finals))
        self.assertEqual(self.finals[0].text, "At last.")

    def test_missed_words_are_visible(self):
        engine = FakeEngine(lambda audio, language: None)
        with self.assertLogs("voicecaptions.speech", logging.WARNING):
            pipeline = self.make(engine)
            for _ in range(3):
                self.feed(pipeline, 1)
                self.feed(pipeline, 0.7, 0.0)
            self.assertTrue(wait_for(lambda: len(engine.requests) >= 9))
        self.assertTrue(wait_for(lambda: self.finals))
        self.assertEqual([c.text for c in self.finals], [MISSED])   # said once, not three times

    def test_live_words_stay_when_the_final_answer_never_comes(self):
        engine = FakeEngine(lambda audio, language: result("The bridge is", code="de") if engine.good else None)
        engine.good = True
        with self.assertLogs("voicecaptions.speech", logging.WARNING):
            pipeline = self.make(engine)
            for number in (1, 2):
                engine.good = True
                self.feed(pipeline, 1.5)
                self.assertTrue(wait_for(lambda: self.captions and not self.captions[-1].final))
                engine.good = False
                self.feed(pipeline, 0.2)
                self.feed(pipeline, 0.7, 0.0)
                self.assertTrue(wait_for(lambda: len(self.finals) == number))
        self.assertEqual([(c.text, c.language) for c in self.finals], [("The bridge is " + MISSED, "German")] * 2)

    def test_too_much_waiting_speech(self):
        engine = FakeEngine()
        engine.ready = False
        with mock.patch.object(SpeechPipeline, "_BACKLOG", 200):
            pipeline = self.make(engine)
            for _ in range(8):
                self.feed(pipeline, 1)
                self.feed(pipeline, 0.7, 0.0)
            self.assertTrue(wait_for(lambda: self.finals))
            engine.ready = True
            self.assertTrue(wait_for(lambda: len(self.finals) >= 4))
        self.assertEqual(self.finals[0].text, MISSED)
        self.assertEqual({c.text for c in self.finals[1:]}, {"Hello there."})

    def test_errors_do_not_stop_the_worker(self):
        def answer(audio, language):
            raise RuntimeError("broken")
        engine = FakeEngine(answer)
        with self.assertLogs("voicecaptions.speech", logging.ERROR):
            pipeline = self.make(engine, live=False)
            self.feed(pipeline, 1)
            self.feed(pipeline, 0.7, 0.0)
            self.assertTrue(wait_for(lambda: self.finals))
        self.assertEqual(self.finals[0].text, MISSED)
        engine.answer = lambda audio, language: result("Works again.")
        self.feed(pipeline, 1)
        self.feed(pipeline, 0.7, 0.0)
        self.assertTrue(wait_for(lambda: len(self.finals) == 2))
        self.assertEqual(self.finals[1].text, "Works again.")

    def test_sound_that_stops_in_the_middle(self):
        with mock.patch.object(SpeechPipeline, "_NO_SOUND", 0.2):
            pipeline = self.make(FakeEngine())
            self.feed(pipeline, 1.5)
            self.assertTrue(wait_for(lambda: self.finals and self.talking == [True, False]))

    def test_stop(self):
        engine = FakeEngine(lambda audio, language: result("Hello there.", code="de"))
        pipeline = self.make(engine)
        self.feed(pipeline, 1.5)
        self.assertTrue(wait_for(lambda: self.captions))
        engine.pause = 0.3
        self.feed(pipeline, 1.5)
        begin = time.monotonic()
        pipeline.stop()
        self.assertLess(time.monotonic() - begin, 1)
        self.assertTrue(self.captions[-1].final)       # the live line does not stay open
        self.assertEqual((self.captions[-1].text, self.captions[-1].language), ("Hello there.", "German"))
        self.assertEqual(self.talking, [True, False])
        count = len(self.captions)
        self.feed(pipeline, 1.5)
        time.sleep(0.4)
        self.assertEqual(len(self.captions), count)

    def test_ids_are_never_used_twice(self):
        for count in (1, 2):
            pipeline = self.make(FakeEngine(), live=False)
            self.feed(pipeline, 1)
            self.feed(pipeline, 0.7, 0.0)
            self.assertTrue(wait_for(lambda: len(self.finals) == count))
            pipeline.stop()
        self.assertNotEqual(self.finals[0].id, self.finals[1].id)

    def test_a_cut_sentence_is_asked_without_timestamps(self):
        engine = FakeEngine()
        pipeline = self.make(engine, live=False)
        self.feed(pipeline, 13)
        self.assertTrue(wait_for(lambda: engine.requests))
        self.assertFalse(engine.requests[0][3])

    def test_an_answer_that_stopped_too_early(self):
        engine = FakeEngine()
        engine.answer = lambda audio, language: result(
            "and when the" if engine.requests[-1][3] else "and when the water is dry the fish will swim away")
        pipeline = self.make(engine, live=False)
        self.feed(pipeline, 5)
        self.feed(pipeline, 0.7, 0.0)
        self.assertTrue(wait_for(lambda: self.finals))
        self.assertIn("water", self.finals[0].text)

    def test_unclear_pause_gets_one_final_retry_and_no_live_guess(self):
        engine = FakeEngine()
        engine.answer = lambda audio, language: result("[inaudible]" if engine.requests[-1][3] else "Meet me here.")
        pipeline = self.make(engine, language="en")
        pipeline.retry_unclear = True
        self.feed(pipeline, 2)
        self.feed(pipeline, 0.32, 0.0)
        self.assertTrue(wait_for(lambda: pipeline._segmenter.speech.answer is not None))
        self.assertTrue(all(r[3] for r in engine.requests))
        self.feed(pipeline, 0.6, 0.0)
        self.assertTrue(wait_for(lambda: self.finals))
        self.assertEqual([r[1:] for r in engine.requests if not r[3]], [("en", False, False)])
        self.assertEqual(len(self.captions), 1)
        self.assertTrue(self.finals[0].recovered)
        self.assertEqual(self.finals[0].text, "Meet me here." + UNSURE)

    def test_retry_is_optional_and_never_fills_in_noise(self):
        for first, enabled, expected in (("[Music]", True, []), ("[inaudible]", False, [UNCLEAR]),
                                         ("I am here.", True, ["I am here."])):
            with self.subTest(first=first):
                self.captions.clear()
                engine = FakeEngine(lambda audio, language: result(first))
                pipeline = self.make(engine, live=False)
                pipeline.retry_unclear = enabled
                self.feed(pipeline, 2)
                self.feed(pipeline, 0.7, 0.0)
                self.assertTrue(wait_for(lambda: engine.requests and not pipeline._finished and not pipeline._working))
                self.assertEqual([c.text for c in self.captions], expected)
                self.assertEqual(len(engine.requests), 1)
                pipeline.stop()

    def test_rejects_a_weak_answer_filler_or_invented_subtitles(self):
        for second in (None, result(""), result("Thank you."), result("Thanks for watching!"),
                       result("I like that.", logprob=-0.9), result("Come on!", no_speech=0.8), result("Yes.")):
            with self.subTest(second=second):
                self.captions.clear()
                engine = FakeEngine()
                engine.answer = lambda audio, language: result("") if engine.requests[-1][3] else second
                pipeline = self.make(engine, live=False)
                pipeline.retry_unclear = True
                self.feed(pipeline, 4)
                self.feed(pipeline, 0.7, 0.0)
                self.assertTrue(wait_for(lambda: self.finals))
                self.assertEqual([c.text for c in self.captions], [UNCLEAR])
                self.assertFalse(self.finals[0].recovered)
                self.assertEqual(len(engine.requests), 2)
                pipeline.stop()

    def test_retries_with_auto_when_first_language_is_unknown(self):
        engine = FakeEngine()
        engine.answer = lambda audio, language: (result("", probabilities={}) if engine.requests[-1][3]
                                                  else result("Here we go!", code="de"))
        pipeline = self.make(engine, live=False)
        pipeline.retry_unclear = True
        self.feed(pipeline, 2)
        self.feed(pipeline, 0.7, 0.0)
        self.assertTrue(wait_for(lambda: self.finals))
        self.assertEqual(engine.requests[-1][1:], ("auto", True, False))
        self.assertEqual(self.finals[0].language, "German")
        self.assertFalse(pipeline._recent)

    def test_old_or_queued_lines_do_not_get_an_extra_request(self):
        engine = FakeEngine(lambda audio, language: result(""))
        engine.ready = False
        pipeline = self.make(engine, live=False)
        pipeline.retry_unclear = True
        for _ in range(2):
            self.feed(pipeline, 2)
            self.feed(pipeline, 0.7, 0.0)
        with pipeline._changed:
            pipeline._finished[-1].last_time -= 3
            engine.ready = True
            pipeline._changed.notify()
        self.assertTrue(wait_for(lambda: len(self.finals) == 2))
        self.assertEqual(len(engine.requests), 2)
        self.assertEqual([c.text for c in self.finals], [UNCLEAR, UNCLEAR])

    def test_a_longer_bad_answer_does_not_replace_real_words(self):
        engine = FakeEngine()
        engine.answer = lambda audio, language: result(
            "Wait for me!" if engine.requests[-1][3] else "[speech in a foreign language]")
        pipeline = self.make(engine, live=False)
        pipeline.retry_unclear = True
        self.feed(pipeline, 5)
        self.feed(pipeline, 0.7, 0.0)
        self.assertTrue(wait_for(lambda: self.finals))
        self.assertEqual(self.finals[0].text, "Wait for me!")

    def test_noise_needs_two_matching_edges_and_the_original_is_untouched(self):
        one = speech.Speech([], [], time.monotonic())
        one.first, one.last = 10, 71
        rng = np.random.default_rng(8)
        sound = rng.normal(0, 0.05, 80 * BLOCK).astype(np.float32)
        job = speech._Job(one, "final", sound, one.last, 2.0, 0.94, time.monotonic())
        saved = sound.copy()
        background = speech._background(job)
        cleaned = speech._reduce_noise(sound, background)
        self.assertEqual(cleaned.shape, sound.shape)
        self.assertTrue(np.all(np.isfinite(cleaned)))
        self.assertLess(np.std(cleaned), np.std(sound) * 0.6)
        np.testing.assert_array_equal(sound, saved)
        sound[:7 * BLOCK] *= 0.01
        self.assertIsNone(speech._background(job))
        sound[72 * BLOCK:] *= 0.01
        self.assertIsNone(speech._background(job))

    def test_noisy_caption_requires_a_stronger_reading_in_the_same_language(self):
        for second, expected, recovered in (
            (result("I am deaf.", -0.15), "I am deaf. (?)", True),
            (result("I am lost.", -0.67), "I am left. (?)", False),
            (result("I am lost.", -0.17, code="de"), "I am left. (?)", False),
            (None, "I am left. (?)", False),
        ):
            with self.subTest(second=second):
                self.captions.clear()
                engine = FakeEngine()
                engine.answer = lambda audio, language: result("I am left.", -0.65) if engine.requests[-1][3] else second
                pipeline = self.make(engine, live=False)
                pipeline.retry_unclear = True
                # The fake detector treats only the second sample of each block as the voice.
                noise = np.random.default_rng(1).normal(0, 0.1, (90, BLOCK)).astype(np.float32)
                noise[:, 1] = 0
                noise[10:70, 1] = 0.4
                for block in noise:
                    pipeline.feed(block)
                self.assertTrue(wait_for(lambda: self.finals))
                self.assertEqual(len(engine.requests), 2)
                self.assertEqual((self.finals[0].text, self.finals[0].recovered), (expected, recovered))
                pipeline.stop()

    def two_people(self, engine, **options):
        """Someone talks for 2 s, and 0.3 s later someone else for 2 s."""
        pipeline = self.make(engine, live=False, **options)
        for seconds, value in ((2, 0.3), (0.3, 0.0), (2, 0.2), (0.7, 0.0)):
            self.feed(pipeline, seconds, value)
        self.assertTrue(wait_for(lambda: self.finals))
        return self.finals[0]

    @staticmethod
    def german_then_english(audio, language):
        """Like Whisper: one language for all of the sound, and the other person is left out."""
        german, english = (np.abs(audio) > 0.25).any(), (np.isclose(np.abs(audio), 0.2, atol=0.01)).any()
        return result("How are you?", code="de") if german else result("I am fine.") if english else result("")

    def test_two_people_in_two_languages(self):
        final = self.two_people(FakeEngine(self.german_then_english))
        self.assertEqual(final.text, "How are you? I am fine.")
        self.assertEqual(final.language, "")

    def test_one_language_is_not_taken_apart(self):
        engine = FakeEngine(lambda audio, language: result("Hello there."))
        self.assertEqual(self.two_people(engine).text, "Hello there.")
        self.captions.clear()
        engine = FakeEngine(self.german_then_english)
        self.assertEqual(self.two_people(engine, language="de").text, "How are you?")
        self.assertEqual({request[1] for request in engine.requests}, {"de"})   # the person chose the language

    def test_a_chosen_language_is_used(self):
        engine = FakeEngine(lambda audio, language: result("Hello.", code=language, probabilities={}))
        pipeline = self.make(engine, language="de", live=False)
        self.feed(pipeline, 1)
        self.feed(pipeline, 0.7, 0.0)
        self.assertTrue(wait_for(lambda: self.finals))
        self.assertEqual({r[1] for r in engine.requests}, {"de"})
        self.assertEqual(self.finals[0].language, "German")

    def test_unsure_language_follows_the_conversation(self):
        heard = [{"de": 0.99}, {"ro": 0.38, "de": 0.26}, {"ja": 0.97}]
        engine = FakeEngine()

        def answer(audio, language):
            measured = heard[len(self.finals)]
            code = max(measured, key=measured.get) if language == "auto" else language
            return result("Hello there.", code=code, probabilities=measured)
        engine.answer = answer
        pipeline = self.make(engine, live=False)
        for number in range(3):
            self.feed(pipeline, 1.2)
            self.feed(pipeline, 0.7, 0.0)
            self.assertTrue(wait_for(lambda: len(self.finals) == number + 1))
            time.sleep(0.05)
        # The second is unsure and stays German. The third is clearly another language.
        self.assertEqual([c.language for c in self.finals], ["German", "German", "Japanese"])
        self.assertEqual([r[1] for r in engine.requests], ["auto", "de", "de", "ja"])


class EngineRequestTest(unittest.TestCase):
    """What the engine sends, with a stand-in for whisper-server.exe."""

    def setUp(self):
        test = self
        self.bodies: list[bytes] = []
        self.reply = json.dumps({"segments": [{"text": " Hi.", "avg_logprob": -0.1, "no_speech_prob": 0.0}],
                                 "language_probabilities": {"de": 0.9}}).encode()

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                test.bodies.append(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(200)
                self.send_header("Content-Length", str(len(test.reply)))
                self.end_headers()
                self.wfile.write(test.reply)

            def log_message(self, *_): pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.engine = SpeechEngine(ROOT, "fast", lambda *_: None)
        self.engine._port = server.server_port
        self.engine._ready.set()
        self.sound = np.full(SAMPLE_RATE, 0.001, np.float32)

    def field(self, name: str) -> str:
        return self.bodies[-1].split(f'name="{name}"\r\n\r\n'.encode())[1].split(b"\r\n")[0].decode()

    def test_request(self):
        answer = self.engine.translate(self.sound)
        self.assertEqual((answer.text, answer.language), ("Hi.", "German"))
        self.assertEqual((self.field("language"), self.field("translate"), self.field("no_timestamps")),
                         ("auto", "true", "false"))
        samples = np.frombuffer(self.bodies[-1].split(b"data")[-1][4:4 + 2 * SAMPLE_RATE], "<i2")
        self.assertGreater(samples.max(), 3000)    # quiet sound was made louder

    def test_unknown_language_is_never_sent(self):
        # whisper-server.exe crashes on a code that it does not know.
        self.engine.translate(self.sound, "xx")
        self.assertEqual(self.field("language"), "auto")
        self.engine.translate(self.sound, "yue")    # the small model has no Cantonese
        self.assertEqual(self.field("language"), "zh")

    def test_bad_answers(self):
        with self.assertLogs("voicecaptions.speech", logging.WARNING):
            self.reply = b'{"error": "failed to process audio"}'
            self.assertIsNone(self.engine.translate(self.sound))
            self.assertTrue(self.engine.ready)
            for self.reply in (b"garbage", b"{}"):
                self.engine._ready.set()
                self.assertIsNone(self.engine.translate(self.sound))
                self.assertFalse(self.engine.ready)

    def test_a_server_that_refuses_everything_is_replaced(self):
        good, bad = self.reply, b'{"error": "failed to process audio"}'
        with self.assertLogs("voicecaptions.speech", logging.WARNING):
            for self.reply in [bad] * 4 + [good] + [bad] * 4:     # one good answer in between: it still works
                self.engine.translate(self.sound)
            self.assertTrue(self.engine.ready)
            self.reply = bad
            self.assertIsNone(self.engine.translate(self.sound))
        self.assertFalse(self.engine.ready)

    def test_not_started(self):
        engine = SpeechEngine(ROOT, "best", lambda *_: None)
        self.assertFalse(engine.ready)
        self.assertIsNone(engine.translate(self.sound))
        engine.stop()

    def test_missing_files(self):
        told = []
        engine = SpeechEngine(ROOT / "nothing here", "best", lambda *status: told.append(status))
        with self.assertLogs("voicecaptions.speech", logging.ERROR):
            engine.start()
            self.assertTrue(wait_for(lambda: told))
            engine.stop()
        self.assertEqual(told[0][0], "error")


@unittest.skipUnless(VAD.is_file(), "the voice detector model is not there")
class VoiceDetectorTest(unittest.TestCase):
    def highest(self, sound: np.ndarray) -> float:
        detector = speech.VoiceDetector(VAD)
        sound = sound.astype(np.float32)
        return max(detector(sound[i:i + BLOCK]) for i in range(0, len(sound) - BLOCK + 1, BLOCK))

    def test_these_are_not_voices(self):
        time_ = np.arange(3 * SAMPLE_RATE) / SAMPLE_RATE
        self.assertLess(self.highest(np.zeros(3 * SAMPLE_RATE)), Segmenter.STAY)
        self.assertLess(self.highest(np.random.default_rng(1).normal(0, 0.1, 3 * SAMPLE_RATE)), Segmenter.START)
        self.assertLess(self.highest(0.3 * np.sin(2 * np.pi * 440 * time_)), Segmenter.START)


    def test_quiet_sound_is_made_louder(self):
        detector, given = speech.VoiceDetector(VAD), []
        run = detector._session.run

        class Spy:
            def run(self, names, inputs):
                given.append(float(np.abs(inputs["input"][0, -BLOCK:]).max()))
                return run(names, inputs)
        detector._session = Spy()
        wave_ = np.sin(np.arange(BLOCK) * 0.1).astype(np.float32)
        for loudness in (0.002, 0.5, 0.002):
            detector(wave_ * loudness)
        self.assertAlmostEqual(given[0], 0.1, places=2)
        self.assertAlmostEqual(given[1], 0.5, places=2)     # loud sound is not changed
        self.assertLess(given[2], 0.01)                     # and the quiet sound right after it stays quiet


CLIPS = Path(os.environ.get("VOICECAPTIONS_CLIPS", "nothing"))


FAKE_SERVER = r"""
import ctypes, json, os, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
kind, args = sys.argv[1], sys.argv[2:]
if os.path.exists("gone"): kind = "no card"
sent_before = []
def end(code):
    sys.stdout.flush(); ctypes.windll.kernel32.ExitProcess(ctypes.c_uint(code))
if kind == "old": end(0xC000001D)
if kind == "no file": end(0xC0000135)
if kind == "damaged": end(0xC000007B)
if kind != "no card":
    print("ggml_vulkan: Found 3 Vulkan devices:")
    print("ggml_vulkan: 0 = Intel(R) Iris(R) Xe Graphics (Intel Corporation) | uma: 1 | fp16: 1")
    if kind != "hidden":
        print("ggml_vulkan: 1 = NVIDIA GeForce RTX 3050 (NVIDIA) | uma: 0 | fp16: 1")
        print("ggml_vulkan: 2 = NVIDIA GeForce RTX 4070 (NVIDIA) | uma: 0 | fp16: 1")
if "none" in args: end(3)
safe = "-nfa" in args and os.environ.get("GGML_VK_DISABLE_COOPMAT") == os.environ.get("GGML_VK_DISABLE_COOPMAT2") == "1"
if kind == "crash" and not safe: end(0xC0000005)
big = "large" in args[args.index("-m") + 1]
if kind == "memory" and "large" in args[args.index("-m") + 1]:
    print("ggml_vulkan: vk::Device::allocateMemory: ErrorOutOfDeviceMemory"); end(0xC0000409)
print("whisper_backend_init_gpu: no GPU found" if kind == "no card" else "using device " + args[args.index("--device") + 1])
class Answer(BaseHTTPRequestHandler):
    def do_GET(self):
        sent = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        sent_before.append(bool(sent))
        if sent and (kind == "slow" or kind == "slow once" and sum(sent_before) == 2 or kind == "slow best" and "large" in args[args.index("-m") + 1]): time.sleep(0.4)
        if sent and kind == "hang" and not safe: time.sleep(60)
        if len(sent) > 90000 and (kind == "reset" and not safe or kind == "reset again" and big): end(0xC0000374)
        if len(sent) > 90000 and kind == "stuck" and not safe: time.sleep(60)
        body = json.dumps({"segments": []}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    do_POST = do_GET
    def log_message(self, *_): pass
sys.stdout.flush()
HTTPServer(("127.0.0.1", int(args[args.index("--port") + 1])), Answer).serve_forever()
"""


class OtherPcTest(unittest.TestCase):
    """PCs that are not here: other graphics cards, too little memory, old processors, bad drivers."""

    def start(self, kind: str, model: str = "best", *, avx2: bool = True, **options) -> SpeechEngine:
        class Engine(SpeechEngine):
            _FIRST_SECONDS = 1
            _SLOW_SECONDS = 0.3

            def _command(self, *arguments):
                return [sys.executable, "-I", "-c", FAKE_SERVER, kind, *super()._command(*arguments)[1:]]

        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("engine/bin/Release/whisper-server.exe", "models/ggml-large-v3-q5_0.bin", "models/ggml-medium-q5_0.bin"):
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).touch()
        self.told, self.notes = [], []
        with mock.patch.object(pc, "has_avx2", return_value=avx2):
            engine = Engine(folder, model, lambda *status: self.told.append(status), on_note=self.notes.append, **options)
        self.addCleanup(engine.stop)
        cards = [pc.Card("NVIDIA GeForce RTX 4070", "1", 12 * pc.GB), pc.Card("NVIDIA GeForce RTX 3050", "1", 4 * pc.GB)]
        self.enterContext(mock.patch.object(pc, "cards", return_value=cards))
        self.enterContext(self.assertLogs("voicecaptions.speech"))
        engine.start()
        return engine

    def test_the_fastest_card_is_used(self):
        engine = self.start("fine")
        self.assertTrue(wait_for(lambda: engine.ready, 20))
        self.assertEqual(engine._card, (2, "NVIDIA GeForce RTX 4070"))
        self.assertEqual(engine.summary, "Speech AI in use: Best, on NVIDIA GeForce RTX 4070, safe graphics mode off")
        self.assertEqual(([state for state, _ in self.told], self.notes), (["waiting", "ok"], []))

    def test_too_little_graphics_memory(self):
        engine = self.start("memory")
        self.assertTrue(wait_for(lambda: engine.ready, 20))
        self.assertIn("Speech AI in use: Fast", engine.summary)
        self.assertIn("The Fast AI is used until", self.notes[0])
        self.assertNotIn("error", [state for state, _ in self.told])

    def test_a_driver_that_crashes(self):
        engine = self.start("crash")
        self.assertTrue(wait_for(lambda: engine.ready, 30))
        self.assertIn("Best", engine.summary)
        self.assertIn("safe graphics mode on", engine.summary)
        self.assertEqual(len(self.notes), 1)

    def ask(self, engine: SpeechEngine) -> object:
        """Three seconds of sound: longer than the noise at the start, so only this can bring the trouble."""
        self.assertTrue(wait_for(lambda: engine.ready, 30))
        return engine.translate(np.zeros(3 * 16000, np.float32))

    def test_windows_restarts_the_graphics_card_once(self):
        engine = self.start("reset")
        self.assertIsNone(self.ask(engine))
        self.assertTrue(wait_for(lambda: engine.safe and engine.ready, 30))   # at once, not after a second time
        self.assertIsNotNone(self.ask(engine))
        self.assertIn("Best", engine.summary)
        self.assertEqual(len(self.notes), 1)
        self.assertIn("The graphics card had a problem.", self.notes[0])

    def test_windows_restarts_the_graphics_card_again(self):
        engine = self.start("reset again")
        self.ask(engine)
        self.assertTrue(wait_for(lambda: engine.safe, 30))
        self.ask(engine)
        self.assertTrue(wait_for(lambda: "Fast" in engine.summary, 30))
        self.assertIsNotNone(self.ask(engine))
        self.assertEqual(len(self.notes), 2)

    def test_a_request_that_hangs(self):
        with mock.patch.object(SpeechEngine, "_REQUEST_SECONDS", 1):
            engine = self.start("stuck")
            self.assertIsNone(self.ask(engine))
            self.assertTrue(wait_for(lambda: engine.safe and engine.ready, 30))
            self.assertIsNotNone(self.ask(engine))

    def test_a_reset_after_a_long_good_run_counts_too(self):
        engine = self.start("reset")
        self.assertTrue(wait_for(lambda: engine.ready, 30))
        engine._GOOD_RUN = 0
        self.ask(engine)
        self.assertTrue(wait_for(lambda: engine.safe, 30))

    def test_safe_mode_from_the_start(self):
        engine = self.start("crash", safe=True)
        self.assertTrue(wait_for(lambda: engine.ready, 20))
        self.assertEqual(self.notes, [])

    def test_a_card_that_is_too_slow_for_the_best_ai(self):
        engine = self.start("slow best")
        self.assertTrue(wait_for(lambda: engine.ready, 20))
        self.assertIn("Speech AI in use: Fast", engine.summary)
        self.assertEqual(self.notes, ["The graphics card is too slow for the Best AI. "
                                      "The Fast AI is used until you open the program again."])

    def test_a_card_that_is_slow_only_once(self):
        engine = self.start("slow once")
        self.assertTrue(wait_for(lambda: engine.ready, 20))
        self.assertIn("Best", engine.summary)
        self.assertEqual(self.notes, [])

    def test_a_card_that_is_away_for_a_moment(self):
        engine = self.start("fine")
        self.assertTrue(wait_for(lambda: engine.ready, 20))
        gone = engine._model.with_name("gone")   # as during an update of the driver
        gone.touch()
        engine._process.kill()
        self.assertTrue(wait_for(lambda: self.told[-1] == ("error", SpeechEngine._NO_CARD), 20))
        gone.unlink()
        self.assertTrue(wait_for(lambda: engine.ready, 20))
        self.assertEqual((engine._card[0], self.told[-1][0]), (2, "ok"))

    def test_crashes_before_a_long_good_run_are_forgotten(self):
        engine = self.start("fine")
        self.assertTrue(wait_for(lambda: engine.ready, 20))
        engine._GOOD_RUN, engine._crashes, first = 0, 5, engine._process
        first.kill()
        self.assertTrue(wait_for(lambda: engine.ready and engine._process is not first, 20))
        self.assertIn("safe graphics mode off", engine.summary)

    def test_a_card_that_is_slow_with_both(self):
        engine = self.start("slow")
        self.assertTrue(wait_for(lambda: engine.ready, 20))
        self.assertIn("Speech AI in use: Fast", engine.summary)
        self.assertIn("captions come late", self.notes[-1])

    def test_a_driver_that_hangs(self):
        engine = self.start("hang")
        self.assertTrue(wait_for(lambda: engine.ready, 30))
        self.assertIn("safe graphics mode on", engine.summary)
        self.assertIn("Speech AI in use: Fast", engine.summary)
        self.assertEqual(len(self.notes), 2)

    def test_a_laptop_that_hides_the_fast_card(self):
        engine = self.start("hidden")
        self.assertTrue(wait_for(lambda: engine.ready, 20))
        self.assertEqual(engine._card, (0, "Intel(R) Iris(R) Xe Graphics"))
        self.assertIn("not the NVIDIA GeForce RTX 4070", self.notes[0])
        self.assertIn("Not used: NVIDIA GeForce RTX 4070", engine.summary)

    def test_windows_shows_no_error_boxes(self):
        ctypes.windll.kernel32.SetErrorMode(0)
        engine = self.start("fine")
        self.assertTrue(wait_for(lambda: engine.ready, 20))
        self.assertEqual(ctypes.windll.kernel32.GetErrorMode() & 3, 3)

    def test_reasons_that_stay_are_named_once(self):
        for kind, words in (("old", "cannot run on this processor"), ("no file", "missing or damaged"),
                            ("damaged", "missing or damaged"), ("no card", "No graphics card")):
            with self.subTest(kind):
                engine = self.start(kind)
                self.assertTrue(wait_for(lambda: self.told and self.told[-1][0] == "error", 20))
                self.assertIn(words, self.told[-1][1])
                self.assertTrue(wait_for(lambda: not engine._thread.is_alive(), 5))
                self.assertFalse(engine.ready)

    def test_a_processor_without_avx2(self):
        def prepare(root):
            folder = root / "bin" / "Experimental"
            folder.mkdir()
            (folder / "whisper-server.exe").touch()
            return folder
        with mock.patch("setup.compatible_engine", side_effect=prepare) as copied:
            engine = self.start("fine", model="fast", avx2=False)
            self.assertTrue(wait_for(lambda: self.told and self.told[-1][0] == "ok", 15))
            copied.assert_called_once_with(engine._engine_dir)
            self.assertTrue(engine.ready)
            self.assertEqual(engine._exe.parent.name, "Experimental")
            self.assertIn(SpeechEngine.EXPERIMENTAL, engine.summary)
            self.assertEqual(self.notes, [])
            self.assertIsNotNone(self.ask(engine))

    def test_a_broken_portable_library_never_runs_the_avx2_one(self):
        with mock.patch("setup.compatible_engine", side_effect=ValueError("bad hash")):
            engine = self.start("fine", avx2=False)
            self.assertTrue(wait_for(lambda: self.told, 5))
            self.assertEqual(self.told, [("error", SpeechEngine._COMPAT_MISSING)])
            self.assertFalse(engine.ready)
            self.assertIsNone(engine._process)

    def test_an_unsupported_instruction_in_experimental_mode_stops_once(self):
        with mock.patch("setup.compatible_engine", side_effect=lambda root: root / "bin" / "Release"):
            engine = self.start("old", avx2=False)
            self.assertTrue(wait_for(lambda: not engine._thread.is_alive(), 10))
            self.assertEqual([text for state, text in self.told if state == "error"], [SpeechEngine._TOO_OLD])
            self.assertFalse(engine.ready)


class PcTest(unittest.TestCase):
    def test_this_pc(self):
        text = pc.describe()
        self.assertIn("Processor: ", text)
        self.assertNotIn(os.environ["USERNAME"].lower(), text.lower())
        self.assertEqual("no AVX2" in text, not pc.has_avx2())

    def test_cards_that_are_no_longer_in_the_pc(self):
        self.assertTrue(pc.cards())
        with mock.patch.object(pc, "_present", return_value=set()):
            self.assertEqual(pc.cards(), [])

    def test_the_first_ai_size(self):
        for memory, size in (((), "fast"), ((0.5,), "fast"), ((4,), "fast"), ((8,), "fast"), ((10,), "best"), ((24, 0.5), "best")):
            with mock.patch.object(pc, "cards", return_value=[pc.Card("x", "1", int(m * pc.GB)) for m in memory]):
                self.assertEqual(pc.suggested_model(), size, memory)


@unittest.skipUnless(os.environ.get("VOICECAPTIONS_ENGINE_TEST") == "1" and CLIPS.is_dir(), "needs the graphics card")
class RealEngineTest(unittest.TestCase):
    def clip(self, name: str) -> np.ndarray:
        with wave.open(str(CLIPS / f"{name}.wav"), "rb") as file:
            sound = np.frombuffer(file.readframes(file.getnframes()), "<i2").astype(np.float32) / 32768
        return np.concatenate([sound, np.zeros(SAMPLE_RATE, np.float32)])

    def test_real_speech_and_real_noise(self):
        told, captions = [], []
        engine = SpeechEngine(ROOT, "fast", lambda *status: told.append(status))
        engine.start()
        try:
            self.assertTrue(wait_for(lambda: engine.ready, 60))
            self.assertEqual([state for state, _ in told], ["waiting", "ok"])
            pipeline = SpeechPipeline(engine, VAD, captions.append, lambda _: None)
            for name in ("fart_1", "de_de_1581", "cough_1", "en_us_1548"):
                sound = self.clip(name)
                begin = time.monotonic()
                for i in range(len(sound) // BLOCK):
                    time.sleep(max(0.0, begin + (i + 1) * speech.BLOCK_SECONDS - time.monotonic()))
                    pipeline.feed(sound[i * BLOCK:(i + 1) * BLOCK])
            pipeline.stop()
            finals = [c for c in captions if c.final]
            self.assertEqual([c.language for c in finals], ["German", "English"])
            self.assertIn("widest river", finals[0].text)
            self.assertIn("satellite", finals[1].text)
            self.assertLess(max(c.delay for c in finals), 1.5)
        finally:
            process = engine._process
            engine.stop()
        self.assertIsNotNone(process.poll())

    def test_the_server_ends_with_the_program(self):
        code = ("import sys, time; sys.path[:0] = sys.argv[1:3]\n"
                "from pathlib import Path; from voicecaptions.speech import SpeechEngine\n"
                "engine = SpeechEngine(Path(sys.argv[2]), 'fast', lambda *_: None); engine.start()\n"
                "while not engine.ready: time.sleep(0.05)\n"
                "print(engine._process.pid, flush=True); time.sleep(60)")
        with subprocess.Popen([sys.executable, "-I", "-c", code, str(ROOT / "libs"), str(ROOT)],
                              stdout=subprocess.PIPE, text=True) as program:
            pid = program.stdout.readline().strip()
            program.kill()
        time.sleep(0.5)
        listed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        self.assertNotIn("whisper-server", listed)


if __name__ == "__main__":
    unittest.main()
