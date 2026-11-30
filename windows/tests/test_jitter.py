"""Simulated (faster than real time) tests of the jitter buffer: Wi-Fi jitter, clock
drift between phone and PC, sample-rate conversion and network stalls."""
import unittest

import helpers
import numpy as np
from micrelay_pc.jitter import JitterBuffer


def simulate(in_rate=48000, out_rate=44100, drift_ppm=300.0, seconds=60.0, target_ms=60.0,
             jitter_ms=20.0, stall=None, tone_hz=1000.0, seed=1):
    """Phone sends 10 ms packets on its own clock with random network delay; the PC
    pulls 10 ms blocks on its clock. Returns the buffer, the output and traces."""
    rng = np.random.default_rng(seed)
    jb = JitterBuffer(target_ms=target_ms, in_rate=in_rate)
    frame = in_rate // 100
    speed = 1.0 + drift_ppm * 1e-6            # phone clock relative to the PC clock
    n_packets = int(seconds * 100 * speed) + 10
    made = np.arange(n_packets) * 0.01 / speed + 0.01          # packet complete
    delay = 0.002 + np.minimum(rng.exponential(jitter_ms / 4000.0, n_packets), jitter_ms / 1000.0)
    arrive = made + delay
    if stall:
        start, length = stall
        arrive = np.where((arrive > start) & (arrive < start + length), start + length, arrive)
    arrive = np.maximum.accumulate(arrive)    # Wi-Fi delivers packets in order
    block = int(round(out_rate / 100))
    out, levels, drift, k = [], [], [], 0
    for j in range(int(seconds * out_rate / block)):
        now = j * block / out_rate
        while k < n_packets and arrive[k] <= now:
            idx = np.arange(k * frame, (k + 1) * frame)
            jb.push((0.5 * np.sin(2 * np.pi * tone_hz * idx / in_rate)).astype(np.float32))
            k += 1
        out.append(jb.pull(block, out_rate))
        st = jb.stats()
        levels.append(st["level_ms"])
        drift.append(st["drift_ppm"])
    return jb, np.concatenate(out), np.array(levels), np.array(drift), speed


def worst_short_window_snr(audio, rate, tone_hz, windows=8, length_s=0.2):
    """Distortion check that ignores slow, inaudible pitch drift: fit short windows."""
    n = int(rate * length_s)
    return min(helpers.tone_fit(audio[-(i + 1) * n: len(audio) - i * n], rate, tone_hz)[2]
               for i in range(windows))


class JitterBufferTest(unittest.TestCase):
    def test_drift_jitter_and_resampling(self):
        jb, out, levels, drift, speed = simulate(in_rate=48000, out_rate=44100, drift_ppm=300)
        st = jb.stats()
        self.assertEqual((st["underruns"], st["skips"]), (0, 0))
        tail = slice(len(levels) // 2, None)
        self.assertTrue(np.all(np.abs(levels[tail] - 60) < 6), "fill level did not stay on target")
        self.assertAlmostEqual(drift[tail].mean(), 300, delta=60)      # follows the clock difference
        self.assertLess(drift[tail].std(), 120, "playback speed wobbles too much")
        f, amp, _ = helpers.tone_fit(out[-2 * 44100:], 44100, 1000.0 * speed)
        self.assertAlmostEqual(f, 1000.0 * speed, delta=0.2)
        self.assertAlmostEqual(amp, 0.5, delta=0.02)
        self.assertGreater(worst_short_window_snr(out, 44100, 1000.0 * speed), 45)

    def test_slow_phone_clock_and_upsampling(self):
        jb, out, levels, drift, speed = simulate(in_rate=16000, out_rate=48000, drift_ppm=-500, tone_hz=440.0)
        st = jb.stats()
        self.assertEqual((st["underruns"], st["skips"]), (0, 0))
        self.assertAlmostEqual(drift[len(drift) // 2:].mean(), -500, delta=80)
        self.assertGreater(worst_short_window_snr(out, 48000, 440.0 * speed), 45)

    def test_clean_conversion_without_jitter(self):
        jb, out, *_ = simulate(in_rate=48000, out_rate=44100, drift_ppm=0, jitter_ms=0.1, seconds=10)
        _, amp, snr = helpers.tone_fit(out[-44100:], 44100, 1000.0)
        self.assertAlmostEqual(amp, 0.5, delta=0.005)
        self.assertGreater(snr, 70)

    def test_recovers_from_wifi_stall(self):
        jb, out, levels, _, _ = simulate(stall=(20.0, 0.35), seconds=40)
        st = jb.stats()
        self.assertGreaterEqual(st["underruns"], 1)            # the stall is a short gap...
        self.assertTrue(st["playing"])
        # ...after which latency goes straight back to the target instead of
        # keeping the 350 ms backlog
        after = levels[int(21.0 * 100):int(22.0 * 100)]
        self.assertTrue(np.all(np.abs(after - 60) < 15), after)
        self.assertTrue(np.all(np.abs(levels[-1000:] - 60) < 8))

    def test_small_target_never_below_one_block(self):
        jb, *_ = simulate(target_ms=5, jitter_ms=2, seconds=10, drift_ppm=0)
        self.assertEqual(jb.stats()["underruns"], 0)

    def test_target_change(self):
        jb = JitterBuffer(target_ms=60, in_rate=48000)
        jb.push(np.zeros(48000, np.float32))
        jb.pull(480, 48000)
        jb.set_target_ms(200)                      # bigger: re-buffer to the new target
        self.assertFalse(jb.stats()["playing"])
        jb.push(np.zeros(48000, np.float32))
        jb.pull(480, 48000)
        jb.set_target_ms(40)                       # smaller: jump straight to it
        self.assertLess(jb.stats()["level_ms"], 45)


if __name__ == "__main__":
    unittest.main()
