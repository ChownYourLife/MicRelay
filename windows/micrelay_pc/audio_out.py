"""Plays the received audio into an output device, normally VB-CABLE's "CABLE Input".

Whatever is played into "CABLE Input" comes out of "CABLE Output", which every
Windows app sees as a microphone.
"""
from __future__ import annotations

import logging
import sys
from dataclasses import dataclass

import numpy as np

from .jitter import JitterBuffer

log = logging.getLogger(__name__)

# Preferred host APIs, best first. WASAPI (shared mode) has the lowest latency;
# MME is the most forgiving fallback because Windows converts formats for it.
HOSTAPI_PREFERENCE = ["Windows WASAPI", "Windows DirectSound", "MME"]


def _sd():
    import sounddevice  # imported lazily so the rest of the app works without PortAudio
    return sounddevice


@dataclass
class OutputDevice:
    index: int
    name: str
    hostapi: str
    samplerate: int
    channels: int
    is_default: bool = False

    @property
    def label(self) -> str:
        return self.name + ("  (default)" if self.is_default else "")

    @property
    def is_virtual_cable(self) -> bool:
        return is_cable_name(self.name)


def is_cable_name(name: str) -> bool:
    n = name.lower()
    return n.startswith("cable input") or n.startswith("cable in ") or "vb-audio virtual cable" in n


def list_output_devices() -> list[OutputDevice]:
    """Output devices of the best available host API (each device listed once)."""
    sd = _sd()
    apis = sd.query_hostapis()
    devices = sd.query_devices()

    def has_outputs(api) -> bool:
        return any(devices[i]["max_output_channels"] > 0 for i in api["devices"])

    chosen = None
    if sys.platform == "win32":
        for wanted in HOSTAPI_PREFERENCE:
            for idx, api in enumerate(apis):
                if api["name"] == wanted and has_outputs(api):
                    chosen = idx
                    break
            if chosen is not None:
                break
    if chosen is None:
        default_api = sd.default.hostapi
        chosen = default_api if isinstance(default_api, int) and default_api >= 0 else 0

    api = apis[chosen]
    result = []
    for i in api["devices"]:
        info = devices[i]
        if info["max_output_channels"] > 0:
            result.append(OutputDevice(
                index=i, name=info["name"], hostapi=api["name"],
                samplerate=int(info["default_samplerate"]),
                channels=int(info["max_output_channels"]),
                is_default=(i == api["default_output_device"])))
    return result


def reinit_portaudio() -> bool:
    """Make PortAudio list devices again (it reads them once, at start-up).
    Every stream must be closed first. Returns False if this sounddevice can't."""
    sd = _sd()
    terminate, initialize = getattr(sd, "_terminate", None), getattr(sd, "_initialize", None)
    if not (callable(terminate) and callable(initialize)):
        return False
    terminate()
    initialize()
    return True


def find_virtual_cable(devices: list[OutputDevice]) -> OutputDevice | None:
    for check in (lambda n: n.startswith("cable input"),
                  lambda n: n.startswith("cable in "),
                  lambda n: "vb-audio virtual cable" in n):
        for d in devices:
            if check(d.name.lower()):
                return d
    return None


def _fallback_devices(device: OutputDevice) -> list[OutputDevice]:
    """The same physical device under other host APIs (MME truncates names to 31 chars)."""
    sd = _sd()
    apis = sd.query_hostapis()
    prefix = device.name[:28].lower()
    out = []
    for i, info in enumerate(sd.query_devices()):
        api_name = apis[info["hostapi"]]["name"]
        if (i != device.index and info["max_output_channels"] > 0
                and api_name in ("MME", "Windows DirectSound")
                and info["name"].lower().startswith(prefix)):
            out.append(OutputDevice(i, info["name"], api_name, int(info["default_samplerate"]),
                                    int(info["max_output_channels"])))
    out.sort(key=lambda d: 0 if d.hostapi == "MME" else 1)
    return out


class AudioOutput:
    def __init__(self, jitter: JitterBuffer):
        self.jitter = jitter
        self.gain = 1.0
        self.muted = False
        self.peak = 0.0
        self.xruns = 0
        self.device: OutputDevice | None = None
        self.samplerate = 0.0
        self._stream = None

    @property
    def running(self) -> bool:
        return self._stream is not None and self._stream.active

    @property
    def latency_ms(self) -> float:
        try:
            return float(self._stream.latency) * 1000.0 if self._stream is not None else 0.0
        except Exception:
            return 0.0

    def start(self, device: OutputDevice) -> None:
        self.stop()
        sd = _sd()
        errors = []
        for candidate in [device] + _fallback_devices(device):
            try:
                stream = sd.OutputStream(
                    device=candidate.index,
                    samplerate=candidate.samplerate,
                    channels=min(2, max(1, candidate.channels)),
                    dtype="float32",
                    latency="low",
                    callback=self._callback,
                )
                stream.start()
            except Exception as exc:
                errors.append(f"{candidate.hostapi}: {exc}")
                log.warning("could not open %s via %s: %s", candidate.name, candidate.hostapi, exc)
                continue
            self._stream = stream
            self.device = device
            self.samplerate = float(stream.samplerate)
            log.info("output: %s via %s at %d Hz", candidate.name, candidate.hostapi, stream.samplerate)
            return
        raise RuntimeError(f"Couldn't open '{device.name}'.\n\n" + "\n".join(errors))

    def stop(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()

    def take_peak(self) -> float:
        peak, self.peak = self.peak, 0.0
        return peak

    def _callback(self, outdata, frames, time_info, status) -> None:
        try:
            if status.output_underflow:
                self.xruns += 1
            mono = self.jitter.pull(frames, self.samplerate)
            gain = 0.0 if self.muted else self.gain
            if gain != 1.0:
                mono *= gain
            np.clip(mono, -1.0, 1.0, out=mono)
            outdata[:] = mono[:, None]
            if frames:
                peak = float(np.max(np.abs(mono)))
                if peak > self.peak:
                    self.peak = peak
        except Exception:
            outdata.fill(0)
