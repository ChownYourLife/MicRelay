"""Tiny stand-in for the `sounddevice` package so the tests run without audio hardware.

It pretends to be a Windows PC with speakers and VB-CABLE, and its OutputStream
calls the callback in real time from a thread, recording everything "played"."""
import threading
import time

import numpy as np


class _Default:
    hostapi = 0


default = _Default()

_HOSTAPIS = (
    {"name": "Windows WASAPI", "devices": [0, 1, 2], "default_input_device": 2, "default_output_device": 0},
    {"name": "MME", "devices": [3, 4], "default_input_device": -1, "default_output_device": 3},
)

_DEVICES = [
    {"name": "Speakers (Realtek(R) Audio)", "hostapi": 0, "max_input_channels": 0,
     "max_output_channels": 2, "default_samplerate": 48000.0},
    {"name": "CABLE Input (VB-Audio Virtual Cable)", "hostapi": 0, "max_input_channels": 0,
     "max_output_channels": 8, "default_samplerate": 44100.0},
    {"name": "CABLE Output (VB-Audio Virtual Cable)", "hostapi": 0, "max_input_channels": 2,
     "max_output_channels": 0, "default_samplerate": 44100.0},
    {"name": "Speakers (Realtek(R) Audio)", "hostapi": 1, "max_input_channels": 0,
     "max_output_channels": 2, "default_samplerate": 44100.0},
    {"name": "CABLE Input (VB-Audio Virtual C", "hostapi": 1, "max_input_channels": 0,
     "max_output_channels": 2, "default_samplerate": 44100.0},
]
for _i, _d in enumerate(_DEVICES):
    _d["index"] = _i

fail_hostapis: set = set()      # tests can make a host API refuse to open
streams: list = []              # every OutputStream created
cable_installed = True          # tests can "uninstall" VB-CABLE...
_cable_visible = True           # ...which, like real PortAudio, shows only after re-initializing
reinit_count = 0


def _initialize():
    global _cable_visible, reinit_count
    _cable_visible = cable_installed
    reinit_count += 1


def _terminate():
    pass


def _device(i):
    d = dict(_DEVICES[i])
    if not _cable_visible and d["name"].startswith("CABLE"):
        d["max_input_channels"] = d["max_output_channels"] = 0
    return d


def query_hostapis(index=None):
    return _HOSTAPIS if index is None else _HOSTAPIS[index]


def query_devices(device=None, kind=None):
    return [_device(i) for i in range(len(_DEVICES))] if device is None else _device(device)


class CallbackFlags:
    output_underflow = False


class OutputStream:
    def __init__(self, samplerate=None, blocksize=None, device=None, channels=None, dtype=None,
                 latency=None, callback=None, **_kw):
        if _HOSTAPIS[_DEVICES[device]["hostapi"]]["name"] in fail_hostapis:
            raise RuntimeError("Invalid sample rate [PaErrorCode -9997]")
        self.samplerate = float(samplerate)
        self.channels = channels
        self.device = device
        self.blocksize = blocksize or int(round(self.samplerate / 100))
        self.latency = 0.012
        self.callback = callback
        self.active = False
        self.captured = []
        streams.append(self)

    def start(self):
        self.active = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        period = self.blocksize / self.samplerate
        next_t = time.monotonic()
        while self.active:
            out = np.zeros((self.blocksize, self.channels), dtype=np.float32)
            self.callback(out, self.blocksize, None, CallbackFlags())
            self.captured.append(out.copy())
            next_t += period
            delay = next_t - time.monotonic()
            if delay > 0:
                time.sleep(delay)

    def stop(self):
        self.active = False
        self._thread.join(timeout=1)

    def close(self):
        pass

    def audio(self):
        return np.concatenate(self.captured) if self.captured else np.zeros((0, self.channels), np.float32)
