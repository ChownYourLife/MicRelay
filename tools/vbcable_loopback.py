#!/usr/bin/env python3
"""End-to-end check on a real Windows PC with VB-CABLE installed (used in CI).

A fake phone streams a 440 Hz tone over UDP, the real MicRelay client plays it
into "CABLE Input", and this script records "CABLE Output" - exactly what
Discord or Zoom would hear - and checks that the tone came through cleanly.

    python tools/vbcable_loopback.py
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "windows"))

import numpy as np  # noqa: E402
import sounddevice as sd  # noqa: E402
from fake_phone import FakePhone  # noqa: E402
from micrelay_pc.app import Controller  # noqa: E402
from micrelay_pc.config import DEFAULTS  # noqa: E402

TONE_HZ, CODE = 440.0, 246135


def main() -> int:
    phone = FakePhone(port=0, code=CODE, tone_hz=TONE_HZ, name="CI phone", bind="127.0.0.1").start()
    ctl = Controller(cfg=dict(DEFAULTS, codes={}), save_config=False)
    try:
        ctl.refresh_devices()
        print("output devices:", [d.name for d in ctl.devices])
        cable = ctl.cable_device()
        if cable is None:
            print("FAIL: no CABLE Input device")
            return 1
        ctl.connect(f"127.0.0.1:{phone.port}", str(CODE), cable)
        deadline = time.monotonic() + 10
        while ctl.status().kind != "streaming" and time.monotonic() < deadline:
            time.sleep(0.1)
        st = ctl.status()
        print(f"MicRelay: {st.text} | {st.detail}")
        if st.kind != "streaming":
            print("FAIL: MicRelay is not streaming")
            return 1

        apis = sd.query_hostapis()
        inputs = [(i, d) for i, d in enumerate(sd.query_devices())
                  if d["max_input_channels"] > 0 and d["name"].lower().startswith("cable output")]
        inputs.sort(key=lambda item: 0 if apis[item[1]["hostapi"]]["name"] == "Windows WASAPI" else 1)
        if not inputs:
            print("FAIL: no CABLE Output device to record from")
            return 1
        index, dev = inputs[0]
        rate = int(dev["default_samplerate"])
        print(f"recording [{index}] {dev['name']} via {apis[dev['hostapi']]['name']} at {rate} Hz")
        time.sleep(1.0)
        rec = sd.rec(int(3 * rate), samplerate=rate, channels=1, dtype="float32", device=index)
        sd.wait()
    finally:
        ctl.shutdown()
        phone.stop()

    x = rec[int(0.5 * rate):, 0].astype(np.float64)
    x -= x.mean()
    rms = float(np.sqrt(np.mean(x ** 2)))
    spectrum = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
    freqs = np.fft.rfftfreq(len(x), 1.0 / rate)
    peak_hz = float(freqs[int(np.argmax(spectrum))])
    in_band = float(spectrum[np.abs(freqs - TONE_HZ) < 20].sum() / max(spectrum.sum(), 1e-30))
    print(f"recorded: peak {peak_hz:.1f} Hz, RMS {rms:.3f} (sent 0.212), {100 * in_band:.1f}% of energy at the tone")
    ok = abs(peak_hz - TONE_HZ) < 3 and rms > 0.05 and in_band > 0.9
    print("PASS: the phone's audio arrives on CABLE Output" if ok else "FAIL: tone not received cleanly")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
