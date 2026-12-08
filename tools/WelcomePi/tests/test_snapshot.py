from contextlib import closing, redirect_stderr
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO, StringIO
from math import ceil
from pathlib import Path
from shutil import which
import ssl
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
import time
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from welcomepi.app import Kiosk
from welcomepi.config import Settings
from welcomepi.inputs import start_mqtt, subscriptions
from welcomepi.logs import kiosk_logging
from welcomepi.mqtt_receipt import MessagePreview
from welcomepi.render import font, snapshot_tile
from welcomepi.snapshot import Snapshot, camera_name, download, load_snapshot, parse
from welcomepi.state import UTC

NOW = datetime(2026, 12, 7, 18, tzinfo=UTC)
ENV = {"MQTT_HOST": "broker", "MLAB_URI": "stub", "LEDGER_URI": "stub"}


class SnapshotIntake(unittest.TestCase):
    def test_settings_and_payload(self):
        for value in ("", "   "):
            settings = Settings.load(dict(ENV, SNAPSHOT_TOPIC=value))
            self.assertFalse(settings.snapshot_topics)
            self.assertEqual(settings.snapshot_max_bytes, 1_048_576)
        for limit in ("0", "-2", "nan", "1.5"):
            with self.assertRaisesRegex(ValueError, "SNAPSHOT_MAX_BYTES"):
                Settings.load(dict(ENV, SNAPSHOT_MAX_BYTES=limit))
        url = "https://example.org:8080/photo?camera=3"
        for suffix, expected in [(",  Yesterday, 8 pm ", "Yesterday, 8 pm"), (" Mon, 3", "Mon, 3"),
                                 ('>"\r\n', "12-07 13:00 EST"), (", ", "12-07 13:00 EST"),
                                 (",2026-12-08 14:57:32 EST", "12-08 14:57 EST"),
                                 (",2026-12-08T14:57:32.123-05:00", "12-08T14:57-05:00"),
                                 (",Tue 2026-12-8 @ 2:57:32PM", "Tue 12-8 @ 2:57PM"),
                                 (",2026-12-08 14:57 EST", "12-08 14:57 EST"),
                                 (",14:57:32", "14:57")]:
            self.assertEqual(parse((url + suffix).encode(), NOW), (url, expected))
        self.assertEqual(parse(url.encode() + b"\xff\x00", NOW)[0], url)
        for bad, reason in [(", caption", "Missing snapshot URL"), ("file:///photo", "scheme"),
                            ("http://", "Missing host"), ("http://example.org:99999/x", "[Pp]ort"),
                            ("http://host/bad%2Z", "percent escape"), ("http://host/a<b", "Illegal character")]:
            with self.subTest(url=bad), self.assertRaisesRegex(ValueError, reason):
                parse(bad.encode(), NOW)

    def test_oversized_dimensions_report_failure_before_decode_then_accept_full_hd(self):
        settings = Settings.load(ENV)
        kiosk = Kiosk(settings, Mock(), Mock(), Mock(output=None))
        self.addCleanup(kiosk.close)
        payload = b"http://camera/snapshot"
        receipt = MessagePreview.from_payload("aiqueue/Garage2/SoftMotion", payload, NOW, 0)

        def send_png(size):
            data = BytesIO()
            with Image.new("RGB", size, "red") as source:
                source.save(data, "PNG")
            self.assertLess(len(data.getvalue()), settings.snapshot_max_bytes)
            with patch("welcomepi.snapshot.download", return_value=data.getvalue()):
                kiosk.emit("camera_snapshot", receipt, payload)
                kiosk.snapshot_work.submit(lambda: None).result(5)

        with patch("PIL.PngImagePlugin.PngImageFile.load", side_effect=AssertionError("decoded oversized PNG")) as decode:
            send_png((1921, 1080))
            decode.assert_not_called()
        self.assertIn("1921x1080 exceeds the 2,073,600-pixel limit", kiosk.stats.stats_html().decode())
        self.assertFalse(kiosk.snapshot_slot.locked())

        send_png((1920, 1080))
        kind, snapshot, _deadline = kiosk.events.get_nowait()
        self.assertEqual((kind, snapshot.image.size, snapshot.image.getpixel((0, 0))),
                         ("photo_ready", (1920, 1080), (255, 0, 0)))
        self.assertEqual((snapshot.caption, snapshot.camera), ("12-07 13:00 EST", "Garage"))

    def test_transparent_pixels_are_matted_inside_the_opaque_square(self):
        data = BytesIO()
        Image.new("RGBA", (4, 4), (255, 0, 0, 0)).save(data, "PNG")
        with patch("welcomepi.snapshot.download", return_value=data.getvalue()):
            photo, _ = load_snapshot(b"http://camera/photo", NOW, 1000)
        self.assertEqual(photo.getpixel((0, 0)), (0, 0, 0))

    def test_extreme_aspect_ratios_stay_inside_the_qr(self):
        for size in ((6000, 1), (1, 6000)):
            tile = snapshot_tile(111, Snapshot(Image.new("RGB", size, "lime"), "12-07 13:00 EST"))
            self.assertEqual(tile.size, (111, 111))
            self.assertIn((0, 255, 0), {rgb for _, rgb in tile.getcolors(20000)})

    def test_caption_keeps_the_minimum_size_even_for_a_large_qr(self):
        for side in (111, 481):
            with patch("welcomepi.render.font", wraps=font) as face:
                tile = snapshot_tile(side, Snapshot(Image.new("RGB", (32, 32), "green"), "12-07 13:00 EST"))
                face.assert_called_once_with(12, True)
            text = tile.convert("L").point(lambda v: 255 if v > 180 else 0).getbbox()
            self.assertIsNotNone(text)
            self.assertGreater(text[1], side - 30)
            self.assertLess(text[3], side)

    def test_camera_prefix_only_when_complete_timestamp_fits_one_line(self):
        stamp = "12-08 14:57 EST"
        camera = camera_name("/building/aiqueue/Garage2/SoftMotion")
        self.assertEqual(camera, "Garage")
        self.assertEqual(camera_name("camera"), "")
        self.assertEqual(camera_name("aiqueue/123/motion"), "")
        full = "Garage " + stamp
        face = font(12, True)
        threshold = ceil(face.getlength(full)) + 6
        two_lines = ceil(face.getlength("14:57 EST")) + 6
        photo = Snapshot(Image.new("RGB", (24, 24)), stamp, camera)
        for side, expected in ((threshold, [full]), (threshold - 1, [stamp]), (two_lines, None)):
            with self.subTest(side=side), patch.object(ImageDraw.ImageDraw, "text", autospec=True,
                                                       side_effect=ImageDraw.ImageDraw.text) as draw:
                snapshot_tile(side, photo)
                lines = [call.args[2] for call in draw.call_args_list]
                if expected:
                    self.assertEqual(lines, expected)
                else:
                    self.assertEqual(" ".join(lines), stamp)
                    self.assertEqual(len(lines), 2)

    def test_mqtt_matches_receipt_topic_overlaps_and_reserves_one_slot(self):
        settings = Settings.load(dict(ENV, SNAPSHOT_TOPIC="camera/snapshots", FLOORPLAN_TOPICS="camera"))
        self.assertIn(("camera/snapshots/#", 2), subscriptions(settings))
        self.assertIn(("/camera/snapshots/#", 2), subscriptions(settings))
        kiosk = Kiosk(settings, Mock(), Mock(), Mock(output=None))
        self.addCleanup(kiosk.close)
        with patch("welcomepi.inputs.mqtt.Client") as factory:
            factory.return_value.loop_start.return_value = 0
            client = start_mqtt(settings, kiosk.emit, kiosk.stats)

        def receive(topic, payload, retained=False):
            client.on_message(client, None, SimpleNamespace(topic=topic, payload=payload, retain=retained))

        started, resume = Event(), Event()
        invalid = b"http://camera/very-long-name?details=<original>&id=55, time"
        def fail(*args, **kwargs):
            started.set()
            self.assertTrue(resume.wait(5))
            raise ValueError("image <invalid>")

        with patch("welcomepi.app.load_snapshot", side_effect=fail) as fetch:
            receive("camera/snapshots/TeST", invalid)
            receive("camera/snapshots/", b"")
            receive("camera/unrelated", invalid)
            receive("/camera/snapshots/<one>", invalid, retained=True)
            self.assertTrue(started.wait(5))
            receive("camera/snapshots/two", b"busy")
            resume.set()
            kiosk.snapshot_work.submit(lambda: None).result(5)
            fetch.assert_called_once()
        # The floorplan parser can finish after the snapshot worker.
        events = []
        while not kiosk.events.empty():
            event = kiosk.events.get_nowait()
            events.append(event[0])
            kiosk.handle(event)
        self.assertEqual(events, ["floorplan"] * 4)
        page = kiosk.stats.stats_html().decode()
        self.assertIn("/camera/snapshots/&lt;one&gt;", page)
        self.assertIn("details=&lt;original&gt;&amp;id=55, time", page)
        self.assertIn("image &lt;invalid&gt;", page)
        with patch("welcomepi.app.load_snapshot", return_value=(Image.new("RGB", (4, 4)), "time")) as fetch:
            receive("camera/snapshots", b"retry")
            kiosk.snapshot_work.submit(lambda: None).result(5)
            receive("camera/snapshots/next", b"waiting for QR")
            fetch.assert_called_once()


class SnapshotHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        data = BytesIO()
        Image.new("RGB", (12, 6), "red").save(data, "PNG")
        cls.png = png = data.getvalue()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/to-https":
                    self.send_response(302)
                    self.send_header("Location", self.server.https_target)
                    self.end_headers()
                    return
                if self.path in ("/redirect", "/bad-redirect", "/missing-host", "/loop"):
                    self.send_response(302)
                    self.send_header("Location", {"/redirect": "/exact", "/loop": "/loop",
                                                  "/missing-host": "http:///photo", "/bad-redirect": "ftp://host/photo"}[self.path])
                    self.end_headers()
                    return
                if self.path.startswith("/bad-status"):
                    self.wfile.write(self.path.encode() + b"\r\n")
                    return
                denied = self.path.startswith("/denied") or (
                    self.path == "/camera" and self.headers.get("Authorization") != "Basic dXNlcjpwdw==")
                self.send_response(403 if denied else 200, message=self.path if denied else None)
                if self.path in ("/exact", "/declared"):
                    self.send_header("Content-Length", str(len(png) + int(self.path == "/declared")))
                self.end_headers()
                if self.path == "/slow":
                    try:
                        for byte in png:
                            self.wfile.write(bytes([byte]))
                            self.wfile.flush()
                            time.sleep(0.25)
                    except OSError:
                        pass
                else:
                    self.wfile.write(b"garbage" if self.path == "/invalid" else
                                     png + (b"x" if self.path == "/overflow" else b""))

            def log_message(self, *args):
                pass

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)

    def test_exact_limit_with_and_without_content_length_and_redirect(self):
        for path in ("/exact", "/unbounded", "/redirect"):
            with self.subTest(path=path):
                photo, caption = load_snapshot((self.base + path + ", Test time").encode(), NOW, len(self.png))
                self.assertEqual((photo.size, caption), ((12, 6), "Test time"))

    def test_camera_url_with_credentials(self):
        url = self.base.replace("://", "://user:pw@") + "/camera"
        self.assertEqual(download(url, len(self.png)), self.png)

    @unittest.skipUnless(which("openssl"), "OpenSSL CLI for a temporary self-signed camera certificate")
    def test_snapshot_tls_on_redirect_is_independent_of_mqtt_tls(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        cert, key, config = (folder / name for name in ("cert.pem", "key.pem", "openssl.cnf"))
        config.write_text("[req]\ndistinguished_name=subject\nprompt=no\n[subject]\nCN=camera.test\n")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-config", str(config), "-out", str(cert), "-keyout", str(key)], check=True, capture_output=True)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        secure = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), self.server.RequestHandlerClass))
        secure.socket = context.wrap_socket(secure.socket, server_side=True)
        self.server.https_target = f"https://127.0.0.1:{secure.server_port}/exact"
        Thread(target=secure.serve_forever, daemon=True).start()
        self.addCleanup(secure.shutdown)
        payload = (self.base + "/to-https").encode()
        for options, succeeds in [({}, False), ({"MQTT_INSECURE": "yes", "SNAPSHOT_INSECURE": "unknown"}, False),
                                  ({"SNAPSHOT_INSECURE": "1"}, True)]:
            with self.subTest(options=options), closing(Kiosk(Settings.load(dict(ENV, **options)), Mock(), Mock(),
                                                              Mock(output=None))) as kiosk:
                kiosk.emit("camera_snapshot", MessagePreview.from_payload("camera", payload, NOW, 0), payload)
                kiosk.snapshot_work.submit(lambda: None).result(10)
                if succeeds:
                    kind, snapshot, _deadline = kiosk.events.get_nowait()
                    self.assertEqual((kind, snapshot.image.size), ("photo_ready", (12, 6)))
                else:
                    self.assertIn(b"CERTIFICATE_VERIFY_FAILED", kiosk.stats.stats_html())
                    self.assertFalse(kiosk.snapshot_slot.locked())

    def test_snapshot_outcomes_on_stderr_with_every_log_destination(self):
        for destination in ("stderr", "local syslog", "remote syslog"):
            config = dict(ENV, SNAPSHOT_TOPIC="camera/snapshots", FLOORPLAN_TOPICS="")
            if destination == "remote syslog":
                config.update(WELCOMEPI_SYSLOG_HOST="192.0.2.1", WELCOMEPI_SYSLOG_PORT="514")
            settings = Settings.load(config)
            kiosk = Kiosk(settings, Mock(), Mock(), Mock(output=None))
            with patch("welcomepi.inputs.mqtt.Client") as factory:
                factory.return_value.loop_start.return_value = 0
                client = start_mqtt(settings, kiosk.emit, kiosk.stats)

            def receive(suffix, text):
                client.on_message(client, None, SimpleNamespace(topic="/camera/snapshots/" + suffix,
                                                                payload=text.encode(), retain=True))
                kiosk.snapshot_work.submit(lambda: None).result(10)

            stderr = StringIO()
            with self.subTest(destination=destination), redirect_stderr(stderr), \
                    patch("welcomepi.logs.LOCAL_SYSLOG") as local, patch("welcomepi.logs.SysLogHandler") as syslog:
                local.is_socket.return_value = destination == "local syslog"
                with kiosk_logging(settings), closing(kiosk):
                    receive("empty", "")
                    receive("CamTeST", "ignored")
                    receive("bad", self.base + "/bad%2Z, private caption")
                    receive("denied", self.base + "/denied?token=private-token")
                    receive("bad-status", self.base + "/bad-status?token=private-token")
                    receive("invalid", self.base + "/invalid")
                    receive("front", self.base.replace("://", "://user:private-password@") + "/exact?token=private-token")
                    receive("busy", self.base + "/exact")
                log = stderr.getvalue()
                self.assertEqual(log.count("Received MQTT snapshot"), 8)
                self.assertIn("ignored empty payload", log)
                self.assertIn("ignored test suffix", log)
                self.assertIn("retained=True", log)
                self.assertIn("on '/camera/snapshots/bad' is unparsable (Invalid percent escape", log)
                self.assertIn("on '/camera/snapshots/denied' parsed, fetch failed (ValueError: HTTP 403 Forbidden)", log)
                self.assertIn("on '/camera/snapshots/bad-status' parsed, fetch failed "
                              "(ValueError: Invalid HTTP response status line)", log)
                self.assertIn("on '/camera/snapshots/invalid' parsed and fetched 7 bytes", log)
                self.assertIn("on '/camera/snapshots/invalid' was fetched but cannot be displayed "
                              "(Invalid snapshot image: unrecognized image format)", log)
                self.assertIn(f"on '/camera/snapshots/front' parsed and fetched {len(self.png)} bytes", log)
                self.assertIn("on '/camera/snapshots/busy' ignored (another snapshot", log)
                self.assertIn("on '/camera/snapshots/front' not displayed (kiosk is shutting down)", log)
                for private in ("private-password", "private-token", "private caption"):
                    self.assertNotIn(private, log)
                if destination == "stderr":
                    syslog.assert_not_called()
                else:
                    records = [call.args[0] for call in syslog.return_value.handle.call_args_list]
                    self.assertFalse(any(record.name == "welcomepi.snapshot" for record in records))

    def test_rejections(self):
        for path, reason in [("/declared", "Content-Length"), ("/overflow", "body exceeds"),
                             ("/bad-redirect", "HTTP"), ("/missing-host", "host"), ("/loop", "redirects"),
                             ("/invalid", "Invalid snapshot image"), ("/denied", "403")]:
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, reason):
                load_snapshot((self.base + path).encode(), NOW, len(self.png))

    def test_slow_trickle_has_one_deadline(self):
        start = time.monotonic()
        with self.assertRaisesRegex(TimeoutError, "8 seconds"):
            download(self.base + "/slow", len(self.png))
        self.assertLess(time.monotonic() - start, 11)
