"""Command-line interface, handy for testing, scripting or running without a window.

    python -m micrelay_pc --discover
    python -m micrelay_pc --list-devices
    python -m micrelay_pc --connect 192.168.1.23 --code 123456 [--device "CABLE Input"]
"""
from __future__ import annotations

import argparse
import logging
import sys
import time

from . import __version__
from . import config as cfgmod


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="micrelay", description="MicRelay PC client: use an Android phone as a microphone.")
    ap.add_argument("--version", action="version", version=f"MicRelay {__version__}")
    ap.add_argument("--list-devices", action="store_true", help="list audio output devices and exit")
    ap.add_argument("--discover", action="store_true", help="look for phones on the network and exit")
    ap.add_argument("--connect", metavar="HOST", help="phone address, e.g. 192.168.1.23 or 192.168.1.23:50505")
    ap.add_argument("--code", help="pairing code shown on the phone")
    ap.add_argument("--device", help="output device (name or part of it); default: CABLE Input if installed")
    ap.add_argument("--buffer", type=int, help="latency buffer in ms (20-300)")
    ap.add_argument("--gain", type=float, help="gain in dB (-12 to 30)")
    ap.add_argument("--seconds", type=float, default=0.0, help="stop after this many seconds (default: until Ctrl+C)")
    ap.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.discover:
        from .discovery import Discovery
        phones = Discovery().probe(timeout_s=2.0)
        if not phones:
            print("No phones found. Is MicRelay started on the phone, on the same network?")
            return 1
        for p in phones:
            print(f"{p.name:30s} {p.ip}:{p.port}  {p.sample_rate / 1000:g} kHz  id {p.device_id:08x}"
                  + ("  (streaming to a PC)" if p.busy else ""))
        return 0

    from .app import Controller  # needs numpy / sounddevice

    ctl = Controller(cfg=cfgmod.load(), save_config=False)
    try:
        ctl.refresh_devices()
    except Exception as exc:
        print(f"Can't list audio devices: {exc}", file=sys.stderr)
        return 2

    if args.list_devices:
        cable = ctl.cable_device()
        for d in ctl.devices:
            tags = [t for t, on in (("virtual cable", d is cable), ("default", d.is_default)) if on]
            print(f"[{d.index:3d}] {d.name}  ({d.hostapi}, {d.samplerate} Hz)" + (f"  <- {', '.join(tags)}" if tags else ""))
        if cable is None:
            print("\nVB-CABLE not found. Install it from https://vb-audio.com/Cable/ to get a virtual microphone.")
        return 0

    if not args.connect:
        ap.print_help()
        return 1
    if not args.code:
        print("--code is required (the 6-digit code shown on the phone).", file=sys.stderr)
        return 1

    device = None
    if args.device:
        device = ctl.device_by_name(args.device)
        if device is None:
            print(f"No output device matches '{args.device}'. Use --list-devices.", file=sys.stderr)
            return 1
    if args.buffer is not None:
        ctl.set_buffer_ms(args.buffer)
    if args.gain is not None:
        ctl.set_gain_db(args.gain)

    try:
        ctl.connect(args.connect, args.code, device)
    except (ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"Sending phone audio to: {ctl.output.device.name}   (Ctrl+C to stop)")

    deadline = time.monotonic() + args.seconds if args.seconds > 0 else None
    exit_code = 0
    try:
        while deadline is None or time.monotonic() < deadline:
            time.sleep(1.0)
            ctl.tick()
            st = ctl.status()
            level = ctl.level_db()
            bars = int(max(0.0, min(1.0, (level + 60) / 60)) * 20)
            print(f"[{time.strftime('%H:%M:%S')}] {st.text}" + (f" — {st.detail}" if st.detail else "")
                  + f"  |{'#' * bars}{'.' * (20 - bars)}|", flush=True)
            if ctl.client.state in ("rejected", "error"):
                exit_code = 2
                break
    except KeyboardInterrupt:
        pass
    finally:
        ctl.shutdown()
    return exit_code
