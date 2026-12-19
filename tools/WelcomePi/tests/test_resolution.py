"""Exercise host-only display management without a Pi or access to real boot files."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from pi0 import configure_boot as boot, resolution as hdmi


EDID = """Detailed Timing Descriptors:
    DTD 1: 3840x2160 30.000 Hz
Preferred Video Timing if only Block 0 is parsed:
    DTD 1: 1920x1080 60.000 Hz

Native Video Resolutions:
  1920x1080
  720x480i
"""


class Resolution(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.env = self.root / "welcomepi.env"
        self.env.write_text("WELCOMEPI_HDMI_PORT=auto\n")
        self.cmd = self.root / "cmdline.txt"
        self.cmd.write_text('rootwait console=serial0,115200 consoleblank=42 test="keep  this" video=DSI-1:800x480\n')
        self.config = self.root / "config.txt"
        self.config.write_text("# existing firmware\n")
        self.backup = self.root / "cmdline.txt.welcomepi-backup"
        self.enterContext(patch.multiple(hdmi, ENV=self.env, DRM=self.root, FIRMWARE=self.root,
                                         LOCK=self.root / "setup.lock"))
        self.decode = self.enterContext(patch.object(subprocess, "run", return_value=Mock(stdout=EDID)))
        self.kms = Mock()
        self.enterContext(patch.dict(sys.modules, pykms=self.kms))
        self.kms.Card.return_value.connectors = []
        self.out = self.enterContext(redirect_stdout(StringIO()))
        self.err = self.enterContext(redirect_stderr(StringIO()))

    def connect(self, port, active=(1280, 720)):
        name = hdmi.PORTS[port]
        path = self.root / ("card2-" + name)
        path.mkdir()
        (path / "status").write_text("connected\n")
        connector = Mock(fullname=name)
        if active:
            connector.get_current_crtc.return_value.mode = Mock(hdisplay=active[0], vdisplay=active[1])
        else:
            connector.get_current_crtc.return_value = None
        self.kms.Card.return_value.connectors.append(connector)
        return path

    def test_default_report_is_read_only_and_only_shows_a_different_active_mode(self):
        self.connect("1", (1920, 1080))
        path = self.connect("0")
        before = self.cmd.read_bytes()
        with patch.object(boot, "detect_board", return_value="pi4"):
            self.assertEqual(hdmi.main([]), 0)
        self.assertEqual(self.out.getvalue().splitlines(), [
            "HDMI0 (HDMI-A-1)", "Native resolution: 1920x1080", "Current resolution: 1280x720"])
        self.kms.Card.assert_called_once_with("/dev/dri/card2")
        self.assertEqual(self.decode.call_args.args[0], ["/usr/bin/edid-decode", "-n", "-p", str(path / "edid")])
        self.out.truncate(0)
        self.out.seek(0)
        self.env.write_text('OTHER=unrelated\nWELCOMEPI_HDMI_PORT=0\n WELCOMEPI_HDMI_PORT = "1"\n')
        self.assertEqual(hdmi.run("pi4"), 0)
        self.assertEqual(self.out.getvalue().splitlines(), ["HDMI1 (HDMI-A-2)", "Native resolution: 1920x1080"])
        self.assertEqual(self.cmd.read_bytes(), before)
        self.assertFalse(self.backup.exists())
        self.assertFalse(hdmi.LOCK.exists())

    def test_missing_environment_requires_one_connected_display_or_override(self):
        self.env.unlink()
        self.assertEqual(hdmi.run("pi4"), 1)
        self.connect("1")
        self.assertEqual(hdmi.run("pi4"), 0)
        self.assertIn("Cannot read", self.err.getvalue())
        self.assertIn("HDMI1", self.out.getvalue())
        self.connect("0")
        self.assertEqual(hdmi.run("pi4", "native"), 1)
        self.assertIn("--hdmi-port", self.err.getvalue())
        self.assertFalse(self.backup.exists())
        self.assertEqual(hdmi.run("pi4", override="0"), 0)
        self.assertIn("HDMI0", self.out.getvalue())

    def test_fixed_disconnected_socket_never_uses_the_other_monitor(self):
        self.connect("1")
        self.env.write_text("WELCOMEPI_HDMI_PORT=0\n")
        self.assertEqual(hdmi.run("pi5"), 1)
        self.decode.assert_not_called()
        self.assertIn("No connected monitor", self.err.getvalue())
        self.assertEqual(hdmi.run("pi5", override="1"), 0)
        self.assertEqual(self.env.read_text(), "WELCOMEPI_HDMI_PORT=0\n")

    def test_bad_port_is_redacted_and_setup_still_configures_uart(self):
        self.env.write_text("TOKEN=secret\nWELCOMEPI_HDMI_PORT=$(secret)\n")
        self.connect("0")
        self.assertEqual(hdmi.run("pi5", "preferred", install=True), 0)
        self.assertIn("HDMI boot setting left unchanged", self.err.getvalue())
        self.assertNotIn("secret", self.err.getvalue() + self.out.getvalue())
        self.assertIn("dtoverlay=uart0-pi5", self.config.read_text())
        self.decode.assert_not_called()
        self.assertEqual(hdmi.run("pi0w", "preferred", override="1"), 1)

    def test_missing_native_falls_back_only_to_identifiable_preferred_timing(self):
        self.connect("0")
        self.decode.return_value.stdout = EDID.split("Native Video")[0] + "No Native Video Resolution was defined.\n"
        self.assertEqual(hdmi.run("pi4"), 0)
        self.assertIn("EDID preferred resolution: 1920x1080", self.out.getvalue())
        self.assertIn("No unique native", self.err.getvalue())
        with self.assertRaises(ValueError):
            hdmi.parse_edid("Native Video Resolutions if Block 0 and CTA-861 Blocks are parsed:\n"
                            "  1280x720\n  1920x1080\n")
        with self.assertRaises(ValueError):
            hdmi.parse_edid("Established Timings:\n  VIC 1: 3840x2160\n")

    def test_no_edid_or_active_crtc_does_not_block_installation_on_known_port(self):
        self.connect("0", None)
        self.decode.side_effect = subprocess.TimeoutExpired("edid-decode", 5)
        self.assertEqual(hdmi.run("pi0w"), 1)
        self.assertEqual(hdmi.run("pi0w", "preferred", install=True), 0)
        self.assertIn("video=HDMI-A-1:1280x720@60", self.cmd.read_text())
        self.assertIn("EDID", self.err.getvalue())
        self.assertIn("active HDMI mode", self.err.getvalue())
        self.assertNotIn("Current resolution", self.out.getvalue())

    def test_headless_zero_and_fixed_port_apply_policy_but_dual_auto_skips(self):
        self.assertEqual(hdmi.run("pi0w", "preferred", install=True), 0)
        self.assertIn("video=HDMI-A-1:1280x720@60", self.cmd.read_text())
        self.assertIn("No connected monitor", self.err.getvalue())
        self.assertEqual(hdmi.run("pi5", "preferred", install=True), 0)
        self.assertIn("video=HDMI-A-1:1280x720@60", self.cmd.read_text())
        self.env.write_text("WELCOMEPI_HDMI_PORT=0\n")
        self.assertEqual(hdmi.run("pi5", "preferred", install=True), 0)
        self.assertNotIn("video=HDMI-A-1:", self.cmd.read_text())

    def test_zero_mode_change_warns_until_reboot_and_reset_restores_kms_only(self):
        self.connect("0", (1920, 1080))
        original, firmware = self.cmd.read_bytes(), self.config.read_bytes()
        for _ in range(2):
            self.assertEqual(hdmi.run("pi0w", "preferred"), 0)
            self.assertEqual(self.cmd.read_text().count("video=HDMI-A-1:1280x720@60"), 1)
        self.assertEqual(self.err.getvalue().count("reboot is required"), 2)
        self.assertEqual(hdmi.run("pi0w", "native"), 0)
        self.assertEqual(self.err.getvalue().count("reboot is required"), 2)
        self.assertEqual(self.cmd.read_bytes(), original)
        self.assertEqual(self.backup.read_bytes(), original)
        self.assertEqual(self.config.read_bytes(), firmware)
        self.assertFalse((self.root / "config.txt.welcomepi-backup").exists())

    def test_dual_hdmi_install_and_manual_native_only_remove_selected_resolution(self):
        self.connect("0")
        self.connect("1")
        self.env.write_text("WELCOMEPI_HDMI_PORT='1'\n")
        for board, install in (("pi4", False), ("pi5", True)):
            with self.subTest(board=board):
                self.cmd.write_text('rootwait video=HDMI-A-1:1280x720@60,rotate=90 test="keep  this" '
                                    'video=HDMI-A-2:1280x720@60 video=HDMI-A-2:800x600\n')
                self.assertEqual(hdmi.run(board, "preferred", install=install), 0)
                self.assertNotIn("video=HDMI-A-2:", self.cmd.read_text())
                self.assertIn('video=HDMI-A-1:1280x720@60,rotate=90 test="keep  this"', self.cmd.read_text())
        self.assertEqual(self.err.getvalue().count("reboot is required"), 2)

    def test_rotation_is_retained_when_forcing_and_prevents_unsafe_removal(self):
        self.connect("0")
        self.cmd.write_text("rootwait video=HDMI-A-1:800x600@60,rotate=90\n")
        self.assertEqual(hdmi.run("pi0w", "preferred"), 0)
        self.assertEqual(self.cmd.read_text(), "rootwait video=HDMI-A-1:1280x720@60,rotate=90\n")
        self.assertNotIn("reboot", self.err.getvalue())
        self.assertEqual(hdmi.run("pi0w", "native"), 1)
        self.assertEqual(hdmi.run("pi4", "preferred", install=True), 0)
        self.assertIn("video=HDMI-A-1:1280x720@60,rotate=90", self.cmd.read_text())
        self.assertIn("consoleblank=0", self.cmd.read_text())
        self.assertIn("WELCOMEPI_ROTATION", self.err.getvalue())

    def test_invalid_boot_and_write_errors_are_fatal(self):
        self.cmd.write_text('rootwait test="unfinished\n')
        before = self.config.read_bytes()
        with self.assertRaises(ValueError):
            hdmi.run("pi0w", "preferred", install=True)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertFalse(self.backup.exists())
        self.cmd.write_text("rootwait\n")
        with patch.object(boot, "write_atomic", side_effect=OSError("read-only")):
            with self.assertRaises(OSError):
                hdmi.run("pi0w", "preferred", install=True)

    def test_cli_requires_root_and_exclusive_action_and_takes_setup_lock(self):
        self.connect("0")
        with patch.object(boot, "detect_board", return_value="pi0w"), \
                patch.object(hdmi.os, "geteuid", return_value=1000, create=True) as uid:
            with self.assertRaises(SystemExit) as failure:
                hdmi.main(["--use-welcomepi-preferred"])
            self.assertEqual(failure.exception.code, 1)
            with self.assertRaises(SystemExit) as failure:
                hdmi.main(["--use-welcomepi-preferred", "--reset-to-native"])
            self.assertEqual(failure.exception.code, 2)
            self.assertFalse(self.backup.exists())
            uid.return_value = 0
            lock = Mock()
            with patch.dict(sys.modules, fcntl=lock):
                self.assertEqual(hdmi.main(["--hdmi-port", "0", "--use-welcomepi-preferred"]), 0)
            lock.flock.assert_called_once()
            self.assertTrue(hdmi.LOCK.is_file())
