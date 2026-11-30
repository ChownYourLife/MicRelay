"""MicRelay wire protocol, version 1.

Everything travels over UDP. The phone listens on one port (default 50505)
and the PC is the client: the PC always speaks first, so Windows never needs
an inbound firewall rule.

Every packet starts with a 4-byte header: b"MR", protocol version, type.
Integers are big-endian. Audio samples are signed 16-bit little-endian PCM.

  type  name      direction        body
  ----  --------  ---------------  ----------------------------------------------
   1    DISCOVER  PC -> broadcast  (empty)
   2    ANNOUNCE  phone -> PC      u32 device_id, u32 rate, u16 port, u8 flags, name
   3    HELLO     PC -> phone      u32 session, u32 code, name         (every 1 s)
   4    WELCOME   phone -> PC      u32 session, u32 device_id, u32 rate, u8 flags, name
   5    REJECT    phone -> PC      u32 session, u8 reason (1 wrong code, 2 too many PCs)
   6    BYE       both ways        u32 session
  16    AUDIO     phone -> PC      u32 session, u32 seq, u32 rate, u8 flags, u8 channels, PCM

"name" is a u8 length followed by that many bytes of UTF-8.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

MAGIC = b"MR"
VERSION = 1
DEFAULT_PORT = 50505

DISCOVER, ANNOUNCE, HELLO, WELCOME, REJECT, BYE = 1, 2, 3, 4, 5, 6
AUDIO = 16

REJECT_BAD_CODE = 1
REJECT_BUSY = 2        # the phone already streams to its maximum number of PCs

FLAG_MUTED = 0x01      # WELCOME and AUDIO
FLAG_MIC_ERROR = 0x02  # WELCOME
FLAG_BUSY = 0x01       # ANNOUNCE: the phone is already streaming to a PC

MAX_NAME = 64

_HDR = struct.Struct("!2sBB")
_AUDIO = struct.Struct("!2sBBIIIBB")  # header + session, seq, rate, flags, channels
_ANNOUNCE = struct.Struct("!IIHB")    # device_id, rate, port, flags
_HELLO = struct.Struct("!II")         # session, code
_WELCOME = struct.Struct("!IIIB")     # session, device_id, rate, flags
_REJECT = struct.Struct("!IB")        # session, reason
_BYE = struct.Struct("!I")            # session

AUDIO_HEADER_SIZE = _AUDIO.size  # 18


@dataclass
class Announce:
    device_id: int
    sample_rate: int
    port: int
    busy: bool
    name: str


@dataclass
class Hello:
    session: int
    code: int
    name: str


@dataclass
class Welcome:
    session: int
    device_id: int
    sample_rate: int
    muted: bool
    mic_error: bool
    name: str


@dataclass
class Reject:
    session: int
    reason: int


@dataclass
class Bye:
    session: int


@dataclass
class Audio:
    session: int
    seq: int
    sample_rate: int
    muted: bool
    channels: int
    pcm: bytes


def _header(kind: int) -> bytes:
    return _HDR.pack(MAGIC, VERSION, kind)


def encode_name(name: str) -> bytes:
    raw = name.encode("utf-8")
    if len(raw) > MAX_NAME:
        # Cut at the limit without leaving half a UTF-8 character behind.
        raw = raw[:MAX_NAME].decode("utf-8", "ignore").encode("utf-8")
    return bytes([len(raw)]) + raw


def _decode_name(data: bytes, offset: int) -> str:
    if offset >= len(data):
        return ""
    n = data[offset]
    return bytes(data[offset + 1: offset + 1 + n]).decode("utf-8", "replace")


# --- PC -> phone -------------------------------------------------------------

def build_discover() -> bytes:
    return _header(DISCOVER)


def build_hello(session: int, code: int, name: str) -> bytes:
    return _header(HELLO) + _HELLO.pack(session, code) + encode_name(name)


def build_bye(session: int) -> bytes:
    return _header(BYE) + _BYE.pack(session)


# --- phone -> PC (used by tests and tools/fake_phone.py) ---------------------

def build_announce(device_id: int, sample_rate: int, port: int, busy: bool, name: str) -> bytes:
    return (_header(ANNOUNCE)
            + _ANNOUNCE.pack(device_id, sample_rate, port, FLAG_BUSY if busy else 0)
            + encode_name(name))


def build_welcome(session: int, device_id: int, sample_rate: int,
                  muted: bool, mic_error: bool, name: str) -> bytes:
    flags = (FLAG_MUTED if muted else 0) | (FLAG_MIC_ERROR if mic_error else 0)
    return _header(WELCOME) + _WELCOME.pack(session, device_id, sample_rate, flags) + encode_name(name)


def build_reject(session: int, reason: int) -> bytes:
    return _header(REJECT) + _REJECT.pack(session, reason)


def build_audio(session: int, seq: int, sample_rate: int, pcm: bytes,
                muted: bool = False, channels: int = 1) -> bytes:
    return _AUDIO.pack(MAGIC, VERSION, AUDIO, session, seq & 0xFFFFFFFF, sample_rate,
                       FLAG_MUTED if muted else 0, channels) + pcm


# --- parsing -----------------------------------------------------------------

def parse(data: bytes):
    """Decode one datagram. Returns a message dataclass, or None if it isn't ours."""
    if len(data) < _HDR.size:
        return None
    magic, version, kind = _HDR.unpack_from(data)
    if magic != MAGIC or version != VERSION:
        return None
    body = _HDR.size
    try:
        if kind == AUDIO:
            _, _, _, session, seq, rate, flags, channels = _AUDIO.unpack_from(data)
            return Audio(session, seq, rate, bool(flags & FLAG_MUTED), channels or 1,
                         bytes(data[_AUDIO.size:]))
        if kind == WELCOME:
            session, device_id, rate, flags = _WELCOME.unpack_from(data, body)
            return Welcome(session, device_id, rate, bool(flags & FLAG_MUTED),
                           bool(flags & FLAG_MIC_ERROR), _decode_name(data, body + _WELCOME.size))
        if kind == ANNOUNCE:
            device_id, rate, port, flags = _ANNOUNCE.unpack_from(data, body)
            return Announce(device_id, rate, port, bool(flags & FLAG_BUSY),
                            _decode_name(data, body + _ANNOUNCE.size))
        if kind == REJECT:
            session, reason = _REJECT.unpack_from(data, body)
            return Reject(session, reason)
        if kind == BYE:
            (session,) = _BYE.unpack_from(data, body)
            return Bye(session)
        if kind == HELLO:
            session, code = _HELLO.unpack_from(data, body)
            return Hello(session, code, _decode_name(data, body + _HELLO.size))
        if kind == DISCOVER:
            return "discover"
    except struct.error:
        return None
    return None
