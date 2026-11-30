"""Installs VB-CABLE, the free virtual audio driver MicRelay plays into.

VB-CABLE is donationware by VB-Audio Software (https://vb-audio.com/Cable/).
Its terms don't allow bundling it with other software, so MicRelay downloads
the official driver pack from VB-Audio when the user asks, checks that the
installer carries a valid digital signature from VB-Audio, and runs it.
Windows then asks for administrator rights and whether to trust the driver;
VB-Audio confirms that driver prompt can't be skipped.
"""
from __future__ import annotations

import ctypes
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from typing import Callable, Optional

log = logging.getLogger(__name__)

CABLE_PAGE = "https://vb-audio.com/Cable/"
DOWNLOAD_BASE = "https://download.vb-audio.com/Download_CABLE/"
# Tried after whatever the web page links to; newest first.
FALLBACK_PACKS = ("VBCABLE_Driver_Pack46.zip", "VBCABLE_Driver_Pack45.zip", "VBCABLE_Driver_Pack43.zip")
PACK_RE = re.compile(r"VBCABLE_Driver_Pack(\d+)\.zip", re.IGNORECASE)
SETUP_RE = re.compile(r"(?:^|/)VBCABLE_Setup(?:_([A-Za-z0-9]+))?\.exe$", re.IGNORECASE)
TRUSTED_SIGNERS = ("vb-audio", "vb audio", "burel")    # VB-Audio Software / Vincent Burel
INSTALL_ARGS = "-i -h"                                  # install, hide the installer's own window
MAX_PACK_BYTES = 64 * 1024 * 1024
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) MicRelay"

Progress = Callable[[str, Optional[float]], None]       # message, fraction done (or None)


class InstallError(Exception):
    """Installation failed; the message is written for the user."""


class Cancelled(InstallError):
    """The user said no to Windows' administrator prompt."""


class DownloadError(InstallError):
    """VB-Audio's website couldn't be reached or gave something unusable."""


class UntrustedSigner(InstallError):
    """The installer is validly signed, but not by VB-Audio."""

    def __init__(self, subject: str):
        super().__init__(f"The installer is signed by an unexpected publisher:\n{subject}")
        self.subject = subject


def supported() -> bool:
    return sys.platform == "win32"


def _report(progress: Progress | None, message: str, fraction: float | None = None) -> None:
    log.info("vbcable: %s", message)
    if progress:
        progress(message, fraction)


# --- finding and downloading the driver pack ------------------------------------------

def pack_urls(page_html: str | None) -> list[str]:
    """Download URLs to try, newest pack first: those linked from VB-Audio's page plus known ones."""
    numbers = {int(m.group(1)) for m in PACK_RE.finditer(page_html or "")}
    numbers |= {int(PACK_RE.search(name).group(1)) for name in FALLBACK_PACKS}
    return [f"{DOWNLOAD_BASE}VBCABLE_Driver_Pack{n}.zip" for n in sorted(numbers, reverse=True)]


def _open(url: str, timeout: float):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}),
                                  timeout=timeout)


def fetch_page(timeout: float = 15.0) -> str | None:
    try:
        with _open(CABLE_PAGE, timeout) as resp:
            return resp.read(3_000_000).decode("utf-8", "replace")
    except (OSError, ValueError) as exc:
        log.warning("could not read %s: %s", CABLE_PAGE, exc)
        return None


def download(url: str, dest_dir: str, progress: Progress | None = None, timeout: float = 30.0) -> str:
    path = os.path.join(dest_dir, url.rsplit("/", 1)[-1])
    with _open(url, timeout) as resp, open(path, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        if total > MAX_PACK_BYTES:
            raise InstallError("The VB-CABLE download is unexpectedly large.")
        done = 0
        while True:
            chunk = resp.read(64 * 1024)
            if not chunk:
                break
            done += len(chunk)
            if done > MAX_PACK_BYTES:
                raise InstallError("The VB-CABLE download is unexpectedly large.")
            out.write(chunk)
            percent = f" {100 * done // total}%" if total else f" {done // 1024} KB"
            _report(progress, "Downloading VB-CABLE from vb-audio.com…" + percent,
                    done / total if total else None)
    if not zipfile.is_zipfile(path):
        raise InstallError("The downloaded file isn't a zip archive.")
    return path


def download_pack(dest_dir: str, progress: Progress | None = None) -> str:
    """Download the newest driver pack that works. Returns the zip's path."""
    _report(progress, "Looking up the latest VB-CABLE on vb-audio.com…")
    errors = []
    for url in pack_urls(fetch_page()):
        try:
            path = download(url, dest_dir, progress)
            with zipfile.ZipFile(path) as zf:
                choose_installer(zf.namelist())
            return path
        except (OSError, InstallError, zipfile.BadZipFile) as exc:
            log.warning("download of %s failed: %s", url, exc)
            errors.append(f"{url.rsplit('/', 1)[-1]}: {exc}")
    raise DownloadError("Couldn't download VB-CABLE from vb-audio.com.\n\n" + "\n".join(errors[:4]))


# --- picking and checking the installer ----------------------------------------------------

def native_arch() -> str:
    """'x64', 'x86' or 'arm64' for the Windows running underneath (even under emulation)."""
    if sys.platform == "win32":
        try:
            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            fn = k32.IsWow64Process2
            fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ushort), ctypes.POINTER(ctypes.c_ushort)]
            proc_machine, native_machine = ctypes.c_ushort(), ctypes.c_ushort()
            if fn(k32.GetCurrentProcess(), ctypes.byref(proc_machine), ctypes.byref(native_machine)):
                return {0xAA64: "arm64", 0x8664: "x64", 0x014C: "x86"}.get(native_machine.value, "x64")
        except (AttributeError, OSError):
            pass
    machine = (os.environ.get("PROCESSOR_ARCHITEW6432") or os.environ.get("PROCESSOR_ARCHITECTURE")
               or platform.machine()).lower()
    if "arm64" in machine or "aarch64" in machine:
        return "arm64"
    return "x64" if machine in ("amd64", "x86_64", "x64", "em64t") else "x86"


def choose_installer(names: list[str], arch: str | None = None) -> str:
    """Pick the setup program for this PC from the names inside the driver pack."""
    arch = arch or native_arch()
    setups: dict[str, str] = {}
    for name in names:
        m = SETUP_RE.search(name)
        if m:
            setups[(m.group(1) or "").lower()] = name
    wanted = {"arm64": ["arm64", "arm", "a64"], "x64": ["x64", "amd64", "64"], "x86": ["", "x86", "32"]}[arch]
    if arch == "arm64" and any(re.search(r"arm.*\.sys$", n, re.IGNORECASE) for n in names):
        wanted.append("x64")    # newer packs: the x64 setup also installs the included ARM64 driver
    for suffix in wanted:
        if suffix in setups:
            return setups[suffix]
    raise InstallError(f"The VB-CABLE package has no installer for this PC ({arch}). "
                       f"Found: {', '.join(sorted(setups.values())) or 'none'}.")


def extract(zip_path: str, dest_dir: str) -> str:
    """Unpack the driver pack (the setup needs its .inf/.sys/.cat files next to it).
    Returns the full path of the right setup program."""
    os.makedirs(dest_dir, exist_ok=True)
    root = os.path.realpath(dest_dir)
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.namelist():
            target = os.path.realpath(os.path.join(root, member))
            if os.path.commonpath([root, target]) != root:
                raise InstallError("The VB-CABLE package contains unsafe file paths.")
        zf.extractall(root)
        return os.path.join(root, *choose_installer(zf.namelist()).split("/"))


def _windows_powershell() -> str:
    exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                       "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    return exe if os.path.isfile(exe) else "powershell.exe"


def signature(path: str) -> tuple[str, str]:
    """Windows' verdict on the file's digital signature: (status, signer subject)."""
    script = ("$s = Get-AuthenticodeSignature -LiteralPath $env:MICRELAY_CHECK_FILE; "
              "Write-Output ([string]$s.Status); Write-Output ([string]$s.SignerCertificate.Subject)")
    # A module path inherited from PowerShell 7 makes Windows PowerShell load the wrong
    # security module; without it, Windows PowerShell uses its own defaults. (Python keeps
    # Windows environment names upper-case, so compare case-insensitively.)
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    env["MICRELAY_CHECK_FILE"] = path
    try:
        result = subprocess.run(
            [_windows_powershell(), "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=90, env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        raise InstallError(f"Couldn't check the installer's signature: {exc}") from exc
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if not lines:
        log.warning("signature check gave no answer (exit %s): %s", result.returncode, result.stderr.strip())
        detail = result.stderr.strip().splitlines()
        return "Unknown" + (f" ({detail[0][:160]})" if detail else ""), ""
    return lines[0], (lines[1] if len(lines) > 1 else "")


def is_trusted_signer(subject: str) -> bool:
    s = subject.lower()
    return any(name in s for name in TRUSTED_SIGNERS)


# --- running it -----------------------------------------------------------------------------

def run_elevated(exe: str, args: str, timeout_s: float = 900.0) -> int:
    """Start ``exe`` with administrator rights (Windows shows its UAC prompt) and wait for it."""
    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
                    ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR),
                    ("lpParameters", wintypes.LPCWSTR), ("lpDirectory", wintypes.LPCWSTR),
                    ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                    ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY), ("dwHotKey", wintypes.DWORD),
                    ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]

    SEE_MASK_NOCLOSEPROCESS, SEE_MASK_NOASYNC = 0x40, 0x100
    ERROR_CANCELLED, WAIT_TIMEOUT = 1223, 0x102

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
    info.lpVerb = "runas"
    info.lpFile = exe
    info.lpParameters = args
    info.lpDirectory = os.path.dirname(exe)
    info.nShow = 1  # SW_SHOWNORMAL
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        err = ctypes.get_last_error()
        if err == ERROR_CANCELLED:
            raise Cancelled("The installation was cancelled.")
        raise InstallError(f"Couldn't start the VB-CABLE installer: {ctypes.FormatError(err).strip()}")
    if not info.hProcess:
        return 0
    try:
        if kernel32.WaitForSingleObject(info.hProcess, int(timeout_s * 1000)) == WAIT_TIMEOUT:
            raise InstallError("The VB-CABLE installer didn't finish in time.")
        code = wintypes.DWORD(0)
        kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
        return int(code.value)
    finally:
        kernel32.CloseHandle(info.hProcess)


def install(progress: Progress | None = None, zip_path: str | None = None,
            allow_signer: Callable[[str], bool] | None = None, keep_dir: str | None = None) -> int:
    """Download (unless ``zip_path`` is given), verify and run the VB-CABLE installer.

    ``allow_signer`` is asked when the installer is validly signed but not by
    VB-Audio. Returns the installer's exit code. Raises InstallError."""
    if not supported():
        raise InstallError("Automatic installation only works on Windows.")
    work = keep_dir or tempfile.mkdtemp(prefix="micrelay-vbcable-")
    os.makedirs(work, exist_ok=True)
    try:
        if zip_path is None:
            zip_path = download_pack(work, progress)
        _report(progress, "Unpacking VB-CABLE…")
        exe = extract(zip_path, os.path.join(work, "pack"))
        _report(progress, "Checking the installer's digital signature…")
        status, subject = signature(exe)
        log.info("installer %s: signature %s, signer %s", exe, status, subject)
        if status != "Valid":
            raise InstallError(f"The VB-CABLE installer's digital signature isn't valid ({status}), "
                               "so MicRelay won't run it.")
        if not is_trusted_signer(subject) and not (allow_signer and allow_signer(subject)):
            raise UntrustedSigner(subject)
        _report(progress, "Waiting for you to approve the installation in Windows…")
        code = run_elevated(exe, INSTALL_ARGS)
        _report(progress, "VB-CABLE installer finished.", 1.0)
        return code
    finally:
        if keep_dir is None:
            shutil.rmtree(work, ignore_errors=True)


def check_download(progress: Progress | None = None, keep_dir: str | None = None) -> dict:
    """Download and verify the pack without installing (diagnostics and CI)."""
    work = keep_dir or tempfile.mkdtemp(prefix="micrelay-vbcable-")
    os.makedirs(work, exist_ok=True)
    try:
        zip_path = download_pack(work, progress)
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
        exe = extract(zip_path, os.path.join(work, "pack"))
        status, subject = signature(exe) if supported() else ("Unchecked", "")
        return {"zip": zip_path, "bytes": os.path.getsize(zip_path), "files": names, "installer": exe,
                "signature": status, "signer": subject, "trusted": is_trusted_signer(subject)}
    finally:
        if keep_dir is None:
            shutil.rmtree(work, ignore_errors=True)
