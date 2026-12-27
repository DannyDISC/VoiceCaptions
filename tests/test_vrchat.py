"""The packets are read back here byte by byte with the rules of OSC 1.0, not with the code under test."""

import random
import socket
import struct
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "libs"), str(ROOT)]

from voicecaptions import vrchat
from voicecaptions.vrchat import (
    VRChatChatbox, clean, compose, count_chars, count_lines, fits, osc_message, split_text,
)


def read_osc(packet: bytes) -> tuple[str, str, list]:
    """A strict OSC 1.0 reader. Fails on every byte that the rules do not allow."""
    assert len(packet) % 4 == 0, "the size must be a multiple of 4"

    def read_string(at: int) -> tuple[str, int]:
        end = packet.index(0, at)
        stop = end + 4 - (end - at) % 4  # at least one zero, up to the next multiple of 4
        assert stop % 4 == 0
        assert packet[end:stop] == b"\0" * (stop - end), "padding must be zeros"
        return packet[at:end].decode("utf-8"), stop

    address, at = read_string(0)
    assert address.startswith("/")
    tags, at = read_string(at)
    assert tags.startswith(",")
    values = []
    for tag in tags[1:]:
        if tag == "s":
            value, at = read_string(at)
        elif tag == "i":
            value, at = struct.unpack_from(">i", packet, at)[0], at + 4
        elif tag == "f":
            value, at = struct.unpack_from(">f", packet, at)[0], at + 4
        elif tag in "TF":
            value = tag == "T"
        else:
            raise AssertionError(f"unknown tag {tag}")
        values.append(value)
    assert at == len(packet), "bytes left over"
    return address, tags, values


class Osc(unittest.TestCase):
    def test_known_bytes(self):
        # Written by hand: /chatbox/input is 14 letters (+2 zeros), ",sTF" is 4 (+4 zeros), "Hi" is 2 (+2 zeros).
        self.assertEqual(osc_message("/chatbox/input", "Hi", True, False),
                         b"/chatbox/input\0\0" b",sTF\0\0\0\0" b"Hi\0\0")
        self.assertEqual(osc_message("/chatbox/typing", True), b"/chatbox/typing\0" b",T\0\0")

    def test_example_from_the_osc_page(self):
        self.assertEqual(osc_message("/oscillator/4/frequency", 440.0),
                         bytes.fromhex("2f6f7363 696c6c61 746f722f 342f6672 65717565 6e637900 2c660000 43dc0000"))

    def test_every_padding_length(self):
        for length in range(9):
            text = "x" * length
            self.assertEqual(read_osc(osc_message("/a", text, True)), ("/a", ",sT", [text, True]))

    def test_unicode_and_numbers(self):
        for text in ("Größe façade", "こんにちは", "Привет", "😂💨 burp", "a\nb"):
            self.assertEqual(read_osc(osc_message("/chatbox/input", text, True, True))[2], [text, True, True])
        self.assertEqual(read_osc(osc_message("/n", -5, 0.5))[1:], (",if", [-5, 0.5]))

    def test_zero_inside_text_cannot_end_the_string_early(self):
        self.assertEqual(read_osc(osc_message("/a", "one\0two"))[2], ["onetwo"])


class Text(unittest.TestCase):
    def check(self, text, parts):
        for part in parts:
            self.assertLessEqual(len(part.encode("utf-16-le")) // 2, 144)
            self.assertLessEqual(part.count("\n") + 1, 9)
            self.assertTrue(part.strip())
        return parts

    def test_counts_like_csharp(self):
        self.assertEqual(count_chars("abc"), 3)
        self.assertEqual(count_chars("日本"), 2)
        self.assertEqual(count_chars("😂"), 2)

    def test_short_text_stays_whole(self):
        self.assertEqual(split_text("  Hello   there \t friend "), ["Hello there friend"])
        self.assertEqual(split_text("one\r\ntwo"), ["one\ntwo"])
        self.assertEqual(split_text(" \n "), [])

    def test_exactly_the_limit(self):
        self.assertEqual(len(split_text("a" * 144)), 1)
        self.assertEqual([len(p) for p in split_text("a" * 145)], [144, 1])
        self.assertEqual(len(split_text("😂" * 72)), 1)
        self.assertEqual([len(p) for p in split_text("😂" * 73)], [72, 1])

    def test_split_between_words_loses_nothing(self):
        text = " ".join(f"word{i}" for i in range(200))
        parts = self.check(text, split_text(text))
        self.assertEqual(" ".join(parts), text)
        self.assertTrue(all(len(p) > 130 for p in parts[:-1]), "messages should be well filled")

    def test_long_word_after_short_word(self):
        parts = self.check("", split_text("hi " + "b" * 300 + " bye"))
        self.assertEqual("".join(parts).replace(" ", ""), "hi" + "b" * 300 + "bye")

    def test_joined_emoji_is_never_cut(self):
        for symbol in ("👨‍👩‍👧‍👦", "👍🏽", "❤️", "🇩🇪", "e\u0301"):
            for shift in range(4):
                text = "x" * shift + symbol * 100
                parts = self.check(text, split_text(text))
                self.assertEqual("".join(parts), text)
                for part in parts:
                    self.assertEqual(part.lstrip("x").replace(symbol, ""), "", f"cut {symbol!r}")

    def test_endless_accents(self):
        self.check("", split_text("a" + "\u0301" * 1000))

    def test_too_many_lines(self):
        text = "\n".join(str(i) for i in range(20))
        parts = self.check(text, split_text(text))
        self.assertEqual("\n".join(parts), text)
        self.assertEqual(len(parts), 3)

    def test_broken_letters_and_control_characters(self):
        self.assertEqual(clean("a\ud83db\x07c\x00d\u2028e"), "a b c d e")
        self.assertEqual(count_lines("a" * 144), 6)

    def test_two_languages_share_one_message_when_they_fit(self):
        self.assertEqual(compose("  Привет,  мир "), ["Привет, мир"])
        self.assertEqual(compose("Привет", "Hello"), ["Привет\n(Hello)"])
        self.assertEqual(compose("a\nb", "c\nd"), ["a\nb\n(c\nd)"])
        self.assertEqual(compose("", "Hello"), ["(Hello)"])
        self.assertEqual(compose(" ", " "), [])
        # 3 of the 144 letters are the new line and the brackets.
        self.assertEqual(compose("a" * 100, "b" * 41), ["a" * 100 + "\n(" + "b" * 41 + ")"])
        self.assertEqual(compose("a" * 100, "b" * 42), ["a" * 100, "(" + "b" * 42 + ")"])

    def test_two_languages_that_do_not_fit_leave_one_after_the_other(self):
        first, second = " ".join(["слово"] * 60), " ".join(["word"] * 60)
        parts = self.check("", compose(first, second))
        self.assertTrue(all(map(fits, parts)))
        self.assertEqual(" ".join(parts), f"{first} ({second})")
        self.assertTrue(any(part.startswith("(") for part in parts), "the second language begins a new message")
        lines = compose("1\n2\n3\n4\n5", "6\n7\n8\n9\n10")   # 10 lines, VRChat shows 9
        self.assertEqual(lines, ["1\n2\n3\n4\n5", "(6\n7\n8\n9\n10)"])

    def test_three_languages(self):
        self.assertEqual(compose("Привет", "Hello", "안녕"), ["Привет\n(Hello)\n(안녕)"])
        self.assertEqual(compose("Привет", "", " "), ["Привет"])
        a, b, c = "a" * 80, "b" * 40, "c" * 40
        self.assertEqual(compose(a, b, c), [f"{a}\n({b})", f"({c})"], "as many as fit stand together")
        self.assertEqual(compose(a, c * 2, b), [a, f"({c}{c})\n({b})"])
        long = " ".join(["word"] * 60)   # it does not even fit alone
        parts = compose("Привет", long, "안녕")
        self.assertEqual((parts[0], parts[-1]), ("Привет", "(안녕)"))
        self.assertEqual(" ".join(parts[1:-1]), f"({long})")

    def test_three_languages_lose_nothing(self):
        rng = random.Random(3)
        for _ in range(300):
            texts = [" ".join(rng.choice(("a", "да", "안녕하세요", "wonderful", "😂")) for _ in range(rng.choice((2, 8, 40))))
                     for _ in range(3)]
            parts = compose(*texts)
            self.assertTrue(all(map(fits, parts)))
            self.assertEqual(" ".join(parts).split(), f"{texts[0]} ({texts[1]}) ({texts[2]})".split())


class Sending(unittest.TestCase):
    def setUp(self):
        self.server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.server.bind(("127.0.0.1", 0))  # a free port, never 9000
        self.box = VRChatChatbox("127.0.0.1", self.server.getsockname()[1])

    def tearDown(self):
        self.box.stop()
        self.server.close()

    def receive(self, seconds: float) -> list[tuple[float, str, list]]:
        got, end = [], time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            self.server.settimeout(left)
            try:
                packet = self.server.recv(65536)
            except TimeoutError:
                break
            address, _, values = read_osc(packet)
            got.append((time.monotonic(), address, values))
        return got

    def test_typed_message_is_sent_at_once_with_sound(self):
        start = time.monotonic()
        self.box.say("Hallo 👋")
        (at, address, values), = self.receive(0.5)
        self.assertLess(at - start, 0.2)
        self.assertEqual((address, values), ("/chatbox/input", ["Hallo 👋", True, True]))

    def test_typed_messages_keep_order_and_speed_limit(self):
        for i in range(5):
            self.box.say(f"m{i}")
        got = self.receive(7.0)
        self.assertEqual([v[0] for _, _, v in got], [f"m{i}" for i in range(5)])
        gaps = [b[0] - a[0] for a, b in zip(got, got[1:])]
        self.assertGreater(min(gaps), 1.4)
        self.assertLess(max(gaps), 1.8)
        for t, _, _ in got:
            self.assertLessEqual(sum(t <= u[0] < t + 5 for u in got), 4, "VRChat allows 5 in 5 seconds")

    def test_long_message_gives_time_to_read(self):
        self.box.say("word " * 40)  # 199 letters: two messages
        got = self.receive(6.8)
        self.assertEqual(len(got), 2)
        self.assertGreater(got[1][0] - got[0][0], 5.5)
        self.assertEqual([v[2] for _, _, v in got], [True, False], "only the first part makes a sound")

    def test_a_list_of_messages_is_sent_as_it_is_with_one_sound(self):
        self.box.say(["Привет", "(Hello)"])
        self.box.say("next")
        got = self.receive(5.0)
        self.assertEqual([v for _, _, v in got],
                         [["Привет", True, True], ["(Hello)", True, False], ["next", True, True]])
        self.assertGreater(got[1][0] - got[0][0], 1.9, "time to read the first one")
        self.assertGreater(got[2][0] - got[1][0], 1.4)

    def test_switching_vrchat_off_forgets_typed_words_too(self):
        self.box.say("first")
        self.box.say("second")
        self.box.caption("caption")
        self.assertEqual([v[0] for _, _, v in self.receive(0.3)], ["first"])
        self.box.typing(True)
        self.assertEqual(len(self.receive(0.2)), 1)
        self.assertEqual(self.box.close(), [1])
        self.box.say("third")
        self.box.caption("caption")
        self.assertEqual([(a, v) for _, a, v in self.receive(1.7)], [("/chatbox/typing", [False])])
        self.assertFalse(self.box._thread.is_alive())
        self.box.stop()

    def test_switching_vrchat_off_tells_which_words_were_cut(self):
        self.box.say(["one", "two", "three"])
        self.assertEqual([v[0] for _, _, v in self.receive(0.3)], ["one"])
        self.box.say(["four", "five"])
        self.box.say("six")
        self.assertEqual(self.box.close(), [2, 2, 1])
        self.assertEqual(self.box.close(), [])

    def test_nothing_slips_out_at_the_moment_of_switching_off(self):
        with self.box._wake:   # the sending thread cannot act before all of this has happened
            self.box.say("waits")
            self.box.close()
            self.box.say("late")
        self.assertEqual(self.receive(0.3), [])

    def test_switching_off_while_a_message_leaves(self):
        send = self.box._send

        def slow(packet):
            self.box.close()
            return send(packet)

        self.box._send = slow
        with self.assertNoLogs("voicecaptions.vrchat"):
            self.box.say("old")
            self.assertEqual([v[0] for _, _, v in self.receive(0.4)], ["old"])
        self.assertFalse(self.box._thread.is_alive())

    def test_the_last_words_leave_although_the_program_stops(self):
        self.box.typing(True)
        self.receive(0.2)
        with self.box._wake:   # stop comes before the sending thread can wake up
            self.box._typing_wanted = False
            self.box._typed.append(("bye", True))
            self.box._captions.append("caption")
            self.box._running = False
        self.box.stop()
        self.assertEqual([(a, v) for _, a, v in self.receive(0.3)],
                         [("/chatbox/input", ["bye", True, True]), ("/chatbox/typing", [False])])

    def test_captions_merge_newest_wins_and_wait_for_typed_words(self):
        self.box.say("mine")
        for i in range(100):
            self.box.caption(f"caption number {i}")
        got = self.receive(13.0)
        self.assertEqual(got[0][2], ["mine", True, True])
        self.assertGreater(got[1][0] - got[0][0], 7.9)
        captions = [v for _, _, v in got[1:]]
        self.assertTrue(all(v[1:] == [True, False] for v in captions), "captions are quiet")
        lines = "\n".join(v[0] for v in captions).split("\n")
        self.assertEqual(lines[-1], "caption number 99")
        self.assertLessEqual(len(captions), 3)
        numbers = [int(line.split()[-1]) for line in lines]
        self.assertEqual(numbers, list(range(numbers[0], 100)), "in order, only old ones are gone")

    def test_a_second_language_only_uses_free_room(self):
        self.box.caption("Salut !", "안녕!")
        self.assertEqual([v for _, _, v in self.receive(0.3)], [["Salut !\n(안녕!)", True, False]])
        texts = []
        with self.box._wake:   # nothing leaves by itself now
            for words in ((("Salut !", "안녕!"), ("💨 Fart",)),              # a sound label fits beside it
                          (("a" * 100, "b" * 60),),                         # too long together
                          (("a" * 90, "b" * 9), ("c" * 90, "d" * 9)),       # another line waits
                          (("un", "하나"), ("deux", "둘")),
                          (("e " * 100, "too long"),)):
                for each in words:
                    self.box.caption(*each)
                self.box._caption_at = 0
                while self.box._captions:
                    texts.append(self.box._next_job(time.monotonic())[0][1])
        self.assertEqual(texts[:5], ["Salut !\n(안녕!)\n💨 Fart", "a" * 100, "a" * 90, "c" * 90 + "\n(" + "d" * 9 + ")",
                                     "un\n(하나)\ndeux\n(둘)"])
        self.assertNotIn("too long", " ".join(texts[5:]))

    def test_a_second_language_never_costs_words_of_the_first_one(self):
        with self.box._wake:
            for number in range(20):
                self.box.caption(f"caption number {number}", "x" * 100)
            left = [words for words, _ in self.box._captions]
            self.box._captions.clear()
            for number in range(20):
                self.box.caption(f"caption number {number}")
            self.assertEqual(left, [words for words, _ in self.box._captions])
            self.box._captions.clear()

    def test_typed_message_passes_waiting_captions(self):
        for i in range(30):
            self.box.caption(f"caption number {i}")
        time.sleep(0.2)
        self.box.say("urgent")
        got = self.receive(1.7)
        self.assertEqual(got[1][2][0], "urgent")

    def test_forgotten_captions_are_not_sent_but_typed_words_are(self):
        for i in range(30):
            self.box.caption(f"caption number {i}")
        time.sleep(0.2)
        self.box.forget_captions()
        self.box.say("mine")
        got = [v[0] for _, _, v in self.receive(4.0)]
        self.assertEqual(len(got), 2)   # the first caption was already sent
        self.assertEqual(got[1], "mine")

    def test_typing_dots(self):
        self.box.typing(True)
        time.sleep(0.1)
        self.box.typing(True)
        time.sleep(0.1)
        self.box.typing(False)
        self.assertEqual([(a, v) for _, a, v in self.receive(0.3)],
                         [("/chatbox/typing", [True]), ("/chatbox/typing", [False])])

    def test_stop_hides_typing_dots_and_is_quick(self):
        self.box.typing(True)
        time.sleep(0.1)
        self.box.say("a")
        self.box.say("b")
        time.sleep(0.1)
        start = time.monotonic()
        self.box.stop()
        self.assertLess(time.monotonic() - start, 0.5)
        self.assertEqual(self.receive(0.3)[-1][1:], ("/chatbox/typing", [False]))
        self.box.say("late")  # harmless
        self.assertEqual(self.receive(0.2), [])


class Trouble(unittest.TestCase):
    def test_nobody_listens(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        box = VRChatChatbox("127.0.0.1", port)
        box.typing(True)
        box.say("hello?")
        time.sleep(0.3)
        self.assertTrue(box._thread.is_alive())
        box.stop()
        self.assertFalse(box._thread.is_alive())

    def test_typed_message_survives_a_send_error(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
            server.bind(("127.0.0.1", 0))
            server.settimeout(4)
            box = VRChatChatbox("bad..name", server.getsockname()[1])
            try:
                with self.assertLogs("voicecaptions.vrchat", "WARNING") as logs:
                    box.say("private words")
                    time.sleep(0.3)
                self.assertNotIn("private", "".join(logs.output))
                box._address = ("127.0.0.1", box._address[1])
                self.assertEqual(read_osc(server.recv(65536))[2][0], "private words")
            finally:
                box.stop()

    def test_limits_match_the_documentation(self):
        self.assertEqual((vrchat.MAX_CHARS, vrchat.MAX_LINES), (144, 9))
        self.assertGreaterEqual(vrchat.MIN_GAP, 1.0)


if __name__ == "__main__":
    unittest.main()
