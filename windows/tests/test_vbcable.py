"""VB-CABLE installer logic: finding, downloading and unpacking the official pack,
picking the right setup program, signature checks and the order of steps.
Windows-only steps (signature check, elevation) are replaced with stand-ins."""
import functools
import http.server
import io
import os
import tempfile
import threading
import unittest
import zipfile
from unittest import mock

import helpers  # noqa: F401  (import paths, fake sounddevice)
import sounddevice as fake_sd
from micrelay_pc import vbcable
from micrelay_pc.app import Controller
from micrelay_pc.config import DEFAULTS

PAGE = """<a href="https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack46.zip">new</a>
<a href="https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack43.zip">old</a>
<a href="VBCABLE_A_B_Driver_Pack45.zip">A+B</a> <a href="VBCable_MACDriver_Pack108.zip">mac</a>"""


def make_pack(path, names=("VBCABLE_Setup.exe", "VBCABLE_Setup_x64.exe", "vbMmeCable64_win10.inf",
                           "vbaudio_cable64_win10.sys", "vbaudio_cable64_win10.cat")):
    with zipfile.ZipFile(path, "w") as zf:
        for name in names:
            zf.writestr(name, b"MZ fake " + name.encode())
    return path


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class PackServer:
    """Serves a directory over HTTP on localhost, standing in for download.vb-audio.com."""

    def __init__(self, directory):
        handler = functools.partial(QuietHandler, directory=directory)
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}/"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class PackSelectionTest(unittest.TestCase):
    def test_urls_newest_first_without_other_products(self):
        urls = vbcable.pack_urls(PAGE)
        names = [u.rsplit("/", 1)[-1] for u in urls]
        self.assertEqual(names, ["VBCABLE_Driver_Pack46.zip", "VBCABLE_Driver_Pack45.zip", "VBCABLE_Driver_Pack43.zip"])
        self.assertTrue(all(u.startswith("https://download.vb-audio.com/Download_CABLE/") for u in urls))

    def test_urls_when_page_unreachable(self):
        self.assertEqual(len(vbcable.pack_urls(None)), len(vbcable.FALLBACK_PACKS))

    def test_choose_installer_per_architecture(self):
        names = ["Pack46/VBCABLE_Setup.exe", "Pack46/VBCABLE_Setup_x64.exe", "Pack46/VBCABLE_Setup_ARM64.exe",
                 "Pack46/readme.txt"]
        self.assertEqual(vbcable.choose_installer(names, "x64"), "Pack46/VBCABLE_Setup_x64.exe")
        self.assertEqual(vbcable.choose_installer(names, "x86"), "Pack46/VBCABLE_Setup.exe")
        self.assertEqual(vbcable.choose_installer(names, "arm64"), "Pack46/VBCABLE_Setup_ARM64.exe")
        with self.assertRaises(vbcable.InstallError):   # an x64 driver can't run on ARM64
            vbcable.choose_installer(names[:2], "arm64")
        # Pack46's real layout: no ARM64 setup, but the x64 setup ships an ARM64 driver
        pack46 = ["VBCABLE_Setup.exe", "VBCABLE_Setup_x64.exe", "vbaudio_cable64_win10.sys",
                  "vbaudio_cable64arm_win10.sys"]
        self.assertEqual(vbcable.choose_installer(pack46, "arm64"), "VBCABLE_Setup_x64.exe")
        with self.assertRaises(vbcable.InstallError):
            vbcable.choose_installer(["readme.txt"], "x64")

    def test_signer_check(self):
        self.assertTrue(vbcable.is_trusted_signer("CN=Vincent Burel, O=Vincent Burel, C=FR"))
        self.assertTrue(vbcable.is_trusted_signer("CN=VB-Audio Software, C=FR"))
        self.assertFalse(vbcable.is_trusted_signer("CN=Someone Else"))
        self.assertFalse(vbcable.is_trusted_signer(""))


class DownloadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.served = os.path.join(self.tmp.name, "served")
        self.dest = os.path.join(self.tmp.name, "dest")
        os.makedirs(self.served)
        os.makedirs(self.dest)
        self.server = PackServer(self.served)

    def tearDown(self):
        self.server.close()
        self.tmp.cleanup()

    def patch_site(self, page=PAGE):
        return mock.patch.multiple(vbcable, DOWNLOAD_BASE=self.server.base, fetch_page=lambda: page)

    def test_downloads_newest_available_pack(self):
        make_pack(os.path.join(self.served, "VBCABLE_Driver_Pack45.zip"))   # 46 is "missing": 404
        seen = []
        with self.patch_site():
            path = vbcable.download_pack(self.dest, lambda msg, frac: seen.append((msg, frac)))
        self.assertTrue(path.endswith("VBCABLE_Driver_Pack45.zip"))
        self.assertTrue(any(frac == 1.0 for _, frac in seen), seen)

    def test_rejects_non_zip_and_packs_without_installer(self):
        with open(os.path.join(self.served, "VBCABLE_Driver_Pack46.zip"), "wb") as f:
            f.write(b"<html>not found</html>")
        make_pack(os.path.join(self.served, "VBCABLE_Driver_Pack45.zip"), names=("readme.txt",))
        with self.patch_site():
            with self.assertRaises(vbcable.DownloadError) as ctx:
                vbcable.download_pack(self.dest)
        self.assertIn("Pack46", str(ctx.exception))

    def test_extract_blocks_path_traversal(self):
        bad = os.path.join(self.tmp.name, "bad.zip")
        with zipfile.ZipFile(bad, "w") as zf:
            zf.writestr("VBCABLE_Setup_x64.exe", b"MZ")
            zf.writestr("../../evil.exe", b"MZ")
        with self.assertRaises(vbcable.InstallError):
            vbcable.extract(bad, os.path.join(self.tmp.name, "out"))
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "evil.exe")))


class InstallFlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.zip = make_pack(os.path.join(self.tmp.name, "VBCABLE_Driver_Pack46.zip"))
        self.ran = []

    def tearDown(self):
        self.tmp.cleanup()

    def run_install(self, status="Valid", subject="CN=Vincent Burel, O=Vincent Burel, C=FR", **kw):
        def fake_run(exe, args, timeout_s=900):
            self.assertTrue(os.path.isfile(exe), "installer must still exist while it runs")
            self.assertTrue(os.path.isfile(os.path.join(os.path.dirname(exe), "vbaudio_cable64_win10.sys")))
            self.ran.append((os.path.basename(exe), args))
            return 0
        with mock.patch.multiple(vbcable, supported=lambda: True, native_arch=lambda: "x64",
                                 signature=lambda path: (status, subject), run_elevated=fake_run):
            return vbcable.install(zip_path=self.zip, **kw)

    def test_runs_signed_installer_silently(self):
        self.assertEqual(self.run_install(), 0)
        self.assertEqual(self.ran, [("VBCABLE_Setup_x64.exe", "-i -h")])

    def test_refuses_bad_signature(self):
        with self.assertRaises(vbcable.InstallError):
            self.run_install(status="HashMismatch")
        with self.assertRaises(vbcable.InstallError):
            self.run_install(status="NotSigned", subject="")
        self.assertEqual(self.ran, [])

    def test_unexpected_publisher_needs_approval(self):
        with self.assertRaises(vbcable.UntrustedSigner) as ctx:
            self.run_install(subject="CN=Somebody")
        self.assertEqual(ctx.exception.subject, "CN=Somebody")
        self.assertEqual(self.ran, [])
        self.assertEqual(self.run_install(subject="CN=Somebody", allow_signer=lambda s: s == "CN=Somebody"), 0)

    def test_cleans_up_temporary_files(self):
        before = set(os.listdir(tempfile.gettempdir()))
        self.run_install()
        leftovers = {n for n in set(os.listdir(tempfile.gettempdir())) - before if n.startswith("micrelay-vbcable-")}
        self.assertEqual(leftovers, set())

    def test_only_on_windows(self):
        with mock.patch.object(vbcable, "supported", lambda: False):
            with self.assertRaises(vbcable.InstallError):
                vbcable.install(zip_path=self.zip)


class RescanTest(unittest.TestCase):
    """After installing, MicRelay must notice VB-CABLE without being restarted."""

    def tearDown(self):
        fake_sd.cable_installed = True
        fake_sd._initialize()

    def test_cable_appears_after_install(self):
        fake_sd.cable_installed = False
        fake_sd._initialize()
        ctl = Controller(cfg=dict(DEFAULTS, codes={}), save_config=False)
        ctl.refresh_devices()
        self.assertIsNone(ctl.cable_device())
        speakers = ctl.preferred_device()
        ctl.output.start(speakers)                       # e.g. testing on the speakers meanwhile
        try:
            fake_sd.cable_installed = True               # the installer ran
            self.assertTrue(ctl.rescan_audio(prefer_cable=True))
            self.assertTrue(ctl.output.device.is_virtual_cable)
            self.assertTrue(ctl.output.running)
            self.assertEqual(ctl.cfg["output"], "CABLE Input (VB-Audio Virtual Cable)")
        finally:
            ctl.output.stop()

    def test_manual_refresh_keeps_chosen_device(self):
        ctl = Controller(cfg=dict(DEFAULTS, codes={}), save_config=False)
        ctl.refresh_devices()
        speakers = [d for d in ctl.devices if not d.is_virtual_cable][0]
        ctl.output.start(speakers)
        try:
            count = fake_sd.reinit_count
            self.assertTrue(ctl.rescan_audio())
            self.assertEqual(fake_sd.reinit_count, count + 1)
            self.assertEqual(ctl.output.device.name, speakers.name)
        finally:
            ctl.output.stop()


if __name__ == "__main__":
    unittest.main()
