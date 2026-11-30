"""Tkinter window for the MicRelay PC client."""
from __future__ import annotations

import logging
import os
import sys
import threading
import tkinter as tk
import webbrowser
from logging.handlers import RotatingFileHandler
from tkinter import filedialog, messagebox, ttk

from . import __version__
from . import config as cfgmod
from . import vbcable
from .audio_out import is_cable_name
from .protocol import DEFAULT_PORT

log = logging.getLogger(__name__)

VB_CABLE_URL = "https://vb-audio.com/Cable/"

STATUS_COLORS = {
    "idle": "#6b7280",
    "connecting": "#2563eb",
    "streaming": "#16a34a",
    "warning": "#c2410c",
    "error": "#dc2626",
}
MUTED_TEXT = "#6b7280"


def _enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _setup_logging() -> None:
    try:
        os.makedirs(cfgmod.config_dir(), exist_ok=True)
        handler = RotatingFileHandler(os.path.join(cfgmod.config_dir(), "micrelay.log"),
                                      maxBytes=256_000, backupCount=1, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logging.basicConfig(level=logging.INFO, handlers=[handler])
    except OSError:
        logging.basicConfig(level=logging.WARNING)


class MainWindow:
    def __init__(self, root: tk.Tk, ctl):
        self.root = root
        self.ctl = ctl
        self._phones = []
        self._phone_keys = None
        self._meter_db = -100.0
        self._ticks = 0
        self._buffer_job = None
        self._install_thread: threading.Thread | None = None
        self._install_progress: str | None = None
        self._install_result: tuple | None = None
        self._default_before: str | None = None
        self.scale = max(1.0, root.winfo_fpixels("1i") / 96.0)

        root.title("MicRelay")
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.report_callback_exception = self._report_exception
        try:
            from .icon import ICON_PNG_BASE64
            self._icon = tk.PhotoImage(data=ICON_PNG_BASE64)
            root.iconphoto(True, self._icon)
        except Exception:
            pass

        style = ttk.Style(root)
        for theme in ("vista", "clam"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break
        style.configure("Title.TLabel", font=("Segoe UI", 15, "bold"))
        style.configure("Muted.TLabel", foreground=MUTED_TEXT)
        style.configure("Status.TLabel", font=("Segoe UI", 10, "bold"))
        style.configure("Link.TLabel", foreground="#2563eb", font=("Segoe UI", 9, "underline"))
        self.bg = style.lookup("TFrame", "background") or root.cget("background")

        p = self.px
        outer = ttk.Frame(root, padding=p(16))
        outer.grid(row=0, column=0, sticky="nsew")
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)
        outer.columnconfigure(0, weight=1)

        ttk.Label(outer, text="MicRelay", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(outer, text="Use your Android phone as a microphone for this PC", style="Muted.TLabel") \
            .grid(row=1, column=0, sticky="w", pady=(0, p(10)))

        # ---- Phone ----------------------------------------------------------------
        phone = ttk.LabelFrame(outer, text=" Phone ", padding=p(10))
        phone.grid(row=2, column=0, sticky="ew")
        phone.columnconfigure(1, weight=1)
        self.phone_list = tk.Listbox(phone, height=4, activestyle="none", exportselection=False,
                                     relief="solid", borderwidth=1, highlightthickness=0)
        self.phone_list.grid(row=0, column=0, columnspan=4, sticky="ew")
        self.phone_list.bind("<<ListboxSelect>>", self._on_phone_selected)
        self.phone_list.bind("<Double-Button-1>", lambda _e: self._connect())
        self.phone_hint = ttk.Label(phone, style="Muted.TLabel",
                                    text="Searching… start MicRelay on the phone (same Wi-Fi as this PC).")
        self.phone_hint.grid(row=1, column=0, columnspan=4, sticky="w", pady=(p(4), p(8)))
        ttk.Label(phone, text="Address").grid(row=2, column=0, sticky="w")
        self.host_var = tk.StringVar(value=ctl.cfg.get("host", ""))
        self.host_entry = ttk.Entry(phone, textvariable=self.host_var)
        self.host_entry.grid(row=2, column=1, sticky="ew", padx=(p(8), p(12)))
        ttk.Label(phone, text="Pairing code").grid(row=2, column=2, sticky="w")
        self.code_var = tk.StringVar(value=ctl.cfg.get("last_code", ""))
        self.code_entry = ttk.Entry(phone, textvariable=self.code_var, width=10)
        self.code_entry.grid(row=2, column=3, sticky="w", padx=(p(8), 0))
        self.host_entry.bind("<Return>", lambda _e: self._connect())
        self.code_entry.bind("<Return>", lambda _e: self._connect())

        # ---- Output ---------------------------------------------------------------
        out = ttk.LabelFrame(outer, text=" Send audio to ", padding=p(10))
        out.grid(row=3, column=0, sticky="ew", pady=(p(10), 0))
        out.columnconfigure(0, weight=1)
        self.device_var = tk.StringVar()
        self.device_box = ttk.Combobox(out, textvariable=self.device_var, state="readonly")
        self.device_box.grid(row=0, column=0, sticky="ew")
        self.device_box.bind("<<ComboboxSelected>>", self._on_device_selected)
        ttk.Button(out, text="Refresh", command=lambda: self._refresh_devices(rescan=True)) \
            .grid(row=0, column=1, padx=(p(8), 0))
        self.device_hint = ttk.Label(out, style="Muted.TLabel", wraplength=p(470), justify="left")
        self.device_hint.grid(row=1, column=0, columnspan=2, sticky="w", pady=(p(6), 0))
        # Shown only while VB-CABLE is missing
        self.cable_row = ttk.Frame(out)
        self.install_btn = ttk.Button(self.cable_row, text="Install VB-CABLE", command=self._offer_vbcable)
        if vbcable.supported():
            self.install_btn.grid(row=0, column=0, sticky="w")
        about = ttk.Label(self.cable_row, text="About VB-CABLE (free, by VB-Audio) →", style="Link.TLabel",
                          cursor="hand2")
        about.grid(row=0, column=1, sticky="w", padx=(p(12), 0))
        about.bind("<Button-1>", lambda _e: webbrowser.open(VB_CABLE_URL))

        # ---- Sound ----------------------------------------------------------------
        snd = ttk.LabelFrame(outer, text=" Sound ", padding=p(10))
        snd.grid(row=4, column=0, sticky="ew", pady=(p(10), 0))
        snd.columnconfigure(1, weight=1)
        ttk.Label(snd, text="Latency buffer").grid(row=0, column=0, sticky="w")
        self.buffer_var = tk.DoubleVar(value=ctl.cfg["buffer_ms"])
        ttk.Scale(snd, from_=20, to=300, variable=self.buffer_var, command=self._on_buffer) \
            .grid(row=0, column=1, sticky="ew", padx=p(8))
        self.buffer_label = ttk.Label(snd, width=9, anchor="e")
        self.buffer_label.grid(row=0, column=2, sticky="e")
        ttk.Label(snd, text="Gain").grid(row=1, column=0, sticky="w", pady=(p(6), 0))
        self.gain_var = tk.DoubleVar(value=ctl.cfg["gain_db"])
        ttk.Scale(snd, from_=-12, to=30, variable=self.gain_var, command=self._on_gain) \
            .grid(row=1, column=1, sticky="ew", padx=p(8), pady=(p(6), 0))
        self.gain_label = ttk.Label(snd, width=9, anchor="e")
        self.gain_label.grid(row=1, column=2, sticky="e", pady=(p(6), 0))
        ttk.Label(snd, text="Level").grid(row=2, column=0, sticky="w", pady=(p(8), 0))
        self.meter = tk.Canvas(snd, height=p(12), highlightthickness=0, background="#e5e7eb")
        self.meter.grid(row=2, column=1, sticky="ew", padx=p(8), pady=(p(8), 0))
        self.mute_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(snd, text="Mute", variable=self.mute_var, command=self._on_mute) \
            .grid(row=2, column=2, sticky="e", pady=(p(8), 0))
        self._on_buffer()
        self._on_gain()

        # ---- Connect --------------------------------------------------------------
        row = ttk.Frame(outer)
        row.grid(row=5, column=0, sticky="ew", pady=(p(14), 0))
        row.columnconfigure(1, weight=1)
        self.connect_btn = ttk.Button(row, text="Connect", width=14, command=self._toggle_connect)
        self.connect_btn.grid(row=0, column=0, sticky="w")
        self.auto_var = tk.BooleanVar(value=bool(ctl.cfg.get("auto_connect")))
        ttk.Checkbutton(row, text="Connect automatically when MicRelay starts",
                        variable=self.auto_var, command=self._on_auto) \
            .grid(row=0, column=1, sticky="w", padx=(p(12), 0))

        # ---- Status ---------------------------------------------------------------
        st = ttk.Frame(outer)
        st.grid(row=6, column=0, sticky="ew", pady=(p(12), 0))
        st.columnconfigure(1, weight=1)
        d = p(10)
        self.dot = tk.Canvas(st, width=d, height=d, highlightthickness=0, background=self.bg)
        self.dot.grid(row=0, column=0, sticky="w")
        self._dot_id = self.dot.create_oval(1, 1, d - 1, d - 1, fill=STATUS_COLORS["idle"], outline="")
        self.status_label = ttk.Label(st, style="Status.TLabel")
        self.status_label.grid(row=0, column=1, sticky="w", padx=(p(6), 0))
        self.detail_label = ttk.Label(st, style="Muted.TLabel", wraplength=p(490), justify="left")
        self.detail_label.grid(row=1, column=0, columnspan=2, sticky="w", pady=(p(2), 0))
        ttk.Label(st, text=f"v{__version__}", style="Muted.TLabel").grid(row=0, column=2, sticky="e")

        root.update_idletasks()
        root.minsize(max(p(540), root.winfo_reqwidth()), root.winfo_reqheight())

    # -- helpers ------------------------------------------------------------------------

    def px(self, value: float) -> int:
        return int(round(value * self.scale))

    def start(self) -> None:
        self._refresh_devices()
        if self.ctl.auto_connect():
            self.code_var.set(self.ctl.cfg.get("last_code", ""))
        if (vbcable.supported() and self.ctl.cable_device() is None
                and not self.ctl.cfg.get("vbcable_offered")):
            # First start without VB-CABLE: offer to install it (once; the button stays)
            self.root.after(700, lambda: self._offer_vbcable(first_run=True))
        self._tick()

    def _report_exception(self, exc_type, exc, tb) -> None:
        log.error("UI error", exc_info=(exc_type, exc, tb))
        messagebox.showerror("MicRelay", f"Something went wrong:\n\n{exc}")

    # -- periodic refresh ----------------------------------------------------------------

    def _tick(self) -> None:
        try:
            self.ctl.tick()
            self._update_status()
            self._update_meter()
            if self._ticks % 5 == 0:
                self._update_phone_list()
            self._ticks += 1
            self._poll_vbcable_install()
        except Exception:
            log.exception("UI refresh failed")
        finally:
            self.root.after(100, self._tick)

    def _update_status(self) -> None:
        st = self.ctl.status()
        color = STATUS_COLORS.get(st.kind, MUTED_TEXT)
        self.dot.itemconfigure(self._dot_id, fill=color)
        self.status_label.configure(text=st.text, foreground=color)
        self.detail_label.configure(text=st.detail)
        active = self.ctl.client.active
        self.connect_btn.configure(text="Disconnect" if active else "Connect")
        entry_state = "disabled" if active else "normal"
        self.host_entry.configure(state=entry_state)
        self.code_entry.configure(state=entry_state)
        if active and self.host_var.get() != self.ctl.cfg.get("host", ""):
            self.host_var.set(self.ctl.cfg.get("host", ""))

    def _update_meter(self) -> None:
        db = self.ctl.level_db()
        self._meter_db = max(db, self._meter_db - 1.5)
        w, h = self.meter.winfo_width(), self.meter.winfo_height()
        frac = max(0.0, min(1.0, (self._meter_db + 60.0) / 60.0))
        self.meter.delete("bar")
        if frac > 0 and w > 1:
            color = "#16a34a" if self._meter_db < -6 else ("#f59e0b" if self._meter_db < -1 else "#dc2626")
            self.meter.create_rectangle(0, 0, int(w * frac), h, fill=color, width=0, tags="bar")

    def _update_phone_list(self) -> None:
        phones = self.ctl.phones()
        current = self.ctl.client.device_id if self.ctl.client.active else None
        keys = tuple((ph.device_id, ph.ip, ph.name, ph.busy, ph.device_id == current) for ph in phones)
        if keys == self._phone_keys:
            return
        selected = self._selected_phone()
        selected_id = selected.device_id if selected else None
        self._phone_keys, self._phones = keys, phones
        self.phone_list.delete(0, "end")
        for ph in phones:
            label = f"  {ph.name}    {ph.ip}"
            if ph.device_id == current:
                label += "    (connected)"
            elif ph.busy:
                label += "    (streaming to another PC)"
            self.phone_list.insert("end", label)
        for i, ph in enumerate(phones):
            if ph.device_id == selected_id:
                self.phone_list.selection_set(i)
        self.phone_hint.configure(
            text="Double-click a phone to connect." if phones
            else "Searching… start MicRelay on the phone (same Wi-Fi as this PC).")

    # -- phone selection & connection --------------------------------------------------------

    def _selected_phone(self):
        sel = self.phone_list.curselection()
        if not sel or sel[0] >= len(self._phones):
            return None
        return self._phones[sel[0]]

    def _on_phone_selected(self, _event=None) -> None:
        ph = self._selected_phone()
        if ph is None or self.ctl.client.active:
            return
        self.host_var.set(ph.ip if ph.port == DEFAULT_PORT else f"{ph.ip}:{ph.port}")
        code = self.ctl.code_for(ph.device_id)
        if code:
            self.code_var.set(code)

    def _toggle_connect(self) -> None:
        if self.ctl.client.active:
            self.ctl.disconnect()
        else:
            self._connect()
        self._update_status()

    def _connect(self) -> None:
        if self.ctl.client.active:
            return
        ph = self._selected_phone()
        host_text = self.host_var.get()
        device_id = ph.device_id if ph and host_text.split(":")[0].strip() == ph.ip else None
        try:
            self.ctl.connect(host_text, self.code_var.get(), self._selected_device(), device_id=device_id)
        except ValueError as exc:
            messagebox.showwarning("MicRelay", str(exc))
        except Exception as exc:
            log.exception("connect failed")
            messagebox.showerror("MicRelay", str(exc))

    # -- output device -----------------------------------------------------------------------

    def _refresh_devices(self, rescan: bool = False) -> None:
        try:
            if rescan:                      # ask Windows again, e.g. after installing a driver
                self.ctl.rescan_audio()
                devices = self.ctl.devices
            else:
                devices = self.ctl.refresh_devices()
        except Exception as exc:
            log.exception("listing devices failed")
            devices = []
            messagebox.showerror("MicRelay", f"Can't list audio devices:\n\n{exc}")
        self.device_box["values"] = [d.label for d in devices]
        preferred = self.ctl.preferred_device()
        self.device_var.set(preferred.label if preferred else "")
        self._update_device_hint()

    def _selected_device(self):
        label = self.device_var.get()
        for d in self.ctl.devices:
            if d.label == label:
                return d
        return None

    def _on_device_selected(self, _event=None) -> None:
        dev = self._selected_device()
        if dev is not None:
            try:
                self.ctl.switch_output(dev)
            except Exception as exc:
                messagebox.showerror("MicRelay", str(exc))
        self._update_device_hint()

    def _update_device_hint(self) -> None:
        dev = self._selected_device()
        missing = self.ctl.cable_device() is None
        if missing:
            self.cable_row.grid(row=2, column=0, columnspan=2, sticky="w", pady=(self.px(6), 0))
        else:
            self.cable_row.grid_remove()
        if self._install_thread is not None and self._install_progress:
            text = self._install_progress
        elif missing:
            text = ("VB-CABLE isn't installed yet. MicRelay needs this free virtual audio driver to show up "
                    "as a microphone in Windows."
                    + (" Click “Install VB-CABLE” below." if vbcable.supported() else "")
                    + " Until then you can pick your speakers to test the phone's audio.")
        elif dev is not None and dev.is_virtual_cable:
            text = ("In Discord, Zoom, OBS, games or Windows sound settings, choose "
                    "“CABLE Output (VB-Audio Virtual Cable)” as the microphone.")
        else:
            text = "Audio will play on this device. Pick “CABLE Input” to use the phone as a microphone."
        self.device_hint.configure(text=text)

    # -- VB-CABLE installation -------------------------------------------------------------------

    def _offer_vbcable(self, first_run: bool = False) -> None:
        if first_run:
            self.ctl.cfg["vbcable_offered"] = True
            self.ctl.save()
            if self.ctl.cable_device() is not None:
                return
        if self._install_thread is not None:
            return
        if not vbcable.supported():
            webbrowser.open(VB_CABLE_URL)
            return
        if messagebox.askyesno(
                "Install VB-CABLE",
                "MicRelay needs VB-CABLE, a free virtual audio driver by VB-Audio Software, to show up "
                "as a microphone in Windows.\n\n"
                "MicRelay will download it from vb-audio.com and install it. Windows will then ask for "
                "administrator permission and whether to install the driver: answer Yes and Install.\n\n"
                "VB-CABLE is donationware. If it's useful to you, you can support its author at "
                "vb-audio.com.\n\nInstall VB-CABLE now?"):
            self._start_vbcable_install()

    def _start_vbcable_install(self, zip_path: str | None = None, allowed_signer: str | None = None) -> None:
        self._install_progress = "Starting the VB-CABLE installation…"
        self._install_result = None
        self._default_before = self.ctl.default_output_name()
        self.install_btn.configure(state="disabled", text="Installing…")

        def progress(message: str, _fraction) -> None:
            self._install_progress = message

        def work() -> None:
            try:
                allow = (lambda subject: subject == allowed_signer) if allowed_signer else None
                self._install_result = ("ok", vbcable.install(progress, zip_path=zip_path, allow_signer=allow))
            except vbcable.Cancelled as exc:
                self._install_result = ("cancelled", str(exc))
            except vbcable.UntrustedSigner as exc:
                self._install_result = ("untrusted", exc.subject, zip_path)
            except vbcable.DownloadError as exc:
                self._install_result = ("download", str(exc))
            except vbcable.InstallError as exc:
                self._install_result = ("error", str(exc))
            except Exception as exc:
                log.exception("VB-CABLE installation crashed")
                self._install_result = ("error", f"Unexpected error: {exc}")

        self._install_thread = threading.Thread(target=work, name="MicRelay-vbcable", daemon=True)
        self._install_thread.start()
        self._update_device_hint()

    def _poll_vbcable_install(self) -> None:
        thread = self._install_thread
        if thread is None:
            return
        if thread.is_alive() or self._install_result is None:
            if self._install_progress:
                self.device_hint.configure(text=self._install_progress)
            return
        result, self._install_thread = self._install_result, None
        self.install_btn.configure(state="normal", text="Install VB-CABLE")
        kind = result[0]
        if kind == "ok":
            found = False
            try:
                found = self.ctl.rescan_audio(prefer_cable=True)
            except Exception:
                log.exception("re-reading audio devices failed")
            self._refresh_devices()
            if found:
                messagebox.showinfo(
                    "MicRelay", "VB-CABLE is installed.\n\nMicRelay now sends the phone's audio to "
                    "“CABLE Input”. In Discord, Zoom, OBS or Windows sound settings, choose "
                    "“CABLE Output (VB-Audio Virtual Cable)” as the microphone.")
                now_default = self.ctl.default_output_name()
                before = getattr(self, "_default_before", None)
                if now_default and is_cable_name(now_default) and not (before and is_cable_name(before)):
                    # Windows sometimes makes the new cable the default playback device,
                    # which silences the speakers for everything else.
                    if messagebox.askyesno(
                            "MicRelay", "Windows has made VB-CABLE your default playback device, so your "
                            "PC's other sounds now go into the cable instead of your speakers.\n\n"
                            "Open Sound settings to choose your speakers again?"):
                        try:
                            os.startfile("ms-settings:sound")
                        except (OSError, AttributeError):
                            webbrowser.open("ms-settings:sound")
            else:
                messagebox.showinfo(
                    "MicRelay", "The VB-CABLE installer has finished, but Windows hasn't shown the new "
                    "audio devices yet.\n\nRestart your PC, then open MicRelay again.")
        elif kind == "untrusted":
            if messagebox.askyesno(
                    "MicRelay", "The VB-CABLE installer has a valid digital signature, but from an unexpected "
                    f"publisher:\n\n{result[1]}\n\nRun it anyway?"):
                self._start_vbcable_install(zip_path=result[2], allowed_signer=result[1])
                return
        elif kind == "download":
            choice = messagebox.askyesnocancel(
                "MicRelay", f"{result[1]}\n\nYou can download VB-CABLE yourself, and MicRelay will install "
                "it from the zip file.\n\nYes: choose a VB-CABLE zip you've already downloaded\n"
                "No: open vb-audio.com to download it")
            if choice is True:
                path = filedialog.askopenfilename(
                    title="Choose the VB-CABLE driver pack (VBCABLE_Driver_Pack….zip)",
                    filetypes=[("VB-CABLE driver pack", "*.zip"), ("All files", "*.*")])
                if path:
                    self._start_vbcable_install(zip_path=path)
                    return
            elif choice is False:
                webbrowser.open(VB_CABLE_URL)
        elif kind == "error":
            messagebox.showerror("MicRelay", f"VB-CABLE couldn't be installed.\n\n{result[1]}")
        self._update_device_hint()

    # -- sound controls ------------------------------------------------------------------------

    def _on_buffer(self, _value=None) -> None:
        ms = int(round(self.buffer_var.get()))
        self.buffer_label.configure(text=f"{ms} ms")
        if self._buffer_job is not None:
            self.root.after_cancel(self._buffer_job)
        # apply once the slider stops moving, so dragging doesn't cause a string of glitches
        self._buffer_job = self.root.after(300, lambda: self.ctl.set_buffer_ms(ms))

    def _on_gain(self, _value=None) -> None:
        db = round(self.gain_var.get())
        self.gain_label.configure(text=f"{db:+d} dB")
        self.ctl.set_gain_db(db)

    def _on_mute(self) -> None:
        self.ctl.set_muted(bool(self.mute_var.get()))

    def _on_auto(self) -> None:
        self.ctl.cfg["auto_connect"] = bool(self.auto_var.get())
        self.ctl.save()

    def _on_close(self) -> None:
        try:
            self.ctl.cfg["auto_connect"] = bool(self.auto_var.get())
            self.ctl.shutdown()
        except Exception:
            log.exception("shutdown failed")
        self.root.destroy()


def main() -> int:
    _setup_logging()
    _enable_dpi_awareness()
    root = tk.Tk()
    root.withdraw()
    try:
        import numpy  # noqa: F401
        import sounddevice  # noqa: F401
    except Exception as exc:
        messagebox.showerror(
            "MicRelay",
            f"A required component is missing or broken:\n\n{exc}\n\n"
            "Install the requirements with:\n    pip install -r requirements.txt")
        root.destroy()
        return 1

    from .app import Controller

    ctl = Controller()
    win = MainWindow(root, ctl)
    root.deiconify()
    ctl.start()
    win.start()
    root.mainloop()
    return 0
