"""Application controller: ties discovery, the network client, the jitter buffer and
the audio output together. Has no UI code, so the GUI and the CLI share it."""
from __future__ import annotations

import logging
import math
import platform
import socket
import time
from dataclasses import dataclass

from . import config as cfgmod
from . import protocol as P
from .audio_out import AudioOutput, OutputDevice, find_virtual_cable, list_output_devices, reinit_portaudio
from .client import RelayClient, parse_code, parse_host
from .discovery import Discovery, PhoneInfo
from .jitter import JitterBuffer
from .protocol import DEFAULT_PORT

log = logging.getLogger(__name__)


@dataclass
class Status:
    kind: str     # idle | connecting | streaming | warning | error
    text: str
    detail: str = ""


def db_to_gain(db: float) -> float:
    return 10.0 ** (db / 20.0)


def default_pc_name() -> str:
    return (platform.node() or socket.gethostname() or "PC")[:60]


class Controller:
    FOLLOW_AFTER_S = 3.0   # re-locate a phone whose address changed after this long

    def __init__(self, cfg: dict | None = None, pc_name: str | None = None, save_config: bool = True):
        self.cfg = cfg if cfg is not None else cfgmod.load()
        self._save_enabled = save_config
        self.jitter = JitterBuffer(target_ms=self.cfg["buffer_ms"])
        self.output = AudioOutput(self.jitter)
        self.output.gain = db_to_gain(self.cfg["gain_db"])
        self.client = RelayClient(self.jitter, pc_name or default_pc_name())
        self.discovery = Discovery(extra_hosts=lambda: [self.cfg.get("host", "")])
        self.devices: list[OutputDevice] = []
        self._code_text = ""
        self._last_follow = 0.0

    # -- lifecycle -----------------------------------------------------------------

    def start(self) -> None:
        self.discovery.start()

    def shutdown(self) -> None:
        self.client.disconnect()
        self.output.stop()
        self.discovery.stop()
        self.save()

    def save(self) -> None:
        if self._save_enabled:
            cfgmod.save(self.cfg)

    # -- devices -------------------------------------------------------------------

    def refresh_devices(self) -> list[OutputDevice]:
        self.devices = list_output_devices()
        return self.devices

    def cable_device(self) -> OutputDevice | None:
        return find_virtual_cable(self.devices)

    def default_output_name(self) -> str | None:
        """Windows' current default playback device (as of the last device scan)."""
        for d in self.devices:
            if d.is_default:
                return d.name
        return None

    def rescan_audio(self, prefer_cable: bool = False) -> bool:
        """Read Windows' device list again (e.g. after installing VB-CABLE).

        With ``prefer_cable`` the audio moves to VB-CABLE if it's now there;
        otherwise it stays on the device in use. Returns True if VB-CABLE is found."""
        was_running = self.output.running
        previous = self.output.device
        if was_running:
            self.output.stop()
        if not reinit_portaudio():
            log.warning("this sounddevice version can't re-read devices; restart MicRelay")
        self.refresh_devices()
        cable = self.cable_device()
        if cable is not None and prefer_cable:
            self.cfg["output"] = cable.name
            self.save()
        if was_running:
            target = ((cable if prefer_cable else None)
                      or (self.device_by_name(previous.name) if previous else None)
                      or self.preferred_device())
            if target is not None:
                self.output.start(target)
        return cable is not None

    def preferred_device(self) -> OutputDevice | None:
        saved = self.cfg.get("output") or ""
        for d in self.devices:
            if d.name == saved:
                return d
        cable = self.cable_device()
        if cable:
            return cable
        for d in self.devices:
            if d.is_default:
                return d
        return self.devices[0] if self.devices else None

    def device_by_name(self, name: str) -> OutputDevice | None:
        for d in self.devices:
            if d.name == name or d.label == name:
                return d
        lowered = name.lower()
        for d in self.devices:
            if lowered in d.name.lower():
                return d
        return None

    def switch_output(self, device: OutputDevice) -> None:
        self.cfg["output"] = device.name
        if self.output.running:
            self.output.start(device)
        self.save()

    # -- connection ------------------------------------------------------------------

    def code_for(self, device_id: int | None) -> str:
        if device_id is not None:
            code = self.cfg["codes"].get(f"{device_id:08x}")
            if code:
                return code
        return self.cfg.get("last_code", "")

    def connect(self, host_text: str, code_text: str, device: OutputDevice | None = None,
                device_id: int | None = None) -> None:
        host, port = parse_host(host_text)
        code = parse_code(code_text)
        if not self.devices:
            self.refresh_devices()
        device = device or self.preferred_device()
        if device is None:
            raise RuntimeError("No audio output device was found on this PC.")
        if not self.output.running or self.output.device is None or self.output.device.name != device.name:
            self.output.start(device)
        self.jitter.reset()
        self.client.connect(host, code, port)
        self._code_text = f"{code:06d}"
        self.cfg.update(host=host_text.strip(), output=device.name, last_code=self._code_text)
        if device_id is not None:
            self.cfg["device_id"] = device_id
        self.save()

    def disconnect(self) -> None:
        self.client.disconnect()
        self.output.stop()

    def set_buffer_ms(self, ms: float) -> None:
        ms = int(round(min(300, max(20, ms))))
        self.jitter.set_target_ms(ms)
        self.cfg["buffer_ms"] = ms

    def set_gain_db(self, db: float) -> None:
        db = round(min(30.0, max(-12.0, db)), 1)
        self.output.gain = db_to_gain(db)
        self.cfg["gain_db"] = db

    def set_muted(self, muted: bool) -> None:
        self.output.muted = muted

    def tick(self) -> None:
        """Call periodically (e.g. every 100 ms) from the UI thread."""
        c = self.client
        if c.state == "connected" and c.device_id is not None:
            key = f"{c.device_id:08x}"
            if self.cfg["codes"].get(key) != self._code_text or self.cfg.get("device_id") != c.device_id:
                self.cfg["codes"][key] = self._code_text
                self.cfg["device_id"] = c.device_id
                self.save()
        self._follow_phone()

    def _follow_phone(self) -> None:
        """If the phone got a new IP address (DHCP), find it by its id and reconnect."""
        c = self.client
        if not c.active or c.state not in ("connecting", "lost"):
            return
        now = time.monotonic()
        since = c.snapshot()["since_rx"]
        waited = since if since is not None else c.snapshot()["elapsed"]
        if waited < self.FOLLOW_AFTER_S or now - self._last_follow < self.FOLLOW_AFTER_S:
            return
        device_id = c.device_id if c.device_id is not None else self.cfg.get("device_id")
        if device_id is None:
            return
        phone = self.discovery.find(device_id)
        if phone is None or phone.ip == c.ip:
            return
        self._last_follow = now
        log.info("phone %08x moved from %s to %s, reconnecting", device_id, c.ip, phone.ip)
        new_host = phone.ip if phone.port == DEFAULT_PORT else f"{phone.ip}:{phone.port}"
        self.client.connect(phone.ip, c.code, phone.port)
        self.cfg["host"] = new_host
        self.save()

    def auto_connect(self) -> bool:
        """Connect to the last phone if the user asked for that. Returns True if started."""
        if not self.cfg.get("auto_connect") or not self.cfg.get("host") or not self.cfg.get("last_code"):
            return False
        try:
            self.connect(self.cfg["host"], self.cfg["last_code"], device_id=self.cfg.get("device_id"))
            return True
        except Exception as exc:
            log.warning("auto-connect failed: %s", exc)
            return False

    # -- status ----------------------------------------------------------------------

    def phones(self) -> list[PhoneInfo]:
        return self.discovery.snapshot()

    def status(self) -> Status:
        c = self.client.snapshot()
        state = c["state"]
        where = c["host"] or "the phone"
        if state == "idle":
            return Status("idle", "Not connected",
                          "Start MicRelay on the phone, pick it above (or type its address) and press Connect.")
        if state == "error":
            return Status("error", "Can't connect", c["detail"])
        if state == "rejected":
            if self.client.reject_reason == P.REJECT_BAD_CODE:
                return Status("error", "Wrong pairing code",
                              "Type the 6-digit code shown in the MicRelay app on the phone, then connect again.")
            return Status("error", "The phone refused the connection", c["detail"])
        if state == "connecting":
            if c["unreachable"]:
                return Status("warning", f"{where} answered, but MicRelay isn't running there",
                              "Open MicRelay on the phone and tap Start.")
            if c["elapsed"] < 3:
                return Status("connecting", f"Connecting to {where}…", c["detail"])
            return Status("connecting", f"Connecting to {where}…",
                          c["detail"] or "No answer yet. Is MicRelay started on the phone, and are both "
                          "devices on the same Wi-Fi? (VPNs and guest networks can block this.)")
        if state == "lost":
            return Status("warning", "Connection lost — retrying…",
                          c["detail"] or "Check that the phone is still on Wi-Fi and MicRelay is running.")

        name = c["phone_name"] or where
        if c["mic_error"]:
            return Status("warning", f"Connected to {name}",
                          "The phone can't open its microphone. Close apps that might be using it "
                          "(calls, voice recorders) and try another microphone mode.")
        if not c["receiving"]:
            return Status("connecting", f"Connected to {name}, waiting for audio…", "")
        js = self.jitter.stats()
        text = f"Streaming from {name}" + (" (muted on the phone)" if c["muted"] else "")
        rate = c["sample_rate"] / 1000.0
        latency = js["level_ms"] + self.output.latency_ms
        detail = (f"{rate:g} kHz  ·  buffer {js['level_ms']:.0f} ms  ·  "
                  f"PC-side latency ≈{latency:.0f} ms  ·  loss {c['loss_pct']:.1f}%")
        if js["underruns"]:
            detail += f"  ·  dropouts {js['underruns']}"
        return Status("streaming", text, detail)

    def level_db(self) -> float:
        peak = self.output.take_peak()
        return 20.0 * math.log10(peak) if peak > 1e-5 else -100.0
