"""Shared test setup: use the fake sounddevice, import the app and the fake phone."""
import os
import shlex
import socket
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(HERE, "fake_sd"))       # shadows the real sounddevice
sys.path.insert(0, os.path.dirname(HERE))               # windows/ (micrelay_pc package)
sys.path.insert(0, os.path.join(ROOT, "tools"))         # fake_phone.py

import numpy as np  # noqa: E402

# Set MICRELAY_SERVER_CMD to run the end-to-end tests against another phone
# implementation, e.g. a JVM build of the Android app's RelayServer. The command
# gets: <port> <code> <seconds> <rate> <tone_hz> <mute_after_s>
SERVER_CMD = os.environ.get("MICRELAY_SERVER_CMD")


def free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("", 0))
        return s.getsockname()[1]


class Phone:
    """A phone to test against: the Python fake phone, or SERVER_CMD if set."""

    def __init__(self, port, code, seconds=30.0, rate=48000, tone=440.0, mute_after=-1.0, loss_pct=0.0):
        self.port, self.proc, self.fake = port, None, None
        self.output = []
        if SERVER_CMD:
            args = shlex.split(SERVER_CMD) + [str(port), str(code), str(seconds), str(rate), str(tone), str(mute_after)]
            self.proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            ready = threading.Event()

            def pump():
                for line in self.proc.stdout:
                    self.output.append(line.rstrip())
                    if line.startswith("listening"):
                        ready.set()
            self._pump = threading.Thread(target=pump, daemon=True)
            self._pump.start()
            if not ready.wait(30):
                raise RuntimeError("phone server did not start: " + "\n".join(self.output))
        else:
            from fake_phone import FakePhone
            self.fake = FakePhone(port=port, code=code, rate=rate, tone_hz=tone, loss_pct=loss_pct,
                                  name="Fake phone").start()
            if mute_after >= 0:
                threading.Timer(mute_after, lambda: setattr(self.fake, "muted", True)).start()
            self._timer = threading.Timer(seconds, self.stop)
            self._timer.daemon = True
            self._timer.start()

    @property
    def external(self) -> bool:
        return self.proc is not None

    def stop(self):
        if self.fake is not None:
            fake, self.fake = self.fake, None
            fake.stop()
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.terminate()
                self.proc.wait(10)
            self._pump.join(5)          # reads to EOF once the process has exited
            if self.proc.stdout:
                self.proc.stdout.close()

    def wait_finished(self, timeout):
        if self.proc is not None:
            self.proc.wait(timeout)
        else:
            deadline = time.monotonic() + timeout
            while self.fake is not None and time.monotonic() < deadline:
                time.sleep(0.05)


def wait_for(predicate, timeout=5.0, interval=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def tone_fit(signal: np.ndarray, rate: float, near_hz: float):
    """Find the tone near ``near_hz`` and return (frequency, amplitude, SNR in dB)."""
    x = signal.astype(np.float64)
    x = x - x.mean()
    t = np.arange(len(x)) / rate
    best = None
    for f in np.arange(near_hz - 2.0, near_hz + 2.0, 0.02):
        basis = np.column_stack([np.sin(2 * np.pi * f * t), np.cos(2 * np.pi * f * t)])
        coef, *_ = np.linalg.lstsq(basis, x, rcond=None)
        fit = basis @ coef
        power = float(np.sum(fit ** 2))
        if best is None or power > best[0]:
            best = (power, f, fit)
    power, f, fit = best
    noise = float(np.sum((x - fit) ** 2)) or 1e-30
    amplitude = float(np.sqrt(2 * power / len(x)))
    return f, amplitude, 10 * np.log10(power / noise)
