"""Network client: keeps a session with one phone and feeds its audio into a JitterBuffer."""
from __future__ import annotations

import logging
import random
import socket
import threading
import time

import numpy as np

from . import protocol as P
from .jitter import JitterBuffer

log = logging.getLogger(__name__)

HELLO_INTERVAL_S = 1.0       # keepalive while connected
HELLO_RETRY_S = 0.5          # faster retries while connecting
LINK_TIMEOUT_S = 2.5         # nothing from the phone for this long = connection lost
MAX_GAP_PACKETS = 50         # fill up to 0.5 s of lost packets with silence


def parse_host(text: str, default_port: int = P.DEFAULT_PORT) -> tuple[str, int]:
    """Accept '192.168.1.5', '192.168.1.5:50505' or a host name."""
    text = text.strip()
    if not text:
        raise ValueError("Enter the phone's address (shown in the MicRelay app on the phone).")
    host, port = text, default_port
    if text.count(":") == 1:
        host, _, port_text = text.partition(":")
        try:
            port = int(port_text)
        except ValueError:
            raise ValueError(f"'{port_text}' is not a valid port number.") from None
        if not 0 < port < 65536:
            raise ValueError(f"Port {port} is out of range.")
    return host.strip(), port


def parse_code(text: str) -> int:
    digits = "".join(ch for ch in str(text) if not ch.isspace())
    if not digits.isdigit() or not 1 <= len(digits) <= 6:
        raise ValueError("Enter the 6-digit pairing code shown in the MicRelay app on the phone.")
    return int(digits)


class RelayClient:
    """One connection to one phone. All network work happens on a background thread."""

    def __init__(self, jitter: JitterBuffer, client_name: str):
        self.jitter = jitter
        self.client_name = client_name
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._reset_state()

    def _reset_state(self) -> None:
        self.state = "idle"          # idle | connecting | connected | lost | rejected | error
        self.detail = ""
        self.reject_reason = 0
        self.host = ""
        self.ip = ""
        self.port = P.DEFAULT_PORT
        self.code = 0
        self.phone_name = ""
        self.device_id: int | None = None
        self.sample_rate = 0
        self.muted = False
        self.mic_error = False
        self.received = 0
        self.lost = 0
        self.late = 0
        self.started_at = 0.0
        self.last_rx = 0.0
        self.last_audio = 0.0
        self.unreachable_at = 0.0
        self._expected_seq: int | None = None

    # -- public API (call from the UI thread) ---------------------------------

    @property
    def active(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def connect(self, host: str, code: int, port: int = P.DEFAULT_PORT) -> None:
        self.disconnect()
        self._reset_state()
        self.host, self.port, self.code = host, port, code
        self.state = "connecting"
        self.started_at = time.monotonic()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(self._stop,),
                                        name="MicRelay-client", daemon=True)
        self._thread.start()

    def disconnect(self) -> None:
        thread = self._thread
        if thread is not None:
            self._stop.set()
            thread.join(timeout=2.0)
        self._thread = None
        if self.state not in ("rejected", "error"):
            self.state = "idle"

    def snapshot(self) -> dict:
        now = time.monotonic()
        total = self.received + self.lost
        return {
            "state": self.state,
            "detail": self.detail,
            "host": self.host,
            "ip": self.ip,
            "port": self.port,
            "phone_name": self.phone_name,
            "device_id": self.device_id,
            "sample_rate": self.sample_rate,
            "muted": self.muted,
            "mic_error": self.mic_error,
            "receiving": self.last_audio > 0 and now - self.last_audio < 0.5,
            "unreachable": self.unreachable_at > 0 and now - self.unreachable_at < 3.0,
            "elapsed": now - self.started_at if self.started_at else 0.0,
            "since_rx": now - self.last_rx if self.last_rx else None,
            "loss_pct": 100.0 * self.lost / total if total else 0.0,
            "received": self.received,
            "lost": self.lost,
            "late": self.late,
        }

    # -- worker thread ----------------------------------------------------------

    def _run(self, stop: threading.Event) -> None:
        try:
            infos = socket.getaddrinfo(self.host, self.port, socket.AF_INET, socket.SOCK_DGRAM)
            self.ip = infos[0][4][0]
        except (OSError, IndexError):
            self.state, self.detail = "error", f"Can't find the address '{self.host}'."
            return

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
            except OSError:
                pass
            sock.bind(("", 0))
            sock.settimeout(0.05)
            self._loop(sock, stop)
        except Exception as exc:  # never let the thread die silently
            log.exception("client thread crashed")
            self.state, self.detail = "error", f"Network error: {exc}"
        finally:
            sock.close()

    def _loop(self, sock: socket.socket, stop: threading.Event) -> None:
        session = random.getrandbits(32)
        hello = P.build_hello(session, self.code, self.client_name)
        peer = (self.ip, self.port)
        next_hello = 0.0

        while not stop.is_set():
            now = time.monotonic()
            if now >= next_hello:
                try:
                    sock.sendto(hello, peer)
                except OSError as exc:
                    self.detail = f"Can't send to {self.ip}: {exc.strerror or exc}"
                next_hello = now + (HELLO_INTERVAL_S if self.state == "connected" else HELLO_RETRY_S)

            try:
                data, addr = sock.recvfrom(4096)
            except socket.timeout:
                data = None
            except ConnectionResetError:
                # Windows reports an ICMP "port unreachable" like this: the phone is
                # there, but nothing is listening on the MicRelay port.
                self.unreachable_at = now
                data = None
            except OSError:
                data = None
                stop.wait(0.05)

            if data is not None and addr[0] == self.ip:
                if self._handle(P.parse(data), session, now):
                    break  # rejected

            if self.state == "connected" and now - self.last_rx > LINK_TIMEOUT_S:
                self.state = "lost"
                self.detail = ""
                self._expected_seq = None

        bye = P.build_bye(session)
        for _ in range(2):
            try:
                sock.sendto(bye, peer)
            except OSError:
                pass

    def _handle(self, msg, session: int, now: float) -> bool:
        """Process one packet from the phone. Returns True if the session must end."""
        if isinstance(msg, P.Audio):
            if msg.session != session:
                return False
            self.last_rx = self.last_audio = now
            if self.state != "connected":
                self.state, self.detail = "connected", ""
            self.muted = msg.muted
            self._on_audio(msg)
        elif isinstance(msg, P.Welcome):
            if msg.session != session:
                return False
            self.last_rx = now
            self.phone_name = msg.name
            self.device_id = msg.device_id
            self.sample_rate = msg.sample_rate
            self.muted = msg.muted
            self.mic_error = msg.mic_error
            if self.state != "connected":
                self.state, self.detail = "connected", ""
        elif isinstance(msg, P.Reject):
            if msg.session != session:
                return False
            self.state = "rejected"
            self.reject_reason = msg.reason
            self.detail = {P.REJECT_BAD_CODE: "Wrong pairing code.",
                           P.REJECT_BUSY: "The phone is already streaming to as many PCs as it can."
                           }.get(msg.reason, f"Refused by the phone (reason {msg.reason}).")
            return True
        elif isinstance(msg, P.Bye):
            if msg.session == session:
                self.state, self.detail = "lost", "MicRelay was stopped on the phone."
                self._expected_seq = None
        return False

    def _on_audio(self, msg: P.Audio) -> None:
        samples = np.frombuffer(msg.pcm, dtype="<i2").astype(np.float32) * (1.0 / 32768.0)
        if msg.channels > 1:
            usable = len(samples) - len(samples) % msg.channels
            samples = samples[:usable].reshape(-1, msg.channels).mean(axis=1)
        if msg.sample_rate != self.jitter.in_rate:
            self.jitter.reset(msg.sample_rate)
            self._expected_seq = None
        self.sample_rate = msg.sample_rate

        expected = self._expected_seq
        if expected is not None:
            gap = (msg.seq - expected) & 0xFFFFFFFF
            if gap >= 0x80000000:
                gap -= 0x100000000           # negative: an old (late or duplicate) packet
            if gap < 0 and gap >= -MAX_GAP_PACKETS:
                self.late += 1
                return                       # its slot was already filled with silence
            if 0 < gap <= MAX_GAP_PACKETS:
                self.lost += gap
                self.jitter.push_silence(gap * len(samples))
            # larger jumps mean the phone restarted its stream: just carry on
        self._expected_seq = (msg.seq + 1) & 0xFFFFFFFF
        self.received += 1
        self.jitter.push(samples)
