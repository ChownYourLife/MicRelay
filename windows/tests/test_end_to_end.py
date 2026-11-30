"""Real network round trips: a phone on localhost streams to the full PC stack
(discovery -> client -> jitter buffer -> audio output). Audio output goes to the
fake sounddevice, which records what the PC "played" into CABLE Input."""
import time
import unittest

import helpers
import numpy as np
import sounddevice as fake_sd
from micrelay_pc.app import Controller
from micrelay_pc.audio_out import AudioOutput, list_output_devices
from micrelay_pc.config import DEFAULTS
from micrelay_pc.discovery import Discovery
from micrelay_pc.jitter import JitterBuffer

CODE = 482913


def make_controller():
    cfg = dict(DEFAULTS, codes={})
    ctl = Controller(cfg=cfg, pc_name="Test PC", save_config=False)
    ctl.refresh_devices()
    return ctl


class EndToEndTest(unittest.TestCase):
    def setUp(self):
        fake_sd.fail_hostapis.clear()
        self.port = helpers.free_udp_port()
        self.ctl = None
        self.phone = None

    def tearDown(self):
        if self.ctl:
            self.ctl.shutdown()
        if self.phone:
            self.phone.stop()

    def connect(self, code=CODE):
        self.ctl = make_controller()
        self.ctl.connect(f"127.0.0.1:{self.port}", f"{code:06d}")
        return self.ctl

    def test_streams_tone_into_virtual_cable(self):
        self.phone = helpers.Phone(self.port, CODE, seconds=20)
        ctl = self.connect()
        self.assertTrue(ctl.output.device.is_virtual_cable)
        self.assertTrue(helpers.wait_for(lambda: ctl.status().kind == "streaming", 5), ctl.status())
        time.sleep(2.5)
        st, snap = ctl.status(), ctl.client.snapshot()
        self.assertIn("Streaming from", st.text)
        self.assertTrue(snap["phone_name"])
        self.assertEqual(snap["sample_rate"], 48000)
        self.assertLess(snap["loss_pct"], 1.0)
        stream = ctl.output._stream
        self.assertEqual(stream.samplerate, 44100)            # CABLE Input runs at 44.1 kHz: resampled
        audio = stream.audio()           # one snapshot: playback keeps running meanwhile
        f, amp, snr = helpers.tone_fit(audio[-44100:, 0], 44100, 440.0)
        self.assertAlmostEqual(f, 440.0, delta=1.0)
        self.assertAlmostEqual(amp, 0.3, delta=0.02)
        self.assertGreater(snr, 30, f"audio is distorted or has gaps (SNR {snr:.1f} dB)")
        self.assertTrue(np.array_equal(audio[-4410:, 0], audio[-4410:, 1]))  # same on both channels
        # Disconnecting tells the phone right away (BYE), so it stops streaming
        ctl.disconnect()
        if not self.phone.external:
            self.assertTrue(helpers.wait_for(lambda: not self.phone.fake.clients, 2))

    def test_two_pcs_at_once(self):
        self.phone = helpers.Phone(self.port, CODE, seconds=20)
        first = self.connect()
        second = make_controller()
        try:
            second.connect(f"127.0.0.1:{self.port}", f"{CODE:06d}")
            both = lambda: first.status().kind == "streaming" and second.status().kind == "streaming"
            self.assertTrue(helpers.wait_for(both, 5), (first.status(), second.status()))
            time.sleep(2.5)                     # neither one steals the stream from the other
            for ctl in (first, second):
                self.assertEqual(ctl.status().kind, "streaming")
                self.assertLess(ctl.client.snapshot()["loss_pct"], 1.0)
                _, amp, snr = helpers.tone_fit(ctl.output._stream.audio()[-44100:, 0], 44100, 440.0)
                self.assertGreater(snr, 30)
        finally:
            second.shutdown()

    def test_gain_and_mute_on_pc(self):
        self.phone = helpers.Phone(self.port, CODE, seconds=20)
        ctl = self.connect()
        self.assertTrue(helpers.wait_for(lambda: ctl.status().kind == "streaming", 5))
        ctl.set_gain_db(6)
        time.sleep(1.2)
        _, amp, _ = helpers.tone_fit(ctl.output._stream.audio()[-22050:, 0], 44100, 440.0)
        self.assertAlmostEqual(amp, 0.3 * 10 ** (6 / 20), delta=0.03)
        ctl.set_muted(True)
        time.sleep(0.5)
        self.assertEqual(float(np.max(np.abs(ctl.output._stream.audio()[-4410:]))), 0.0)

    def test_wrong_code_is_rejected(self):
        self.phone = helpers.Phone(self.port, CODE, seconds=20)
        ctl = self.connect(code=111111)
        self.assertTrue(helpers.wait_for(lambda: ctl.client.state == "rejected", 3), ctl.client.state)
        self.assertEqual(ctl.status().text, "Wrong pairing code")
        self.assertFalse(ctl.client.active)

    def test_phone_stopping_then_coming_back(self):
        self.phone = helpers.Phone(self.port, CODE, seconds=2.0)
        ctl = self.connect()
        self.assertTrue(helpers.wait_for(lambda: ctl.client.state == "connected", 3))
        self.phone.wait_finished(10)
        self.assertTrue(helpers.wait_for(lambda: ctl.client.state == "lost", 3), ctl.client.state)
        self.assertIn("stopped on the phone", ctl.client.detail)          # BYE arrived
        self.assertTrue(ctl.client.active)                                # still retrying
        self.phone = helpers.Phone(self.port, CODE, seconds=20)           # user taps Start again
        self.assertTrue(helpers.wait_for(lambda: ctl.status().kind == "streaming", 5), ctl.status())

    def test_muted_phone_is_reported(self):
        self.phone = helpers.Phone(self.port, CODE, seconds=20, mute_after=0.5)
        ctl = self.connect()
        self.assertTrue(helpers.wait_for(lambda: "muted on the phone" in ctl.status().text, 5), ctl.status())

    def test_nothing_listening(self):
        ctl = self.connect()
        time.sleep(1.2)
        self.assertEqual(ctl.client.state, "connecting")
        # Windows reports "port unreachable", so there the status says MicRelay isn't running
        self.assertIn(ctl.status().kind, ("connecting", "warning"))
        self.assertTrue(ctl.client.active)            # keeps trying until the user gives up

    def test_discovery_finds_phone(self):
        self.phone = helpers.Phone(self.port, CODE, seconds=20)
        found = Discovery(port=self.port, extra_hosts=lambda: ["127.0.0.1"]).probe(timeout_s=1.0)
        self.assertTrue(found, "phone did not answer DISCOVER")
        p = found[0]
        self.assertEqual((p.port, p.sample_rate, p.busy), (self.port, 48000, False))
        self.assertTrue(p.name)
        if self.phone.external:
            self.assertEqual(p.name, "JVM Phone ✓ Ünïcödé")
            self.assertEqual(p.device_id, 0x1234ABCD)

    @unittest.skipIf(helpers.SERVER_CMD, "loss simulation needs the Python fake phone")
    def test_packet_loss_is_concealed(self):
        self.phone = helpers.Phone(self.port, CODE, seconds=20, loss_pct=5)
        ctl = self.connect()
        self.assertTrue(helpers.wait_for(lambda: ctl.status().kind == "streaming", 5))
        time.sleep(3)
        snap = ctl.client.snapshot()
        self.assertGreater(snap["loss_pct"], 1.0)
        self.assertLess(snap["loss_pct"], 12.0)
        self.assertEqual(ctl.status().kind, "streaming")


class OutputDeviceTest(unittest.TestCase):
    def tearDown(self):
        fake_sd.fail_hostapis.clear()

    def test_one_entry_per_device_and_cable_found(self):
        names = [d.name for d in list_output_devices()]
        self.assertEqual(names, ["Speakers (Realtek(R) Audio)", "CABLE Input (VB-Audio Virtual Cable)"])
        ctl = make_controller()
        self.assertEqual(ctl.preferred_device().name, "CABLE Input (VB-Audio Virtual Cable)")

    def test_falls_back_to_mme_when_wasapi_refuses(self):
        fake_sd.fail_hostapis.add("Windows WASAPI")
        cable = [d for d in list_output_devices() if d.is_virtual_cable][0]
        out = AudioOutput(JitterBuffer())
        out.start(cable)
        try:
            self.assertEqual(out._stream.device, 4)                 # the MME "CABLE Input (VB-Audio Virtual C"
        finally:
            out.stop()


if __name__ == "__main__":
    unittest.main()
