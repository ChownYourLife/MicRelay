"""Settings, stored as JSON in %APPDATA%\\MicRelay\\config.json (or ~/.config/micrelay)."""
from __future__ import annotations

import json
import logging
import os
import sys

log = logging.getLogger(__name__)

DEFAULTS = {
    "host": "",            # last phone address typed or picked
    "device_id": None,     # last phone's id, used to follow it if its IP changes
    "last_code": "",       # last pairing code that worked
    "codes": {},           # phone device_id (hex) -> pairing code
    "output": "",          # output device name
    "buffer_ms": 60,
    "gain_db": 0.0,
    "auto_connect": False,
    "vbcable_offered": False,  # already offered to install VB-CABLE at start-up
}


def config_dir() -> str:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "MicRelay")
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "micrelay")


def config_path() -> str:
    return os.path.join(config_dir(), "config.json")


def load(path: str | None = None) -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))  # deep copy
    path = path or config_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            stored = json.load(f)
        if isinstance(stored, dict):
            cfg.update({k: v for k, v in stored.items() if k in DEFAULTS})
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        log.warning("ignoring unreadable config %s: %s", path, exc)
    try:
        cfg["buffer_ms"] = int(min(300, max(20, float(cfg["buffer_ms"]))))
        cfg["gain_db"] = float(min(30, max(-12, float(cfg["gain_db"]))))
    except (TypeError, ValueError):
        cfg["buffer_ms"], cfg["gain_db"] = DEFAULTS["buffer_ms"], DEFAULTS["gain_db"]
    if not isinstance(cfg.get("codes"), dict):
        cfg["codes"] = {}
    return cfg


def save(cfg: dict, path: str | None = None) -> None:
    path = path or config_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        os.replace(tmp, path)
    except OSError as exc:
        log.warning("could not save config: %s", exc)
