from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from http.client import HTTPConnection
from io import BytesIO
import os
import json
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from PIL import Image, ImageChops

from welcomepi import iotplotter
from welcomepi.app import Kiosk, run
from welcomepi.config import Settings
from welcomepi.inputs import start_mqtt
from welcomepi.mqtt_receipt import MessagePreview
from welcomepi.render import DARK, LIGHT, lamp_strip, render
from welcomepi.snapshot import Snapshot
from welcomepi.state import Screen, UTC
from welcomepi.web import BoardServer, WebState, serve, system_statistics
from welcomepi.web_board import FULL_HD, PORTRAIT_HD, WebBoard, encode_board


NOW = datetime(2026, 12, 2, 17, tzinfo=UTC)
SETTINGS = Settings.load({"MLAB_URI": "stub", "LEDGER_URI": "stub", "MQTT_HOST": "broker",
                          "WELCOMEPI_DIM_AFTER_MINUTES": "1", "WELCOMEPI_INSET": "12",
                          "WELCOMEPI_INSET_TOP": "7", "WELCOMEPI_INSET_RIGHT": "0", "WELCOMEPI_INSET_BOTTOM": "23"})


class AdminStatistics(unittest.TestCase):
    def test_only_ipv4_addresses_on_up_non_loopback_interfaces_and_independent_fallback(self):
        def interface(name, flags):
            addresses = [dict(family="inet", local="192.0.2.1"), dict(family="inet6", local="fe80::1")]
            return dict(ifname=name, flags=flags, addr_info=addresses)
        payload = [interface("wlan0", ["UP"]), interface("eth0", []), interface("lo1", ["UP"]),
                   interface("localtest", ["LOOPBACK", "UP"]), interface("eth1", ["UP"])]
        payload[0]["addr_info"].append(dict(family="inet", local="192.0.2.2"))
        with patch("welcomepi.web.system_uptime", return_value="3 days"), \
                patch("welcomepi.web.main_script_updated", return_value="2026-12-08 17:04:00 EST"), \
                patch("welcomepi.web.subprocess.run", return_value=SimpleNamespace(stdout=json.dumps(payload))) as command:
            self.assertEqual(system_statistics(), [("System uptime", "3 days"), ("wlan0", "192.0.2.1"),
                ("wlan0", "192.0.2.2"), ("eth1", "192.0.2.1"),
                ("Updated at: 2026-12-08 17:04:00 EST", "")])
            command.return_value.stdout = json.dumps([dict(ifname="eth2", flags=["UP"],
                                                           addr_info=[dict(family="inet6", local="fe80::2")])])
            self.assertEqual(system_statistics()[1], ("IP addresses", "None"))
            command.side_effect = FileNotFoundError()
            self.assertEqual(system_statistics()[1], ("IP addresses", "Unavailable"))


class HttpViews(unittest.TestCase):
    def setUp(self):
        self.at = 0
        self.state = WebState(lambda: self.at, lambda: NOW + timedelta(seconds=self.at))
        self.server = BoardServer(("127.0.0.1", 0), self.state)
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": .05})
        self.thread.start()
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def get(self, path):
        client = HTTPConnection(*self.server.server_address, timeout=5)
        try:
            client.request("GET", path)
            response = client.getresponse()
            return response.status, response.headers, response.read()
        finally:
            client.close()

    def test_viewer_available_before_image_and_only_named_routes_served(self):
        status, headers, body = self.get("/index.html")
        self.assertEqual((status, headers["Refresh"], headers["Cache-Control"]), (200, "180", "no-store"))
        self.assertIn(b'src="/index.image"', body)
        status, headers, _ = self.get("/index.image")
        self.assertEqual((status, headers["Retry-After"]), (503, "5"))
        self.assertEqual(self.get("/welcomepi.env.example")[0], 404)
        self.state.history_loaded(None, True)
        status, _, html = self.get("/stats.html")
        self.assertEqual(status, 200)
        self.assertIn(b"None in 16-hour startup history", html)
        self.assertIn(b"Awaiting first image", html)
        self.assertIn(b'<td colspan="4">None received since startup</td>', html)
        png, _ = encode_board(NOW, {}, 0, 0, SETTINGS.insets, 0, None, 1)
        self.state.publish(png)
        status, headers, body = self.get("/index.image")
        self.assertEqual((status, headers["Content-Type"], int(headers["Content-Length"])), (200, "image/png", len(png)))
        with Image.open(BytesIO(body)) as image:
            image.load()
            self.assertEqual((image.format, image.size), ("PNG", FULL_HD))

    def test_iotplotter_status_links_to_feed_only_when_configured(self):
        with patch("welcomepi.iotplotter.Reporter") as worker:
            for feed, key in (("", ""), ("123", ""), ("bad/path", "secret")):
                config = replace(SETTINGS, iotplotter_feed_id=feed, iotplotter_api_key=key)
                self.assertIsNone(iotplotter.start(config, self.state))
                html = self.get("/stats.html")[2]
                self.assertIn(b"IOTPlotter</th><td>unconfigured</td>", html)
                self.assertNotIn(b"iotplotter.com", html)
            worker.assert_not_called()
            config = replace(SETTINGS, iotplotter_feed_id="123", iotplotter_api_key="secret")
            iotplotter.start(config, self.state)
            worker.assert_called_once_with("123", "secret", self.state)
            html = self.get("/stats.html")[2]
            self.assertIn(b'href="https://iotplotter.com/user/feed/123"', html)
            self.assertIn(b">Awaiting first upload</a>", html)
            self.assertNotIn(b"secret", html)

    def test_iotplotter_upload_reports_attempt_time_rejection_timeout_and_recovery(self):
        now = NOW.timestamp()
        history = iotplotter.History("123456789012345678", "private-key", None, now, self.state)
        history.record("cards_read", int(now) - 7200)
        link = 'IOTPlotter</th><td><a href="https://iotplotter.com/user/feed/123456789012345678"'

        def reject(*args):
            html = self.get("/stats.html")[2].decode()
            self.assertIn(link, html)
            self.assertIn(">2026-12-02 12:00:00 EST</a> — Uploading", html)
            body = BytesIO(b"invalid <script> & private-key")
            raise HTTPError("url", 429, "Too many requests", {}, body)

        with patch.object(iotplotter, "publish", side_effect=reject), self.assertLogs(iotplotter.LOG) as logs:
            history.flush(now, 0)
        html = self.get("/stats.html")[2].decode()
        self.assertIn(link, html)
        self.assertIn(">2026-12-02 12:00:00 EST</a> — HTTP 429 invalid &lt;script&gt; &amp; [redacted]", html)
        self.assertNotIn("private-key", html + str(logs.output))
        self.assertNotIn("invalid", str(logs.output))
        with patch.object(iotplotter, "publish", side_effect=[URLError(TimeoutError()), 200]) as post:
            history.flush(now + 59, 59)
            post.assert_not_called()
            self.assertIn(b"HTTP 429", self.get("/stats.html")[2])
            history.flush(now + 60, 60)
            html = self.get("/stats.html")[2].decode()
            self.assertIn(">2026-12-02 12:01:00 EST</a> — Upload timed out", html)
            self.assertNotIn("HTTP 429", html)
            history.flush(now + 180, 180)
            html = self.get("/stats.html")[2].decode()
            self.assertIn(link, html)
            self.assertIn(">2026-12-02 12:03:00 EST</a></td>", html)
            self.assertNotIn("timed out", html)

    def test_stats_show_installed_main_script_modification_time(self):
        with TemporaryDirectory() as folder, patch("welcomepi.web.__file__", str(Path(folder) / "web.py")):
            script = Path(folder) / "__main__.py"
            status, _, html = self.get("/stats.html")
            self.assertEqual(status, 200)
            self.assertIn(b"Main script last updated</th><td>Unavailable</td>", html)
            script.touch()
            os.utime(script, (NOW.timestamp(), NOW.timestamp()))
            status, _, html = self.get("/stats.html")
            self.assertEqual(status, 200)
            self.assertIn(b"Main script last updated</th><td>2026-12-02 12:00:00 EST</td>", html)

    def test_scan_times_and_receipt_times_remain_distinct_across_reconnect_and_replay(self):
        with patch("welcomepi.inputs.mqtt.Client") as factory:
            factory.return_value.loop_start.return_value = 0
            client = start_mqtt(SETTINGS, Mock(), self.state)
        epoch = int(NOW.timestamp())

        def receive(tick, topic, text, retained=False):
            self.at = tick
            msg = SimpleNamespace(topic=topic, payload=text.encode(), retain=retained)
            with patch("welcomepi.inputs.datetime") as clock, patch("welcomepi.inputs.time.monotonic", return_value=tick):
                clock.now.return_value = NOW + timedelta(seconds=tick)
                client.on_message(client, None, msg)

        insert = 'insert %d {"_id":"a","holder":"Private payload","time":%d}'
        receive(1, "checkins/insert", insert % (epoch, epoch - 600))
        self.state.history_loaded(NOW - timedelta(hours=1), True)
        self.state.set_subscription(False)
        self.state.set_subscription(True, ("shops/delete",))
        receive(4, "checkins/insert", insert % (epoch, epoch - 3600), retained=True)
        receive(5, "cards/update", "bad " + "x" * 20 + "Private payload")
        receive(7, "activity/checkins/Reader", f'welcome {epoch} {{"_id":{epoch},"name":"Private payload"}}')
        self.at = 10
        with patch("welcomepi.web.Path.read_text", return_value="123456.78 99.00"):
            status, headers, data = self.get("/stats.html")
        html = data.decode()
        self.assertEqual((status, headers["Cache-Control"]), (200, "no-store"))
        for label, value in (
                ("Daemon uptime", "0:00:10"), ("System uptime", "1 day, 10:17:36"),
                ("Last recorded door check-in", "2026-12-02 11:50:00 EST (0:10:10 ago)"),
                ("Last door activity announcement", "2026-12-02 12:00:00 EST (0:00:10 ago)"),
                ("Last MQTT message received", "2026-12-02 12:00:07 EST (0:00:03 ago)"),
                ("Last Mongo change-topic message received", "2026-12-02 12:00:05 EST (0:00:05 ago)"),
                ("checkins/insert", "2026-12-02 12:00:04 EST (0:00:06 ago)"),
                ("cards/update", "2026-12-02 12:00:05 EST (0:00:05 ago)")):
            self.assertIn(f"{label}</th><td>{value}</td>", html)
        self.assertIn("1 refused", html)
        self.assertNotIn("Private payload", html)

    def test_subscription_row_shows_exact_filters_through_disconnect_and_recovery(self):
        cfg = replace(SETTINGS, snapshot_topics=("/cam<&>/#",))
        kiosk = Kiosk(cfg, Mock(), Mock(), Mock(output=None))
        self.addCleanup(kiosk.close)
        kiosk.stats = self.state
        with patch("welcomepi.inputs.mqtt.Client") as factory, patch("welcomepi.inputs.Timer") as timer:
            factory.return_value.loop_start.return_value = 0
            client = start_mqtt(cfg, kiosk.emit, self.state)
            client.subscribe.return_value = (0, 70)
            client.on_connect(client, None, {}, 0)
            timer.call_args.args[1]()  # No broker acknowledgment for the batch.
            kiosk.handle(kiosk.events.get_nowait())
            pending = self.get("/stats.html")[2]
            self.assertIn(b"MQTT subscriptions</th><td>Awaiting subscription acknowledgment", pending)
            self.assertIn(b"/cam&lt;&amp;&gt;/#", pending)
            for mid, denied in enumerate((("tools/update", "/cam<&>/#"), ("cards/update",), ()), 1):
                client.subscribe.return_value = (0, mid)
                client.on_connect(client, None, {}, 0)
                topics = client.subscribe.call_args.args[0]
                client.on_subscribe(client, None, mid, [128 if t in denied else 0 for t, _ in topics])
                kiosk.handle(kiosk.events.get_nowait())
                row = self.get("/stats.html")[2].decode().split("MQTT subscriptions</th><td>")[1].split("</td>")[0]
                if mid == 1:
                    self.assertIn("Partially subscribed (2 refused)", row)
                    self.assertIn("tools/update, /cam&lt;&amp;&gt;/#", row)
                elif mid == 2:
                    self.assertIn("Disconnected", row)
                    self.assertIn("cards/update", row)
                    self.assertNotIn("tools/update", row)
                    client.on_disconnect(client, None, 0)
                    kiosk.handle(kiosk.events.get_nowait())
                    self.assertIn(row.encode(), self.get("/stats.html")[2])
                else:
                    self.assertEqual(row, "Subscribed")

    def test_mixed_diagnostics_use_broker_order_and_one_slot_per_delivery(self):
        settings = replace(SETTINGS, floorplan_topics=("floorplan/#", "/floorplan/#", "cards/#"))
        kiosk = Kiosk(settings, Mock(), Mock(), Mock(output=None))
        self.addCleanup(kiosk.close)
        kiosk.stats = self.state
        with patch("welcomepi.inputs.mqtt.Client") as factory:
            factory.return_value.loop_start.return_value = 0
            client = start_mqtt(settings, kiosk.emit, self.state)

        def receive(topic, payload, retained=False):
            packet = SimpleNamespace(topic=topic, payload=payload, retain=retained)
            with patch("welcomepi.inputs.datetime") as clock, patch("welcomepi.inputs.time.monotonic", return_value=0):
                clock.now.return_value = NOW
                client.on_message(client, None, packet)

        receive("floorplan/unknown", b"evicted")
        receive("floorplan/WELDING", b"80")
        receive("floorplan/wood", b"on")
        receive("cards/update", b"overlap")  # Both the Mongo and floorplan handlers reject this.
        receive("members/insert", b"repeat")
        receive("shops/update", b"intervening")
        receive("members/insert", b"repeat")
        receive("/floorplan/unknown", b"50")
        receive("members/update", b'update 1 {"document":null}')
        topic = "/floorplan/Wood<&>"
        receive(topic, b"<&\x00\tok".ljust(23, b"x") + "éHIDDEN".encode())
        receive("shops/update", b"retained-skip", retained=True)
        receive("shops/update", b"update 1 stale-skip")
        receive("activity/checkins/door", b"activity-skip")
        # Drain floorplan events after Mongo processing has finished.
        events = []
        while not kiosk.events.empty():
            event = kiosk.events.get_nowait()
            events.append(event[0])
            if event[0] == "floorplan":
                kiosk.handle(event)
        self.assertEqual(events.count("resync"), 4)
        _, _, page = self.get("/stats.html")
        workshops, rest = page.decode().split("<h2>Recent Unparsed messages</h2>")
        failures = rest.partition("</table>")[0]
        self.assertEqual(failures.count('scope="row"'), 6)
        self.assertEqual(failures.count("<td>repeat</td>"), 1)
        self.assertEqual(failures.count("<td>overlap</td>"), 1)
        labels = ["Wood&lt;&amp;&gt;", "members/update", "/floorplan/unknown", "repeat", "intervening", "overlap"]
        self.assertEqual([failures.index(label) for label in labels], sorted(failures.index(label) for label in labels))
        clean = "&lt;&amp; ok" + "x" * 17 + "�"
        for table in workshops, failures:
            self.assertIn(clean, table)
            self.assertIn("/floorplan/Wood&lt;&amp;&gt;", table)
            self.assertNotIn("HIDDEN", table)
        self.assertIn("wood</th><td>green</td><td>100%</td>", workshops)
        self.assertLess(workshops.index(">wood</th>"), workshops.index(">metal</th>"))
        self.assertLess(workshops.index(">metal</th>"), workshops.index(">Never</td>"))
        for ignored in ("evicted", "retained-skip", "stale-skip", "activity-skip"):
            self.assertNotIn(ignored, failures)
        for tick in (60, 120, 180, 240):
            kiosk.occupancy.decay(tick)
        kiosk.update_lamps(True)
        _, _, page = self.get("/stats.html")
        workshops = page.decode().split("<h2>Recent Unparsed messages</h2>")[0]
        self.assertIn("wood</th><td>None</td><td>0%</td>", workshops)
        self.assertIn(clean, workshops)

    def test_location_readings_without_shop_tiles_stay_out_of_unparsed_history(self):
        settings = replace(SETTINGS, floorplan_topics=("sensors/#", "cards/#"), location_names=("entry", "cards"))
        kiosk = Kiosk(settings, Mock(), Mock(), Mock(output=None))
        self.addCleanup(kiosk.close)
        self.server.state = kiosk.stats
        with patch("welcomepi.inputs.mqtt.Client") as factory:
            factory.return_value.loop_start.return_value = 0
            client = start_mqtt(settings, kiosk.emit, kiosk.stats)

        def receive(topic, payload):
            client.on_message(client, None, SimpleNamespace(topic=topic, payload=payload, retain=False))
            kiosk.handle(kiosk.events.get_nowait())

        with self.assertNoLogs("welcomepi", "WARNING"):
            receive("sensors/ENTRY2", b"100")
            lit_at = kiosk.last_display_activity
            for value in (b"0", b"off", b"on", b"purple", b"12.5"):
                receive("sensors/entry", value)
            self.assertEqual(kiosk.last_display_activity, lit_at)
            receive("cards/update", b"1")  # Also parsed by the Mongo handler.
        self.assertEqual(kiosk.events.get_nowait(), ("resync",))
        _, _, page = self.get("/stats.html")
        self.assertIn(b'<td colspan="4">None received since startup</td>', page)
        with self.assertLogs("welcomepi.occupancy", "WARNING"):
            receive("sensors/ENTRY2", b"bad")
            receive("sensors/unknown", b"100")
        _, _, page = self.get("/stats.html")
        failures = page.split(b"<h2>Recent Unparsed messages</h2>")[1].partition(b"</table>")[0]
        self.assertEqual(failures.count(b'scope="row"'), 2)
        self.assertIn(b"sensors/ENTRY2", failures)
        self.assertIn(b"<td>bad</td>", failures)
        self.assertIn(b"sensors/unknown", failures)

    def test_duplicate_identity_uses_the_full_payload_and_topic_and_keeps_the_latest_receipt(self):
        payload = b"x" * 24 + b"1"

        def receipt(topic, raw, tick):
            return MessagePreview.from_payload(topic, raw, NOW + timedelta(seconds=tick), tick)

        earlier = receipt("floorplan/A", payload, 1)
        for topic, raw, tick in [("floorplan/A", payload, 2), ("floorplan/a", payload, 3),
                                 ("floorplan/A", payload[:-1] + b"2", 4), ("floorplan/A", payload, 5)]:
            self.state.unparsed(receipt(topic, raw, tick), raw)
        self.state.unparsed(earlier, payload)  # A floorplan parse completed late.
        _, _, page = self.get("/stats.html")
        table = page.decode().split("<h2>Recent Unparsed messages</h2>")[1].partition("</table>")[0]
        self.assertEqual(table.count('scope="row"'), 3)
        times = ["12:00:05 EST", "12:00:04 EST", "12:00:03 EST"]
        self.assertEqual([table.index(t) for t in times], sorted(table.index(t) for t in times))

    def test_reads_during_encoding_and_coalescing(self):
        board = WebBoard(self.state, SETTINGS)
        self.addCleanup(board.close)
        self.state.publish(b"previous")
        started, release = Event(), Event()
        seen = []

        def encode(now, rows, *args):
            seen.append(rows["recent"])
            started.set()
            if not release.wait(10):
                raise RuntimeError("Encoder gate timed out")
            return rows["recent"].encode(), 1

        with patch("welcomepi.web_board.encode_board", side_effect=encode):
            board.update(1, NOW, {"recent": "first"})
            try:
                self.assertTrue(started.wait(5))
                board.update(2, NOW, {"recent": "intermediate"})
                board.update(3, NOW, {"recent": "latest"})
                with ThreadPoolExecutor(3) as clients:
                    replies = list(clients.map(self.get, ("/index.image", "/stats.html", "/index.image")))
                self.assertEqual([r[0] for r in replies], [200, 200, 200])
                self.assertEqual((replies[0][2], replies[2][2]), (b"previous", b"previous"))
            finally:
                release.set()
            board.future.result(timeout=5)
            board.update(4, NOW, {"recent": "latest"})
            board.future.result(timeout=5)
            board.update(5, NOW, {"recent": "latest"})
        status, headers, body = self.get("/index.image")
        self.assertEqual((status, headers["Content-Type"], headers["Cache-Control"], body),
                         (200, "image/png", "no-store", b"latest"))
        self.assertEqual(seen, ["first", "latest"])

    def test_listener_bind_failure_waits_for_retry_without_stopping_daemon(self):
        stop = Event()
        with patch("welcomepi.web.BoardServer", side_effect=OSError("port in use")), \
                patch.object(stop, "wait", side_effect=lambda _: stop.set()) as wait, \
                self.assertLogs("welcomepi.web", "WARNING"):
            serve(self.state, stop)
        wait.assert_called_once_with(30)


class DaemonLifecycle(unittest.TestCase):
    def test_headless_daemon_starts_http_and_releases_listener_on_shutdown(self):
        listeners, ready, stop = Queue(), Event(), Event()
        original_publish = WebState.publish

        def listen(address, state):
            server = BoardServer(("127.0.0.1", 0), state)
            listeners.put((address, server))
            return server

        def image_ready(state, png):
            original_publish(state, png)
            ready.set()

        display = Mock(output=None, lost_signal=False)
        with patch("welcomepi.app.RailsData") as rails, patch("welcomepi.app.read_nfc"), \
                patch("welcomepi.app.listen_mqtt"), patch("welcomepi.web.BoardServer", side_effect=listen), \
                patch.object(WebState, "publish", image_ready), ThreadPoolExecutor(1) as daemon:
            rails.return_value.leaderboard.return_value = []
            rails.return_value.opportunities.return_value = []
            task = daemon.submit(run, SETTINGS, display, stop)
            try:
                address, server = listeners.get(timeout=5)
                self.assertEqual(address, ("0.0.0.0", 8080))
                self.assertTrue(ready.wait(10))
                client = HTTPConnection(*server.server_address, timeout=5)
                try:
                    client.request("GET", "/index.image")
                    response = client.getresponse()
                    self.assertEqual(response.status, 200)
                    with Image.open(BytesIO(response.read())) as image:
                        self.assertEqual((image.format, image.size), ("PNG", FULL_HD))
                finally:
                    client.close()
            finally:
                stop.set()
            task.result(timeout=5)
        self.assertEqual(server.fileno(), -1)


class PublicFrames(unittest.TestCase):
    def setUp(self):
        self.at = 0
        self.display = Mock(output=None, lost_signal=False)
        self.display.probe.return_value = False
        self.k = Kiosk(SETTINGS, Mock(), Mock(), self.display, clock=lambda: self.at,
                       wall=lambda: NOW + timedelta(seconds=self.at))
        self.addCleanup(self.k.close)
        self.k.submit = Mock()  # No database or broker is needed to render these frames.

    def frame(self, size=FULL_HD):
        self.k.tick()
        future = self.k.web_board.future
        if future is not None:
            future.result(timeout=10)
            self.k.tick()
        png = self.k.stats.image()
        with Image.open(BytesIO(png)) as image:
            self.assertEqual((image.format, image.size), ("PNG", size))
            return image.convert("RGB")

    def test_explicit_rotation_sets_upright_lan_layout_even_when_headless(self):
        for rotation, size in (("left", (1080, 1920)), ("right", (1080, 1920)), ("normal", (1920, 1080))):
            with self.subTest(rotation=rotation):
                self.k.web_board.close()
                self.k.web_board = WebBoard(self.k.stats, replace(SETTINGS, rotation=rotation))
                actual = self.frame(size)
                strip = lamp_strip(size, Screen(0), self.k.variant, False, SETTINGS.insets, self.k.lamps)
                expected, _ = render(size, Screen(0), NOW, self.k.board_data, variant=self.k.variant,
                                     insets=SETTINGS.insets, strip=strip)
                self.assertIsNone(ImageChops.difference(actual, expected).getbbox())

    def test_auto_rotation_reuses_upright_portrait_frame_then_reencodes_on_change(self):
        self.display.output = Mock(size=PORTRAIT_HD, angle=270)
        with patch("welcomepi.web_board.render", side_effect=AssertionError("Repeated portrait render")):
            portrait = self.frame(PORTRAIT_HD)
        self.assertIsNone(ImageChops.difference(portrait, self.display.output.present.call_args.args[0]).getbbox())
        self.display.output = Mock(size=(1280, 720), angle=180)
        self.frame()

    def test_rotation_change_discards_in_flight_png(self):
        self.k.tick()
        self.k.web_board.future.result(timeout=10)
        self.display.output = Mock(size=(720, 1280), angle=90)
        self.k.tick()
        self.assertIsNone(self.k.stats.image())
        self.frame(PORTRAIT_HD)

    def offer_photo(self, color, caption="Camera at noon"):
        self.assertTrue(self.k.snapshot_slot.acquire(False))
        self.k.snapshot_source = "Snapshot #7 on 'camera/snapshots'"
        photo = Snapshot(Image.new("RGB", (160, 80), color), caption)
        self.k.handle(("photo_ready", photo, self.at + 30))
        return photo

    def test_public_snapshot_png_tracks_hdmi_layout_and_expires(self):
        for size, start, dimmed in [(FULL_HD, 0, False), (FULL_HD, 65, True), ((480, 800), 110, True)]:
            with self.subTest(size=size, dimmed=dimmed):
                self.at = start
                self.display.output = Mock(size=size)
                self.k.dirty = True
                base = self.frame()
                physical_base = self.display.output.present.call_args.args[0]
                self.offer_photo("magenta")
                with self.assertLogs("welcomepi.snapshot", "INFO") as log:
                    public = self.frame()
                self.assertEqual([record.getMessage() for record in log.records],
                                 ["Snapshot #7 on 'camera/snapshots' displayed on HDMI (public board)"])
                physical = self.display.output.present.call_args.args[0]
                bounds = []
                strip = lamp_strip(size, self.k.screen, self.k.variant, dimmed, SETTINGS.insets, self.k.lamps)
                render(size, self.k.screen, self.k.wall(), self.k.board_data, variant=self.k.variant,
                       dimmed=dimmed, insets=SETTINGS.insets, strip=strip, qr_bounds=bounds)
                x, y, side = bounds[0]
                self.assertEqual(ImageChops.difference(physical, physical_base).getbbox(),
                                 (x, y, x + side, y + side))
                value = 170 if dimmed else 255
                self.assertEqual(physical.getpixel((x + side // 2, y + side // 2)), (value, 0, value))
                # Caption band has contrasting text on the opaque background.
                self.assertIsNotNone(physical.crop((x, y + side - side // 8, x + side, y + side)).getbbox())
                self.assertIn((255, 0, 255), public.getdata())
                self.at = start + 29
                self.k.dirty = True
                self.frame()
                self.at += 1
                self.assertNotEqual(self.k.stats.image(), None)
                with Image.open(BytesIO(self.k.stats.image())) as fallback:
                    self.assertIsNone(ImageChops.difference(fallback, base).getbbox())
                self.frame()
                restored = self.display.output.present.call_args.args[0]
                self.assertIsNone(ImageChops.difference(restored, physical_base).getbbox())

    def test_pending_wait_and_personal_to_public_replacement(self):
        baseline = self.frame()
        self.offer_photo("red")
        self.at = 29
        with self.assertLogs("welcomepi.snapshot", "INFO") as log:
            self.frame()
            self.assertTrue(self.k.snapshot_slot.locked())
            self.at = 30
            self.frame()
        self.assertEqual([record.getMessage() for record in log.records], [
            "Snapshot #7 on 'camera/snapshots' display deferred (HDMI is disconnected)",
            "Snapshot #7 on 'camera/snapshots' not displayed within 30 seconds (HDMI is disconnected)",
        ])
        self.assertFalse(self.k.snapshot_slot.locked())
        self.assertIsNone(self.k.active_photo)
        first = self.offer_photo("magenta")
        self.at = 59
        self.display.output = Mock(size=FULL_HD)
        member = Mock(first="Member")
        self.k.screen.show("agenda", self.at, member)
        self.k.screen.greeting = False
        self.k.screen.last_activity = self.at
        with self.assertLogs("welcomepi.snapshot", "INFO") as log:
            self.frame()  # The final agenda QR needs completed reads.
            self.assertTrue(self.k.snapshot_slot.locked())
            self.k.data.update(reservations=[], opportunities=[], events=[])
            self.k.dirty = True
            private = self.frame()
            self.k.dirty = True
            self.frame()  # Redraws do not produce duplicate success messages.
        self.assertEqual([record.getMessage() for record in log.records], [
            "Snapshot #7 on 'camera/snapshots' display deferred (no visible QR on the personalized agenda page)",
            "Snapshot #7 on 'camera/snapshots' displayed on HDMI (personal agenda)",
        ])
        self.assertIsNone(ImageChops.difference(private, baseline).getbbox())
        self.assertIs(self.k.active_photo, first)
        self.assertFalse(self.k.snapshot_slot.locked())
        self.assertEqual(self.k.active_until, 89)
        self.assertIn((255, 0, 255), self.display.output.present.call_args.args[0].getdata())

        self.at = 65
        self.k.screen.show("board", self.at)
        self.assertIn((255, 0, 255), self.frame().getdata())
        self.assertEqual(self.k.active_until, 89)
        self.k.screen.show("details", self.at, member)
        second = self.offer_photo("lime")
        self.frame()
        self.assertIs(self.k.active_photo, first)
        self.assertTrue(self.k.snapshot_slot.locked())
        self.at = 70
        self.k.screen.show("agenda", self.at, member)
        self.k.screen.greeting = False
        self.frame()
        self.k.data.update(reservations=[], opportunities=[], events=[])
        self.k.dirty = True
        private = self.frame()
        self.assertIs(self.k.active_photo, second)
        self.assertEqual(self.k.active_until, 100)
        self.assertNotIn((255, 0, 255), private.getdata())
        self.assertNotIn((0, 255, 0), private.getdata())
        self.k.screen.show("board", self.at)
        self.assertIn((0, 255, 0), self.frame().getdata())

    def test_snapshot_reports_why_it_expired_on_a_personal_page(self):
        self.display.output = Mock(size=FULL_HD)
        self.k.screen.show("details", self.at, Mock(first="Member"))
        self.frame()
        self.offer_photo("red")
        with self.assertLogs("welcomepi.snapshot", "INFO") as log:
            self.frame()
            self.at = 15
            self.frame()
            self.at = 30
            self.frame()
        self.assertEqual([record.getMessage() for record in log.records], [
            "Snapshot #7 on 'camera/snapshots' display deferred (no visible QR on the personalized details page)",
            "Snapshot #7 on 'camera/snapshots' not displayed within 30 seconds (no visible QR on the personalized details page)",
        ])
        self.assertFalse(self.k.snapshot_slot.locked())

    def test_wait_window_expires_while_resizing_on_hdmi(self):
        self.display.output = Mock(size=FULL_HD)
        baseline = self.frame()
        self.offer_photo("red")
        self.at = 29
        def slow_tile(side, *_args):
            self.at = 30
            return Image.new("RGB", (side, side), "red")
        with patch("welcomepi.app.snapshot_tile", side_effect=slow_tile):
            self.assertIsNone(ImageChops.difference(baseline, self.frame()).getbbox())
        self.assertIsNone(self.k.active_photo)
        self.assertFalse(self.k.snapshot_slot.locked())
        self.assertIsNone(ImageChops.difference(baseline, self.display.output.present.call_args.args[0]).getbbox())

    def test_pending_photo_waits_for_a_qr_uncovered_by_the_scan_prompt(self):
        self.k.settings = replace(SETTINGS, scan_nfc_reminder_coverage_percent=100)
        self.display.output = Mock(size=FULL_HD)
        self.k.reminder_requested = True
        self.frame()
        panel = self.k.visible_reminder
        self.assertIsNotNone(panel)
        self.offer_photo("magenta")
        self.frame()
        self.assertIs(self.k.visible_reminder, panel)
        self.assertIsNone(self.k.active_photo)
        self.assertTrue(self.k.snapshot_slot.locked())
        self.k.set_board_rows("leaders", [("Public volunteer", "2")])
        self.assertIn((255, 0, 255), self.frame().getdata())
        self.assertFalse(self.k.snapshot_slot.locked())

    def test_sleep_and_failed_present_do_not_start_a_display_window(self):
        self.display.output = Mock(size=FULL_HD)
        self.at = 4 * 3600
        self.frame()
        self.assertEqual(self.k.screen.page, "sleep")
        self.display.output.present.reset_mock()
        self.offer_photo("lime")
        self.at += 30
        self.frame()
        self.display.output.present.assert_not_called()
        self.assertIsNone(self.k.active_photo)
        self.k.screen.last_activity = self.at
        self.k.screen.show("board", self.at)
        self.offer_photo("red")
        self.display.output.present.side_effect = OSError("HDMI lost")
        with self.assertLogs("welcomepi.app", "WARNING"), self.assertLogs("welcomepi.snapshot", "INFO") as log:
            self.frame()
        self.assertIn("display deferred (HDMI presentation failed, retry pending)", log.output[0])
        self.assertTrue(self.k.snapshot_slot.locked())
        self.assertIsNone(self.k.public_photo_token)
        self.at += 30
        self.display.output = None
        self.frame()
        self.assertFalse(self.k.snapshot_slot.locked())

    def test_encoder_completing_after_expiry_or_replacement_cannot_publish(self):
        self.display.output = Mock(size=FULL_HD)
        self.frame()
        for replace_early in (False, True):
            baseline = self.k.stats.image()
            self.offer_photo("red")
            started, release = Event(), Event()
            def slow(*args):
                started.set()
                self.assertTrue(release.wait(10))
                return b"obsolete PNG", 1
            with patch("welcomepi.web_board.encode_board", side_effect=slow):
                self.k.tick()
                try:
                    self.assertTrue(started.wait(5))
                    if replace_early:
                        self.offer_photo("lime")
                    else:
                        self.at += 30
                    self.k.tick()
                    self.assertEqual(self.k.stats.image(), baseline)
                finally:
                    release.set()
                self.k.web_board.future.result(timeout=5)
            self.k.tick()
            self.assertNotEqual(self.k.stats.image(), b"obsolete PNG")
            self.frame()

    def check_reminder_frame(self, size, coverage):
        self.k.settings = replace(SETTINGS, location_names=("lobby",), scan_nfc_reminder_coverage_percent=coverage)
        self.display.output = Mock(size=size)
        self.k.handle(("reader_connected", True))
        topic = "/floorplan/lobby"
        self.k.handle(("floorplan", MessagePreview.from_payload(topic, b"1", NOW, 0), b"1", True))
        with patch("welcomepi.render.randint", side_effect=lambda low, high: (low + high) // 2):
            web = self.frame()

        def clean(size):
            strip = lamp_strip(size, self.k.screen, self.k.variant, False, SETTINGS.insets, self.k.lamps)
            return render(size, self.k.screen, NOW, self.k.board_data, variant=self.k.variant,
                          insets=SETTINGS.insets, strip=strip)[0]

        self.assertIsNone(ImageChops.difference(web, clean(FULL_HD)).getbbox())
        physical, = self.display.output.present.call_args.args
        left, top, right, bottom = SETTINGS.insets
        w, h = size[0] - left - right, size[1] - top - bottom
        panel, (x, y) = self.k.visible_reminder
        self.assertAlmostEqual(100 * panel.width * panel.height / (w * h), coverage, delta=.2)
        self.assertEqual(ImageChops.difference(physical, clean(size)).getbbox(),
                         (x, y, x + panel.width, y + panel.height))

        # A lamp strip can overlap the center on a custom floorplan.
        band = Image.new("RGB", (w, 10), "red")
        self.k.strip_dirty = True
        with patch("welcomepi.app.lamp_strip", return_value=(band, (left, y))):
            self.k.tick()
        pixels, position = self.display.output.present_strip.call_args.args
        self.assertEqual(position, (left, y))
        self.assertEqual(pixels.getpixel((0, 0)), (255, 0, 0))
        self.assertEqual(pixels.crop((x - left, 0, x - left + panel.width, 10)).tobytes(),
                         physical.crop((x, y, x + panel.width, y + 10)).tobytes())
        self.k.set_board_rows("leaders", [("Volunteer", "2")])
        self.frame()
        restored, = self.display.output.present.call_args.args
        self.assertIsNone(ImageChops.difference(restored, clean(size)).getbbox())

    def test_scan_colors_stay_off_the_lan_and_full_paint_restores_normal_date(self):
        self.display.output = Mock(size=FULL_HD)
        baseline = self.frame()
        self.k.trusted, self.k.next_snapshot = True, 300
        request = Event()
        self.k.handle(("local_card", "FF", 0, "local PN532", request))
        self.k.tick()
        self.k.handle(("card_command", "FF", request, None))
        self.assertEqual(self.display.output.present_strip.call_count, 2)
        self.assertIsNone(ImageChops.difference(baseline, self.frame()).getbbox())
        self.display.output.present.assert_called_once()
        self.k.dirty = True
        self.k.tick()
        self.assertEqual(self.display.output.present.call_count, 2)
        physical, = self.display.output.present.call_args.args
        self.assertIsNone(ImageChops.difference(baseline, physical).getbbox())

    def test_reminder_on_full_hd_output_preserves_cache_and_strip(self):
        self.check_reminder_frame(FULL_HD, 20)

    def test_reminder_on_portrait_output_preserves_cache_and_strip(self):
        self.check_reminder_frame((480, 800), 60)

    def test_present_then_reuse_native_frame_and_render_dimmed_board_at_normal_intensity(self):
        self.display.output = Mock(size=FULL_HD)
        with patch("welcomepi.web_board.render", side_effect=AssertionError("Native board rendered twice")):
            normal = self.frame()
        physical, = self.display.output.present.call_args.args
        self.assertIsNone(ImageChops.difference(normal, physical).getbbox())
        self.at = 61
        self.k.set_board_rows("leaders", [("Public volunteer", "2")])
        bright = self.frame()
        dimmed, = self.display.output.present.call_args.args
        strip = lamp_strip(FULL_HD, Screen(0), self.k.variant, False, SETTINGS.insets, self.k.lamps)
        expected, _ = render(FULL_HD, Screen(0), self.k.wall(), self.k.board_data, variant=self.k.variant,
                             insets=SETTINGS.insets, strip=strip)
        self.assertIsNone(ImageChops.difference(bright, expected).getbbox())
        self.assertIsNotNone(ImageChops.difference(bright, dimmed).getbbox())

    def test_strip_respects_insets_on_headless_lan_board_portrait_hdmi_and_live_repaint(self):
        def check_frame(image, strip_on_top):
            self.assertEqual(image.getbbox(), (12, 7, image.width, image.height - 23))
            art, states = self.k.lamps
            width = image.width - 12  # The right edge explicitly overrides the global inset to zero.
            height = round(width / art.ratio)
            y = 7 if strip_on_top else image.height - 23 - height
            palette = DARK if strip_on_top else LIGHT
            expected = art.draw((width, height), palette.paper, palette.ink, states)
            self.assertEqual(image.crop((12, y, image.width, y + height)).tobytes(), expected.tobytes())

        topic = "/floorplan/wood"
        self.k.handle(("floorplan", MessagePreview.from_payload(topic, b"100", NOW, self.at), b"100", False))
        check_frame(self.frame(), strip_on_top=False)
        self.k.next_variant["board"] = 1
        self.display.output = Mock(size=(480, 800))
        check_frame(self.frame(), strip_on_top=True)
        physical, = self.display.output.present.call_args.args
        check_frame(physical, strip_on_top=True)

        self.k.handle(("floorplan", MessagePreview.from_payload(topic, b"purple", NOW, self.at), b"purple", False))
        check_frame(self.frame(), strip_on_top=True)
        self.display.output.present_strip.assert_called_once()
        band, position = self.display.output.present_strip.call_args.args
        self.assertEqual(position, (12, 7))
        updated = physical.copy()
        updated.paste(band, position)
        check_frame(updated, strip_on_top=True)

    def test_headless_start_portrait_disconnect_and_sleep_keep_generating_public_pages(self):
        self.k.set_board_rows("opportunities", [(f"Volunteer task {n}", "5 pts") for n in range(32)])
        def complete_public_read(name, *args):
            if name == "bounties":
                self.k.feed_cache[name].complete(self.at, {"opportunities": self.k.board_data["opportunities"], "tasks": []})
        self.k.submit.side_effect = complete_public_read
        first = self.frame()
        self.assertGreater(self.k.web_board.page_count, 1)
        self.at = 8
        second = self.frame()
        self.assertIsNotNone(ImageChops.difference(first, second).getbbox())
        self.at = 9
        self.display.output = Mock(size=(480, 800), angle=90)
        portrait = self.frame(PORTRAIT_HD)
        physical, = self.display.output.present.call_args.args
        self.assertEqual(physical.size, (480, 800))
        self.assertEqual(portrait.size, (1080, 1920))
        self.k.set_board_rows("recent", [("New", "10 AM")])
        self.display.output.present.side_effect = OSError("HDMI unplugged")
        with self.assertLogs("welcomepi.app", "WARNING"):
            self.frame(PORTRAIT_HD)
        self.display.output = None
        self.at = 4 * 3600
        self.frame(PORTRAIT_HD)
        self.assertEqual(self.k.screen.page, "sleep")
        self.assertEqual(self.k.web_board.variant, 1)
        reads = [call.args for call in self.k.submit.call_args_list if call.args[0] == "bounties"]
        self.assertEqual(len(reads), 1)  # LAN paging continues from the startup read.

    def test_failed_encoder_retries_and_serves_last_complete_image(self):
        self.frame()
        previous = self.k.stats.image()
        self.k.set_board_rows("leaders", [("Another volunteer", "3 pts")])
        with patch("welcomepi.web_board.encode_board", side_effect=OSError("PNG unavailable")):
            self.k.tick()
            with self.assertRaises(OSError):
                self.k.web_board.future.result(timeout=5)
            with self.assertLogs("welcomepi.web_board", "WARNING"):
                self.k.tick()
        self.assertIs(self.k.stats.image(), previous)
        self.at = 5
        self.frame()
        self.assertNotEqual(self.k.stats.image(), previous)
