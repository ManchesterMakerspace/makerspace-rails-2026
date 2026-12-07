from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from threading import Event, Thread
from types import SimpleNamespace
import time
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from welcomepi.app import Kiosk
from welcomepi.config import Settings
from welcomepi.inputs import start_mqtt, subscriptions
from welcomepi.mqtt_receipt import MessagePreview
from welcomepi.render import snapshot_tile
from welcomepi.snapshot import download, load_snapshot, parse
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
                                 ('>"\r\n', "2026-12-07 13:00:00 EST"), (", ", "2026-12-07 13:00:00 EST")]:
            self.assertEqual(parse((url + suffix).encode(), NOW), (url, expected))
        self.assertEqual(parse(url.encode() + b"\xff\x00", NOW)[0], url)
        for bad in ("file:///photo", "http://", "http://example.org:99999/x", "http://host/bad%2Z"):
            with self.assertRaises(ValueError):
                parse(bad.encode(), NOW)

    def test_oversized_dimensions_report_failure_before_decode_then_accept_full_hd(self):
        settings = Settings.load(ENV)
        kiosk = Kiosk(settings, Mock(), Mock(), Mock(output=None))
        self.addCleanup(kiosk.close)
        payload = b"http://camera/snapshot"
        receipt = MessagePreview.from_payload("camera/snapshots", payload, NOW, 0)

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
        kind, (photo, _caption), _deadline = kiosk.events.get_nowait()
        self.assertEqual((kind, photo.size, photo.getpixel((0, 0))), ("photo_ready", (1920, 1080), (255, 0, 0)))

    def test_transparent_pixels_are_matted_inside_the_opaque_square(self):
        data = BytesIO()
        Image.new("RGBA", (4, 4), (255, 0, 0, 0)).save(data, "PNG")
        with patch("welcomepi.snapshot.download", return_value=data.getvalue()):
            photo, _ = load_snapshot(b"http://camera/photo", NOW, 1000)
        self.assertEqual(photo.getpixel((0, 0)), (0, 0, 0))

    def test_extreme_aspect_ratios_stay_inside_the_qr(self):
        for size in ((6000, 1), (1, 6000)):
            tile = snapshot_tile(111, (Image.new("RGB", size, "lime"), "2026-12-07 13:00:00 EST"))
            self.assertEqual(tile.size, (111, 111))
            self.assertIn((0, 255, 0), {rgb for _, rgb in tile.getcolors(20000)})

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
        def fail(*args):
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
                if self.path in ("/redirect", "/bad-redirect", "/missing-host", "/loop"):
                    self.send_response(302)
                    self.send_header("Location", {"/redirect": "/exact", "/loop": "/loop",
                                                  "/missing-host": "http:///photo", "/bad-redirect": "ftp://host/photo"}[self.path])
                    self.end_headers()
                    return
                denied = self.path == "/denied" or (self.path == "/camera" and
                                                    self.headers.get("Authorization") != "Basic dXNlcjpwdw==")
                self.send_response(403 if denied else 200)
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
