"""Finds MicRelay phones on the local network.

Every couple of seconds the PC broadcasts a DISCOVER packet on each network
adapter; running phones answer with ANNOUNCE. Windows Firewall lets unicast
replies to our own broadcasts through, so no firewall rule is needed.
"""
from __future__ import annotations

import logging
import select
import socket
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterable

from . import protocol as P

log = logging.getLogger(__name__)


@dataclass
class PhoneInfo:
    device_id: int
    name: str
    ip: str
    port: int
    sample_rate: int
    busy: bool
    last_seen: float


def local_ipv4s() -> list[str]:
    """IPv4 addresses of this PC's network adapters (no loopback / link-local)."""
    ips: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.254.254.254", 1))  # no packet is sent; this just picks a route
            ips.add(s.getsockname()[0])
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith(("127.", "169.254.", "0.")))


class Discovery:
    def __init__(self, port: int = P.DEFAULT_PORT, interval_s: float = 2.0,
                 extra_hosts: Callable[[], Iterable[str]] | None = None):
        self.port = port
        self.interval_s = interval_s
        self.extra_hosts = extra_hosts
        self._phones: dict[int, PhoneInfo] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(self._stop,),
                                        name="MicRelay-discovery", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
        self._thread = None

    def snapshot(self) -> list[PhoneInfo]:
        cutoff = time.monotonic() - self.interval_s * 3
        with self._lock:
            for key in [k for k, p in self._phones.items() if p.last_seen < cutoff]:
                del self._phones[key]
            return sorted(self._phones.values(), key=lambda p: (p.name.lower(), p.ip))

    def find(self, device_id: int) -> PhoneInfo | None:
        for phone in self.snapshot():
            if phone.device_id == device_id:
                return phone
        return None

    # -- worker -------------------------------------------------------------------

    def _run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            started = time.monotonic()
            try:
                self.probe(timeout_s=min(1.0, self.interval_s * 0.6))
            except Exception:
                log.exception("discovery round failed")
            stop.wait(max(0.1, self.interval_s - (time.monotonic() - started)))

    def probe(self, timeout_s: float = 1.0) -> list[PhoneInfo]:
        """Send one round of DISCOVER packets and collect answers for ``timeout_s``."""
        socks: list[socket.socket] = []
        packet = P.build_discover()
        try:
            for ip in [None] + local_ipv4s():
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    s.bind((ip or "", 0))
                except OSError:
                    s.close()
                    continue
                socks.append(s)
                targets = ["255.255.255.255"]
                if ip:
                    targets.append(ip.rsplit(".", 1)[0] + ".255")  # assumes a /24 home network
                else:
                    targets.extend(self._unicast_targets())
                for target in targets:
                    try:
                        s.sendto(packet, (target, self.port))
                    except OSError:
                        pass

            found: dict[int, PhoneInfo] = {}   # a phone may answer several probes
            deadline = time.monotonic() + timeout_s
            while socks:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                readable, _, _ = select.select(socks, [], [], remaining)
                for s in readable:
                    try:
                        data, addr = s.recvfrom(2048)
                    except OSError:
                        continue
                    msg = P.parse(data)
                    if isinstance(msg, P.Announce):
                        info = PhoneInfo(msg.device_id, msg.name or addr[0], addr[0],
                                         msg.port or addr[1], msg.sample_rate, msg.busy,
                                         time.monotonic())
                        with self._lock:
                            self._phones[msg.device_id] = info
                        found.setdefault(msg.device_id, info)
            return list(found.values())
        finally:
            for s in socks:
                s.close()

    def _unicast_targets(self) -> list[str]:
        """Hosts typed by the user get a direct probe too (helps where broadcasts are blocked)."""
        if not self.extra_hosts:
            return []
        targets = []
        for host in self.extra_hosts():
            host = (host or "").strip().split(":")[0]
            if not host:
                continue
            try:
                targets.append(socket.gethostbyname(host))
            except OSError:
                pass
        return targets
