from datetime import datetime
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from welcomepi import iotplotter as iot
from welcomepi.config import Settings
from welcomepi.portal import NoRedirect
from welcomepi.state import EASTERN


HOUR = 3600
NOW = int(datetime(2026, 11, 1, 1, tzinfo=EASTERN, fold=0).timestamp())
GRAPHS = {"cards_read", "cards_member", "cards_invalid", "cards_unregistered", "eventbrite", "tasks",
          "checkins", "rates", "reservations", "impact", "skills", "busytimes", "workshopactivity",
          "tool", "wild", "floorplan"}


def settings(feed=" 123 ", key=" private-key "):
    return Settings.load(dict(MLAB_URI="stub", LEDGER_URI="stub", MQTT_HOST="broker",
                              IOTPLOTTER_FEED_ID=feed, IOTPLOTTER_API_KEY=key))


class Reporting(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.directory / "welcomepi-iotplotter-123.json"
        self.history = iot.History("123", "private-key", self.path, NOW)

    def test_blank_partial_and_invalid_credentials_never_start_worker(self):
        with patch.object(iot, "Reporter") as worker:
            for feed, key in [("", ""), ("  ", "key"), ("123", ""), ("1/2", "private-key"), ("123", "a\nb")]:
                self.assertIsNone(iot.start(settings(feed, key)))
            worker.assert_not_called()
            iot.start(settings())
            worker.assert_called_once_with("123", "private-key", None)
            worker.return_value.thread.start.assert_called_once()

    def test_runtime_directory_precedence_and_service_settings(self):
        xdg = self.directory / "xdg"
        xdg.mkdir()
        file = self.directory / "file"
        file.touch()
        env = {"RUNTIME_DIRECTORY": str(self.directory)}
        self.assertEqual(iot.cache_path("123", env), self.path)
        for value in ("", str(file), str(self.directory / "missing")):
            env["XDG_RUNTIME_DIR"] = value
            self.assertEqual(iot.cache_path("123", env), self.path)
        env["XDG_RUNTIME_DIR"] = str(xdg)
        self.assertEqual(iot.cache_path("123", env), xdg / self.path.name)
        with patch.object(Path, "is_dir", side_effect=[PermissionError, True]), self.assertLogs(iot.LOG):
            self.assertEqual(iot.cache_path("123", env), self.path)
        self.assertIsNone(iot.cache_path("123", {}))
        self.assertIsNone(iot.cache_path("123", {"RUNTIME_DIRECTORY": str(file)}))
        unit = (Path(__file__).parents[1] / "welcomepi.service").read_text().splitlines()
        for setting in ("RuntimeDirectory=welcomepi", "RuntimeDirectoryMode=0700", "RuntimeDirectoryPreserve=restart"):
            self.assertIn(setting, unit)

    def test_exact_graphs_https_and_distinct_repeated_local_hours(self):
        second = int(datetime(2026, 11, 1, 1, tzinfo=EASTERN, fold=1).timestamp())
        self.assertEqual(second, NOW + HOUR)
        with patch.object(iot, "build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value.status = 200
            self.history.record("cards_read", NOW)
            self.history.flush(second + 119, 0)
            opener.assert_not_called()
            self.history.record("wild", NOW)
            self.history.record("cards_read", second)
            self.history.record("cards_invalid", second)
            self.history.flush(second + HOUR + 120, 1)
            self.assertIsInstance(opener.call_args.args[0], NoRedirect)
            request, = opener.return_value.open.call_args.args
            self.assertEqual(opener.return_value.open.call_args.kwargs, {"timeout": 5})
            self.assertEqual(request.full_url, "https://iotplotter.com/api/v2/feed/123")
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(dict(request.header_items()), {"Api-key": "private-key", "Content-type": "application/json"})
            data = json.loads(request.data)["data"]
            self.assertEqual(set(data), GRAPHS)
            for name in GRAPHS:
                self.assertEqual(data[name], [
                    {"epoch": NOW, "value": int(name in ("cards_read", "wild"))},
                    {"epoch": second, "value": int(name in ("cards_read", "cards_invalid"))}])
            self.assertEqual(self.history.rows, {})
            self.assertEqual(json.loads(self.path.read_text())["hours"], {})

    def test_only_full_connected_hours_get_zeros_and_partial_activity_survives(self):
        self.history.record("connected", NOW + 1)
        self.history.record("disconnected", NOW + 2 * HOUR + 1)
        self.history.record("cards_read", NOW + 2 * HOUR)
        self.history.record("connected", NOW + 4 * HOUR + 1)
        with patch.object(iot, "publish", return_value=200) as post:
            self.history.flush(NOW + 5 * HOUR + 120, 60)
            self.assertEqual(post.call_args.args[2], {NOW + HOUR: {}, NOW + 2 * HOUR: {"cards_read": 1}})
            self.history.flush(NOW + 5 * HOUR + 180, 120)
            post.assert_called_once()

    def test_outage_resume_partial_hour_and_clear_acknowledged_history(self):
        self.history.record("cards_read", NOW)
        self.history.record("cards_read", NOW + HOUR)
        with patch.object(iot, "publish", side_effect=TimeoutError("private-key")), \
                self.assertLogs(iot.LOG) as logs:
            self.history.flush(NOW + HOUR + 120, 30)
        self.assertNotIn("private-key", str(logs.output) + self.path.read_text())
        restored = iot.History("123", "new-key", self.path, NOW + HOUR + 121)
        restored.record("cards_read", NOW + HOUR)
        with patch.object(iot, "publish", return_value=200) as post:
            restored.flush(NOW + HOUR + 130, 40)
            post.assert_called_once_with("123", "new-key", {NOW: {"cards_read": 1}})
        self.assertEqual(iot.restore(self.path, "123", NOW + HOUR + 140), {NOW + HOUR: {"cards_read": 2}})

    def test_error_preview_bounds_reflected_keys_and_falls_back_to_http_reason(self):
        key = "private-key"
        body = BytesIO(b"x" * (iot.DETAIL_BYTES - 3) + key.encode() + b"y" * 4096)
        with HTTPError("url", 400, "bad request", {}, body) as error:
            preview = iot.rejection_detail(error, key)
            self.assertTrue(preview.endswith("…"))
            self.assertNotIn("pri", preview)
            self.assertLessEqual(body.tell(), iot.DETAIL_BYTES + len(key))
        with HTTPError("url", 401, "rejected private-key", {}, BytesIO()) as error:
            self.assertEqual(iot.rejection_detail(error, key), "rejected [redacted]")
        with HTTPError("url", 503, "Unavailable", {}, BytesIO()) as error, \
                patch.object(error, "read", side_effect=TimeoutError):
            self.assertEqual(iot.rejection_detail(error, key), "Unavailable")

    def test_network_failure_reports_reason_without_reflecting_credentials(self):
        stats = Mock()
        history = iot.History("123", "private-key", None, NOW, stats)
        history.record("cards_read", NOW)
        with patch.object(iot, "publish", side_effect=OSError("offline private-key")), self.assertLogs(iot.LOG):
            history.flush(NOW + HOUR + 120, 0)
        stats.set_iotplotter.assert_called_with("123", NOW + HOUR + 120, "Upload failed (offline [redacted])")

    def test_transient_backoff_and_hourly_configuration_retry(self):
        self.history.record("cards_read", NOW)
        now = NOW + HOUR + 120
        with patch.object(iot, "publish", side_effect=[HTTPError("url", 429, "private-key", {}, None),
                                                     503, 401, 200]) as post, self.assertLogs(iot.LOG, "INFO") as logs:
            for tick in (0, 59, 60, 179, 180, 3779):
                self.history.flush(now, tick)
            self.assertEqual(post.call_count, 3)
            self.history.flush(now, 3780)
        self.assertNotIn("private-key", str(logs.output))
        self.assertIn("recovered", logs.output[-1])
        self.assertEqual(self.history.rows, {})

    def test_24_hour_limit_including_expiry_after_restart(self):
        for i in range(26):
            self.history.record("cards_read", NOW + i * HOUR)
        self.history.checkpoint()
        restored = iot.History("123", "key", self.path, NOW + 25 * HOUR)
        with self.assertLogs(iot.LOG), patch.object(iot, "publish", return_value=500):
            restored.flush(NOW + 25 * HOUR + 120, 10)
        self.assertEqual(set(restored.rows), {NOW + i * HOUR for i in range(1, 26)})

    def test_malformed_foreign_and_unknown_graph_caches_are_ignored(self):
        for content in ("{", "[]", '{"version":1,"feed":"123","hours":{"0":{"unknown":1}}}',
                        '{"version":1,"feed":"123","hours":{"0":{"cards_read":-1}}}'):
            self.path.write_text(content)
            with self.assertLogs(iot.LOG):
                self.assertEqual(iot.restore(self.path, "123", NOW), {})
        iot.save(self.path, "456", {NOW: {"cards_read": 2}})
        with self.assertLogs(iot.LOG):
            self.assertEqual(iot.restore(self.path, "123", NOW), {})

    def test_failed_atomic_replace_leaves_complete_cache_and_continues_in_memory(self):
        self.history.record("cards_read", NOW)
        self.history.checkpoint()
        self.history.record("cards_read", NOW)
        with patch.object(os, "replace", side_effect=PermissionError), self.assertLogs(iot.LOG):
            self.history.checkpoint()
        self.assertEqual(list(self.directory.iterdir()), [self.path])
        self.assertEqual(iot.restore(self.path, "123", NOW), {NOW: {"cards_read": 1}})
        self.assertIsNone(self.history.path)
        self.assertEqual(self.history.rows[NOW]["cards_read"], 2)

    def test_blocked_upload_does_not_block_taps_and_close_saves_new_counts(self):
        entered, release = Event(), Event()

        def publish(*args):
            entered.set()
            release.wait(5)
            return 200

        hour = iot.hour_start(time.time())
        iot.save(self.path, "123", {hour - 2 * HOUR: {"cards_read": 1}})
        with patch.dict(os.environ, XDG_RUNTIME_DIR=str(self.directory)), patch.object(iot, "publish", publish):
            reporter = iot.start(settings())
            try:
                reporter.reader(True, time.time())
                self.assertTrue(entered.wait(3))
                reporter.count("cards_read", hour)
                reporter.count("cards_member", hour)
            finally:
                release.set()
                reporter.close()
        self.assertFalse(reporter.thread.is_alive())
        self.assertEqual(iot.restore(self.path, "123", time.time()), {hour: {"cards_read": 1, "cards_member": 1}})
