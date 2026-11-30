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
    ap.add_argument("--install-vbcable", action="store_true",
                    help="download VB-CABLE from vb-audio.com and install it (Windows asks for permission)")
    ap.add_argument("--zip", help="with --install-vbcable: install from this VBCABLE_Driver_Pack zip instead")
    ap.add_argument("--yes", action="store_true", help="with --install-vbcable: don't ask for confirmation")
    ap.add_argument("--vbcable-check", action="store_true",
                    help="download and verify the VB-CABLE package without installing it")
    ap.add_argument("--keep", metavar="DIR", help="with --vbcable-check: keep the downloaded files in DIR")
    ap.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.vbcable_check:
        return _vbcable_check(args.keep)
    if args.install_vbcable:
        return _install_vbcable(args.zip, args.yes)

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


def _printer():
    """Progress callback that doesn't print every percent of a download."""
    last = {"text": None, "bucket": -1}

    def progress(message: str, fraction) -> None:
        stem = message.split("…")[0]
        bucket = int(fraction * 4) if fraction is not None else -1
        if stem != last["text"] or bucket > last["bucket"]:
            print(message, flush=True)
            last["text"], last["bucket"] = stem, bucket
    return progress


def _vbcable_check(keep: str | None) -> int:
    import json
    from . import vbcable
    try:
        info = vbcable.check_download(_printer(), keep_dir=keep)
    except vbcable.InstallError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(info, indent=2))
    if not vbcable.supported():
        return 0
    return 0 if info["signature"] == "Valid" and info["trusted"] else 2


def _install_vbcable(zip_path: str | None, assume_yes: bool) -> int:
    from . import vbcable
    if not vbcable.supported():
        print("Automatic installation only works on Windows. Get VB-CABLE from https://vb-audio.com/Cable/",
              file=sys.stderr)
        return 2
    if not assume_yes:
        answer = input("Download VB-CABLE (free, by VB-Audio Software) from vb-audio.com and install it? [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            return 1
    try:
        code = vbcable.install(_printer(), zip_path=zip_path)
    except vbcable.InstallError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"Installer exit code: {code}")
    from .audio_out import find_virtual_cable, list_output_devices
    cable = find_virtual_cable(list_output_devices())
    if cable is None:
        print("VB-CABLE was installed, but Windows doesn't show its devices yet. Restart the PC.")
        return 3
    print(f"VB-CABLE is ready: {cable.name}")
    return 0
