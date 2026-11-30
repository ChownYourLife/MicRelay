#!/usr/bin/env python3
"""Pretend to be the MicRelay Android app, to test the PC side without a phone.

Streams a test tone (or a WAV file) to whichever PC connects with the right code:

    python tools/fake_phone.py                      # 440 Hz tone, code 123456
    python tools/fake_phone.py --wav speech.wav     # loop a 16-bit WAV file
    python tools/fake_phone.py --loss 2             # drop 2 % of packets

On the same PC, connect the MicRelay window to 127.0.0.1 with the code shown.
This file implements the protocol independently of the PC code (no imports from
micrelay_pc), so it doubles as a cross-check of the protocol description.
"""
from __future__ import annotations

import argparse
import array
import math
import random
import socket
import struct
import sys
import threading
import time
import wave

PORT = 50505
MAGIC, VERSION = b"MR", 1
DISCOVER, ANNOUNCE, HELLO, WELCOME, REJECT, BYE, AUDIO = 1, 2, 3, 4, 5, 6, 16
CLIENT_TIMEOUT_S = 4.0


def _name(text: str) -> bytes:
    raw = text.encode("utf-8")[:64].decode("utf-8", "ignore").encode("utf-8")
    return bytes([len(raw)]) + raw


def _header(kind: int) -> bytes:
    return MAGIC + bytes([VERSION, kind])


class FakePhone:
    def __init__(self, port: int = PORT, code: int = 123456, name: str = "Fake phone",
                 rate: int = 48000, tone_hz: float = 440.0, wav: str | None = None,
                 loss_pct: float = 0.0, device_id: int | None = None, bind: str = "0.0.0.0",
                 verbose: bool = False):
        self.port, self.code, self.name = port, code, name
        self.rate, self.tone_hz, self.loss = rate, tone_hz, loss_pct / 100.0
        self.device_id = device_id if device_id is not None else random.getrandbits(32)
        self.bind, self.verbose = bind, verbose
        self.muted = False
        self.clients = {}           # PC (ip, port) -> (addr, session, name, last_seen); up to 4 PCs
        self.frames_sent = 0
        self._seq = 0
        self._phase = 0.0
        self._wav = self._load_wav(wav) if wav else None
        self._wav_pos = 0
        self._running = False
        self._last_reject = 0.0
        self._lock = threading.Lock()

    def _load_wav(self, path: str) -> array.array:
        with wave.open(path, "rb") as w:
            if w.getsampwidth() != 2:
                raise SystemExit("only 16-bit WAV files are supported")
            channels, self.rate = w.getnchannels(), w.getframerate()
            data = array.array("h", w.readframes(w.getnframes()))
        if sys.byteorder == "big":
            data.byteswap()
        if channels > 1:
            data = array.array("h", (sum(data[i:i + channels]) // channels
                                     for i in range(0, len(data) - channels + 1, channels)))
        if self.rate > 48000:
            raise SystemExit("WAV sample rate must be 48 kHz or lower")
        return data

    # -- lifecycle ------------------------------------------------------------------

    def start(self) -> "FakePhone":
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        self.sock.bind((self.bind, self.port))
        self.sock.settimeout(0.25)
        self.port = self.sock.getsockname()[1]
        self._running = True
        self._threads = [threading.Thread(target=self._net_loop, daemon=True),
                         threading.Thread(target=self._audio_loop, daemon=True)]
        for t in self._threads:
            t.start()
        return self

    def stop(self) -> None:
        self._running = False
        for t in self._threads:
            t.join(timeout=2)
        for addr, session, _, _ in list(self.clients.values()):
            bye = _header(BYE) + struct.pack("!I", session)
            for _ in range(2):
                self._send(bye, addr)
        self.clients = {}
        self.sock.close()

    def _send(self, data: bytes, addr) -> None:
        try:
            self.sock.sendto(data, addr)
        except OSError:
            pass

    def _log(self, *args) -> None:
        if self.verbose:
            print(time.strftime("%H:%M:%S"), *args, flush=True)

    # -- network ---------------------------------------------------------------------

    def _net_loop(self) -> None:
        while self._running:
            try:
                data, addr = self.sock.recvfrom(2048)
            except socket.timeout:
                data = None
            except OSError:
                if not self._running:
                    break
                continue
            if data and len(data) >= 4 and data[:2] == MAGIC and data[2] == VERSION:
                try:
                    self._handle(data, addr)
                except struct.error:
                    pass
            now = time.monotonic()
            for key, c in list(self.clients.items()):
                if now - c[3] > CLIENT_TIMEOUT_S:
                    self._log("client timed out:", c[2])
                    self.clients = {k: v for k, v in self.clients.items() if k != key}

    def _handle(self, data: bytes, addr) -> None:
        kind = data[3]
        if kind == DISCOVER:
            flags = 1 if self.clients else 0
            self._send(_header(ANNOUNCE) + struct.pack("!IIHB", self.device_id, self.rate, self.port, flags)
                       + _name(self.name), addr)
        elif kind == HELLO:
            session, code = struct.unpack_from("!II", data, 4)
            n = data[12] if len(data) > 12 else 0
            pc_name = data[13:13 + n].decode("utf-8", "replace")
            now = time.monotonic()
            known = self.clients.get(addr)
            same = known is not None and known[1] == session
            if code != self.code:
                if same:   # the code was changed: drop this PC right away
                    self.clients = {k: v for k, v in self.clients.items() if k != addr}
                if now - self._last_reject >= 1.0:
                    self._last_reject = now
                    self._send(_header(REJECT) + struct.pack("!IB", session, 1), addr)
                    self._log("rejected wrong code from", addr[0])
                return
            if not same:
                if addr not in self.clients and len(self.clients) >= 4:
                    self._send(_header(REJECT) + struct.pack("!IB", session, 2), addr)
                    return
                self._log("client connected:", pc_name, addr)
            self.clients = {**self.clients, addr: (addr, session, pc_name, now)}
            flags = 1 if self.muted else 0
            self._send(_header(WELCOME) + struct.pack("!IIIB", session, self.device_id, self.rate, flags)
                       + _name(self.name), addr)
        elif kind == BYE:
            (session,) = struct.unpack_from("!I", data, 4)
            c = self.clients.get(addr)
            if c and c[1] == session:
                self._log("client said bye:", c[2])
                self.clients = {k: v for k, v in self.clients.items() if k != addr}

    # -- audio -----------------------------------------------------------------------------

    def _next_frame(self) -> bytes:
        n = self.rate // 100
        if self._wav is not None:
            out = array.array("h")
            while len(out) < n:
                take = self._wav[self._wav_pos:self._wav_pos + n - len(out)]
                out.extend(take)
                self._wav_pos = (self._wav_pos + len(take)) % len(self._wav)
        else:
            step = 2 * math.pi * self.tone_hz / self.rate
            out = array.array("h", (int(0.3 * 32767 * math.sin(self._phase + i * step)) for i in range(n)))
            self._phase = (self._phase + n * step) % (2 * math.pi)
        if sys.byteorder == "big":
            out.byteswap()
        return out.tobytes()

    def _audio_loop(self) -> None:
        next_t = time.monotonic()
        while self._running:
            pcm = self._next_frame()
            seq, self._seq = self._seq, (self._seq + 1) & 0xFFFFFFFF
            if self.muted:
                pcm = bytes(len(pcm))
            for addr, session, _, _ in list(self.clients.values()):
                if random.random() < self.loss:
                    continue
                packet = MAGIC + struct.pack("!BBIIIBB", VERSION, AUDIO, session, seq, self.rate,
                                             1 if self.muted else 0, 1) + pcm
                self._send(packet, addr)
                self.frames_sent += 1
            next_t += 0.01
            delay = next_t - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            elif delay < -0.5:
                next_t = time.monotonic()  # we fell far behind (e.g. laptop slept): resync


def _local_ips() -> list[str]:
    ips = set()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.254.254.254", 1))
            ips.add(s.getsockname()[0])
    except OSError:
        pass
    return sorted(ips) or ["127.0.0.1"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--code", type=int, default=123456)
    ap.add_argument("--name", default="Fake phone")
    ap.add_argument("--rate", type=int, default=48000, choices=[16000, 22050, 32000, 44100, 48000])
    ap.add_argument("--tone", type=float, default=440.0, help="test tone frequency in Hz")
    ap.add_argument("--wav", help="loop this 16-bit WAV file instead of a tone")
    ap.add_argument("--loss", type=float, default=0.0, help="simulate this percentage of lost packets")
    args = ap.parse_args()
    phone = FakePhone(args.port, args.code, args.name, args.rate, args.tone, args.wav, args.loss, verbose=True).start()
    print(f"Fake phone '{args.name}' on port {phone.port}, pairing code {args.code:06d}")
    print("Connect from the PC app to:", ", ".join(_local_ips()), "(or 127.0.0.1 on this PC). Ctrl+C to stop.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        phone.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
