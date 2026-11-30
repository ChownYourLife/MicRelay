"""Jitter buffer with built-in resampling and clock-drift correction.

Audio arrives from the network in 10 ms packets at the phone's sample rate,
with irregular timing (Wi-Fi jitter). The sound card pulls audio at its own
rate, on its own clock. This buffer sits between the two:

* it holds a target amount of audio (the latency buffer) to ride out jitter;
* it reads with a fractional position, so any input rate can feed any output
  rate (cubic Catmull-Rom interpolation);
* it nudges the read speed by at most +/-1 % to keep the fill level at the
  target, which absorbs the tiny clock difference between phone and PC
  without ever dropping or repeating whole chunks in normal operation.
"""
from __future__ import annotations

import threading

import numpy as np


class JitterBuffer:
    # Drift control. Clock drift is tiny (typically under 0.02 %) and slow, so a calm
    # loop is best: it follows the drift without making the pitch wobble with Wi-Fi
    # jitter. Big disturbances (stalls, setting changes) are handled by re-buffering
    # or jumping instead. Tuned in tests/test_jitter.py.
    MAX_ADJUST = 0.01   # at most 1 % faster/slower playback
    GAIN = 0.1          # speed correction per second of fill-level error
    SMOOTHING_S = 4.0   # time constant of the fill-level estimate

    def __init__(self, target_ms: float = 60.0, in_rate: int = 48000, capacity_s: float = 4.0):
        self._lock = threading.Lock()
        self._capacity_s = capacity_s
        self._target_ms = float(target_ms)
        self.underruns = 0
        self.skips = 0
        self._reset_locked(in_rate)

    # -- configuration ---------------------------------------------------------

    def _reset_locked(self, in_rate: int) -> None:
        self.in_rate = int(in_rate)
        cap = 1
        while cap < int(self.in_rate * self._capacity_s):
            cap <<= 1
        self._cap = cap
        self._mask = cap - 1
        self._buf = np.zeros(cap, dtype=np.float32)
        self._w = 0        # samples written so far (monotonic)
        self._r = 0.0      # fractional read position (monotonic)
        self._playing = False
        self._avg = 0.0
        self._adjust = 0.0

    def reset(self, in_rate: int | None = None) -> None:
        """Drop everything buffered (e.g. new stream or new sample rate)."""
        with self._lock:
            self._reset_locked(in_rate or self.in_rate)

    def set_target_ms(self, ms: float) -> None:
        """Change the latency buffer. Large changes take effect immediately."""
        with self._lock:
            old = self._target_ms
            self._target_ms = float(ms)
            if not self._playing or abs(ms - old) < 20:
                return
            if ms > old:
                self._playing = False           # re-buffer up to the new target
            else:
                self._r = max(self._r, self._w - self._target_samples())
                self._avg = self._w - self._r

    @property
    def target_ms(self) -> float:
        return self._target_ms

    def _target_samples(self) -> float:
        return self.in_rate * self._target_ms / 1000.0

    # -- writer side (network thread) -----------------------------------------

    def push(self, samples: np.ndarray) -> None:
        """Append mono float32 samples in [-1, 1] at ``in_rate``."""
        n = len(samples)
        if n == 0:
            return
        with self._lock:
            if n > self._cap // 2:
                samples = samples[-(self._cap // 2):]
                n = len(samples)
            i = self._w & self._mask
            first = min(n, self._cap - i)
            self._buf[i:i + first] = samples[:first]
            if first < n:
                self._buf[:n - first] = samples[first:]
            self._w += n
            # Never let the writer lap the reader (output stalled for seconds).
            if self._w - self._r > self._cap - 16:
                self._r = self._w - self._target_samples()
                if self._playing:
                    self.skips += 1

    def push_silence(self, n: int) -> None:
        if n > 0:
            self.push(np.zeros(n, dtype=np.float32))

    # -- reader side (audio callback) -----------------------------------------

    def pull(self, n: int, out_rate: float) -> np.ndarray:
        """Return ``n`` mono float32 samples at ``out_rate`` (silence if not enough audio)."""
        out = np.zeros(n, dtype=np.float32)
        if n <= 0:
            return out
        with self._lock:
            ratio = self.in_rate / float(out_rate)
            # Never aim below ~1.25 output blocks, or every callback would underrun.
            target = max(self._target_samples(), n * ratio * 1.25 + 8)
            avail = self._w - self._r

            if not self._playing:
                if avail < target:
                    return out                   # still (re)buffering
                self._r = self._w - target
                self._avg = target
                self._adjust = 0.0
                self._playing = True
                avail = target

            # Way too much audio queued (e.g. the PC stalled): jump back to the target.
            if avail - target > max(target, 0.1 * self.in_rate):
                self._r = self._w - target
                self._avg = avail = target
                self.skips += 1

            alpha = min(1.0, (n / float(out_rate)) / self.SMOOTHING_S)
            self._avg += alpha * (avail - self._avg)
            error_s = (self._avg - target) / self.in_rate
            self._adjust = max(-self.MAX_ADJUST, min(self.MAX_ADJUST, self.GAIN * error_s))
            step = ratio * (1.0 + self._adjust)

            last = self._r + step * (n - 1)
            if int(last) + 2 >= self._w:
                self._playing = False            # ran dry: go back to buffering
                self.underruns += 1
                return out

            pos = self._r + step * np.arange(n, dtype=np.float64)
            i1 = np.floor(pos).astype(np.int64)
            t = (pos - i1).astype(np.float32)
            b, m = self._buf, self._mask
            p0 = b[(i1 - 1) & m]
            p1 = b[i1 & m]
            p2 = b[(i1 + 1) & m]
            p3 = b[(i1 + 2) & m]
            out[:] = p1 + 0.5 * t * (p2 - p0 + t * (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3
                                                    + t * (3.0 * (p1 - p2) + p3 - p0)))
            self._r += step * n
        return out

    # -- monitoring ------------------------------------------------------------

    def stats(self) -> dict:
        with self._lock:
            level = self._avg if self._playing else (self._w - self._r)
            return {
                "playing": self._playing,
                "level_ms": max(0.0, level) * 1000.0 / self.in_rate,
                "target_ms": self._target_ms,
                "drift_ppm": self._adjust * 1e6,
                "underruns": self.underruns,
                "skips": self.skips,
            }
