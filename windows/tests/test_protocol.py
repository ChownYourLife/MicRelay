import unittest

import helpers  # noqa: F401  (sets up import paths)
import numpy as np
from micrelay_pc import protocol as P
from micrelay_pc.client import RelayClient, parse_code, parse_host
from micrelay_pc.jitter import JitterBuffer


class ProtocolTest(unittest.TestCase):
    def test_round_trips(self):
        self.assertEqual(P.parse(P.build_hello(7, 123456, "DESKTOP-1")), P.Hello(7, 123456, "DESKTOP-1"))
        self.assertEqual(P.parse(P.build_bye(0xFFFFFFFF)), P.Bye(0xFFFFFFFF))
        self.assertEqual(P.parse(P.build_reject(9, P.REJECT_BAD_CODE)), P.Reject(9, 1))
        self.assertEqual(P.parse(P.build_announce(0xDEADBEEF, 44100, 50505, True, "Pixel")),
                         P.Announce(0xDEADBEEF, 44100, 50505, True, "Pixel"))
        self.assertEqual(P.parse(P.build_welcome(5, 42, 48000, True, False, "Galaxy")),
                         P.Welcome(5, 42, 48000, True, False, "Galaxy"))
        pcm = bytes(range(256)) * 3 + bytes(192)
        audio = P.parse(P.build_audio(5, 0xFFFFFFFF, 48000, pcm, muted=True))
        self.assertEqual((audio.session, audio.seq, audio.sample_rate, audio.muted, audio.channels, audio.pcm),
                         (5, 0xFFFFFFFF, 48000, True, 1, pcm))
        self.assertEqual(P.parse(P.build_discover()), "discover")

    def test_audio_header_is_18_bytes(self):
        self.assertEqual(P.AUDIO_HEADER_SIZE, 18)
        self.assertEqual(len(P.build_audio(1, 2, 48000, b"\x00" * 960)), 978)

    def test_long_unicode_names_are_cut_cleanly(self):
        name = "تلفن همراه من " * 10
        msg = P.parse(P.build_hello(1, 1, name))
        self.assertLessEqual(len(msg.name.encode("utf-8")), P.MAX_NAME)
        self.assertTrue(name.startswith(msg.name))

    def test_garbage_is_ignored(self):
        for junk in (b"", b"MR", b"XX\x01\x10", b"MR\x02\x10" + bytes(20), b"MR\x01\x04\x00", b"MR\x01\x63abc"):
            self.assertIsNone(P.parse(junk))

    def test_parse_host_and_code(self):
        self.assertEqual(parse_host(" 192.168.1.5 "), ("192.168.1.5", 50505))
        self.assertEqual(parse_host("192.168.1.5:6000"), ("192.168.1.5", 6000))
        for bad in ("", "1.2.3.4:x", "1.2.3.4:70000"):
            with self.assertRaises(ValueError):
                parse_host(bad)
        self.assertEqual(parse_code("123 456"), 123456)
        for bad in ("", "12a456", "1234567"):
            with self.assertRaises(ValueError):
                parse_code(bad)


class SequenceTest(unittest.TestCase):
    """The client turns lost packets into silence and drops late ones."""

    def setUp(self):
        self.jb = JitterBuffer(in_rate=48000)
        self.client = RelayClient(self.jb, "test")

    def feed(self, seq, rate=48000):
        pcm = (np.full(rate // 100, 1000, dtype="<i2")).tobytes()
        self.client._on_audio(P.Audio(1, seq & 0xFFFFFFFF, rate, False, 1, pcm))

    def written(self):
        return self.jb._w

    def test_gap_is_filled_with_silence(self):
        for s in (10, 11, 14):
            self.feed(s)
        self.assertEqual(self.client.lost, 2)
        self.assertEqual(self.written(), 5 * 480)

    def test_late_packet_is_dropped(self):
        for s in (10, 12, 11, 13):
            self.feed(s)
        self.assertEqual(self.client.late, 1)
        self.assertEqual(self.client.lost, 1)
        self.assertEqual(self.written(), 4 * 480)

    def test_sequence_wraps_around(self):
        for s in (0xFFFFFFFE, 0xFFFFFFFF, 0, 1):
            self.feed(s)
        self.assertEqual((self.client.lost, self.client.late), (0, 0))

    def test_phone_restart_resyncs(self):
        for s in (5000, 5001, 3):     # phone app restarted: sequence jumped back
            self.feed(s)
        self.assertEqual((self.client.lost, self.client.late), (0, 0))
        self.assertEqual(self.written(), 3 * 480)

    def test_sample_rate_change_resets_buffer(self):
        self.feed(1)
        self.feed(2, rate=16000)
        self.assertEqual(self.jb.in_rate, 16000)
        self.assertEqual(self.written(), 160)


if __name__ == "__main__":
    unittest.main()
