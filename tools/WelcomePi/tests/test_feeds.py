from collections import Counter
from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
from io import BytesIO, StringIO
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from welcomepi import feeds
from welcomepi.app import Kiosk
from welcomepi.config import Settings
from welcomepi.logs import kiosk_logging
from test_kiosk import ManualExecutor


UTC = timezone.utc
NOW = datetime(2026, 12, 4, 14, tzinfo=UTC)
TOKEN = "a" * 64
URI = "https://members.example"
BOUNTIES = {"tasks": [{"title": "Sweep", "task_number": 4, "credit_value": 0.5, "description": "Clear floor",
                       "shop_name": "Wood", "prerequisite_tools": ["Lathe"]}],
            "opportunities": [{"title": "Open house", "credit_value": 2}]}


class FeedReads(TestCase):
    def test_public_and_authenticated_projections_include_empty_results(self):
        mongo = Mock()
        headers = (("X-Client", "welcome"),)
        with patch("welcomepi.feeds.portal.read_json", return_value=BOUNTIES) as public:
            self.assertEqual(feeds.read("bounties", NOW, mongo, URI, "", headers),
                             {"tasks": [("#4 Sweep", "0.5 pts · Clear floor · Wood · Requires Lathe")],
                              "opportunities": [("Open house", "2 pts")]})
            public.assert_called_once_with(URI + feeds.PATHS["bounties"], headers)
        with patch("welcomepi.feeds.station.request", return_value=[]) as station:
            self.assertEqual(feeds.read("events", NOW, mongo, URI, TOKEN, headers), [])
            station.assert_called_once_with(TOKEN, URI + feeds.PATHS["events"], custom_headers=headers)
            station.return_value = [{"name": "Casey E.", "lifetime_credits": 1.25}]
            self.assertEqual(feeds.read("leaders", NOW, mongo, URI, TOKEN), [("Casey E.", "1.25 pts")])
        self.assertEqual(mongo.mock_calls, [])

    def test_agenda_decodes_full_local_dates_across_both_dst_transitions(self):
        for start, hours in [(datetime(2026, 3, 8, 5, tzinfo=UTC), 23), (datetime(2026, 11, 1, 4, tzinfo=UTC), 25)]:
            end = start + timedelta(hours=hours)
            with self.subTest(start=start):
                row = lambda instant: {"name": "Class", "starts_at": instant.isoformat()}
                self.assertEqual(feeds.decode("events", [row(start), row(end - timedelta(minutes=1))], end - timedelta(seconds=1)),
                                 [("Class", "12:00 AM"), ("Class", "11:59 PM")])
                with self.assertRaises(ValueError):
                    feeds.decode("events", [row(end)], start)

    def test_unusable_or_unavailable_feed_uses_corresponding_mongo_reader(self):
        mongo = Mock()
        mongo.eventbrite.return_value = [("Earlier", "9:00 AM")]
        mongo.task_details.return_value = [("Task", "Description")]
        mongo.opportunities.return_value = [("Event", "2 pts")]
        mongo.leaderboard.return_value = [("Casey E.", "1.25 pts")]
        with patch("welcomepi.feeds.station.request") as station, patch("welcomepi.feeds.portal.read_json") as public:
            with self.assertLogs("welcomepi.feeds", "WARNING") as events:
                self.assertEqual(feeds.read("events", NOW, mongo, URI, ""), mongo.eventbrite.return_value)
                station.assert_not_called()
                public.assert_not_called()
                station.return_value = {"tasks": [], "opportunities": "bad"}
                self.assertEqual(feeds.read("bounties", NOW, mongo, URI, TOKEN),
                                 {"tasks": mongo.task_details.return_value, "opportunities": mongo.opportunities.return_value})
                mongo.opportunities.assert_called_once_with(None, NOW, 10)
                public.side_effect = TimeoutError()
                self.assertEqual(feeds.read("leaders", NOW, mongo, URI, ""), mongo.leaderboard.return_value)
                station.side_effect = ValueError("oversized")
                self.assertEqual(feeds.read("events", NOW, mongo, URI, TOKEN), mongo.eventbrite.return_value)
            self.assertEqual(len(events.records), 4)
            self.assertIn("missing", events.output[0])
            self.assertIn("TimeoutError", events.output[2])

    def test_every_fallback_and_database_failure_reach_each_log_once(self):
        for destination in ("local", "remote", "stderr"):
            with self.subTest(destination=destination):
                config = {"MLAB_URI": "stub", "LEDGER_URI": "stub", "MQTT_HOST": "broker", "WELCOMEPI_RAILS_TOKEN": TOKEN}
                if destination == "remote":
                    config.update(WELCOMEPI_SYSLOG_HOST="192.0.2.1", WELCOMEPI_SYSLOG_PORT="514")
                stderr = StringIO()
                error = HTTPError(URI, 403, "secret error " + TOKEN, {}, BytesIO(b"private response body"))
                mongo = Mock()
                mongo.leaderboard.side_effect = RuntimeError("private response body")
                with redirect_stderr(stderr), patch("welcomepi.logs.LOCAL_SYSLOG") as local, patch("welcomepi.logs.SysLogHandler") as sink:
                    local.is_socket.return_value = destination == "local"
                    with kiosk_logging(Settings.load(config)), patch("welcomepi.feeds.station.request", side_effect=error):
                        with self.assertRaises(RuntimeError):
                            feeds.read("leaders", NOW, mongo, URI, TOKEN)
                log = stderr.getvalue()
                self.assertEqual(log.count("HTTP 403"), 1)
                self.assertEqual(log.count("MongoDB fallback failed"), 1)
                if destination == "stderr":
                    sink.assert_not_called()
                else:
                    messages = [call.args[0].getMessage() for call in sink.return_value.handle.call_args_list]
                    self.assertEqual(sum("HTTP 403" in msg for msg in messages), 1)
                    self.assertEqual(sum("MongoDB fallback failed" in msg for msg in messages), 1)
                    log += str(messages)
                self.assertNotIn(TOKEN, log)
                self.assertNotIn("private response body", log)


class KioskFeedLifetimes(TestCase):
    def setUp(self):
        self.seconds = 0
        self.start = NOW
        self.fetches = Counter()
        self.payloads = {"leaders": [], "bounties": BOUNTIES, "events": []}
        self.request = patch("welcomepi.feeds.station.request", side_effect=self.fetch).start()
        self.addCleanup(patch.stopall)
        patch("welcomepi.app.render", return_value=(Mock(), 1)).start()
        patch("welcomepi.app.Artwork.load", side_effect=ValueError("test display")).start()

    def fetch(self, token, url, *, custom_headers):
        self.assertEqual(custom_headers, (("x-kiosk", "lobby"),))
        self.fetches[(token, url)] += 1
        feed = next(name for name, path in feeds.PATHS.items() if url.endswith(path))
        return self.payloads[feed]

    def kiosk(self, token):
        settings = Settings.load({"MLAB_URI": "stub", "LEDGER_URI": "stub", "MQTT_HOST": "broker", "RAILS_URI": URI,
                                  "WELCOMEPI_RAILS_TOKEN": token, "WELCOMEPI_RAILS_HTTP_HEADERS": "X-Kiosk:lobby"})
        display = Mock(output=None, lost_signal=False)
        display.probe.return_value = False
        mongo = Mock(station=None)
        kiosk = Kiosk(settings, mongo, Mock(), display, clock=lambda: self.seconds,
                      wall=lambda: self.start + timedelta(seconds=self.seconds))
        self.addCleanup(kiosk.close)
        kiosk.work.shutdown()
        kiosk.work = ManualExecutor()
        kiosk.web_board.worker.shutdown()
        kiosk.web_board.worker = ManualExecutor()
        return kiosk

    def tick(self, kiosk):
        kiosk.screen.last_activity = kiosk.last_display_activity = self.seconds
        kiosk.tick()

    def complete(self, kiosk, name):
        tag, future = next((tag, future) for (job, tag), future in kiosk.jobs.items() if job == name)
        try:
            value = future.run()
        except Exception as error:
            future.set_exception(error)
        else:
            future.set_result(value)
        kiosk.result(name, tag, future)

    def drain_feeds(self, kiosk):
        self.tick(kiosk)
        for name in feeds.PATHS:
            if any(job == name for job, tag in kiosk.jobs):
                self.complete(kiosk, name)

    def test_two_kiosks_fetch_once_each_per_lifetime_and_never_read_mongo_when_healthy(self):
        kiosks = [self.kiosk(token) for token in (TOKEN, "b" * 64)]
        for kiosk in kiosks:
            kiosk.feed_changed("eventbrite_events")
        for self.seconds in (0, 1, 59, 3599, 3600, 7199, 7200, 10800, 14400, 18000, 21599, 21600):
            for kiosk in kiosks:
                self.drain_feeds(kiosk)
        for kiosk in kiosks:
            for name, count in (("bounties", 7), ("leaders", 7), ("events", 2)):
                self.assertEqual(self.fetches[kiosk.settings.reservation_token, URI + feeds.PATHS[name]], count)
            self.assertEqual(kiosk.board_data["opportunities"], [("Open house", "2 pts")])
            for method in ("task_details", "opportunities", "leaderboard", "eventbrite"):
                getattr(kiosk.rails, method).assert_not_called()

    def test_bursts_discard_an_inflight_result_and_idle_changes_wait_for_wake(self):
        kiosk = self.kiosk(TOKEN)
        self.tick(kiosk)
        for topic in ("volunteer_tasks", "volunteer_events", "fix_tickets", "shops", "tools"):
            kiosk.feed_changed(topic)
            self.tick(kiosk)
        self.assertEqual(sum(job == "bounties" for job, tag in kiosk.jobs), 1)
        self.complete(kiosk, "bounties")
        self.assertIsNone(kiosk.feed_cache["bounties"].value)
        self.seconds = 14.99
        self.drain_feeds(kiosk)
        self.assertEqual(self.fetches[TOKEN, URI + feeds.PATHS["bounties"]], 1)
        self.seconds = 15
        self.drain_feeds(kiosk)
        self.assertEqual(self.fetches[TOKEN, URI + feeds.PATHS["bounties"]], 2)
        self.seconds = 4 * 3600
        kiosk.tick()
        self.assertTrue(kiosk.paused)
        for _ in range(3):
            kiosk.feed_changed("volunteer_tasks")
            kiosk.tick()
        self.assertNotIn("opportunities", kiosk.board_data)
        self.assertFalse(any(job == "bounties" for job, tag in kiosk.jobs))
        kiosk.screen.show("board", self.seconds)
        self.drain_feeds(kiosk)
        self.assertEqual(self.fetches[TOKEN, URI + feeds.PATHS["bounties"]], 3)

    def test_changes_during_and_after_a_failed_read_cannot_bypass_backoff(self):
        kiosk = self.kiosk(TOKEN)
        kiosk.rails.leaderboard.side_effect = OSError()
        self.request.side_effect = TimeoutError()
        self.tick(kiosk)
        for delay in (5, 10, 20, 40, 80, 160, 300, 300):
            kiosk.feed_changed("volunteer_credits")
            with self.assertLogs("welcomepi.feeds", "WARNING"):
                self.complete(kiosk, "leaders")
            self.assertEqual(kiosk.feed_cache["leaders"].due, self.seconds + delay)
            self.seconds += delay - 1
            kiosk.feed_changed("volunteer_credits")
            self.tick(kiosk)
            self.assertFalse(any(job == "leaders" for job, tag in kiosk.jobs))
            self.seconds += 1
            self.tick(kiosk)
        self.request.side_effect = self.fetch
        kiosk.feed_changed("volunteer_credits")
        self.complete(kiosk, "leaders")  # Obsolete success still requires a fresh read.
        self.assertIsNone(kiosk.feed_cache["leaders"].value)
        self.assertEqual(kiosk.feed_cache["leaders"].due, self.seconds + 15)
        self.seconds += 15
        self.tick(kiosk)
        self.complete(kiosk, "leaders")
        self.assertEqual(kiosk.feed_cache["leaders"].due, self.seconds + 3600)

    def test_manchester_midnight_refreshes_bounties_and_events_before_their_ttl(self):
        for midnight in (datetime(2026, 3, 9, 4, tzinfo=UTC), datetime(2026, 11, 2, 5, tzinfo=UTC)):
            with self.subTest(midnight=midnight):
                self.seconds = 0
                self.start = midnight - timedelta(seconds=30)
                kiosk = self.kiosk(TOKEN)
                kiosk.feed_changed("eventbrite_events")
                self.drain_feeds(kiosk)
                self.seconds = 30
                self.tick(kiosk)
                pending = {name for name, _ in kiosk.jobs if name in feeds.PATHS}
                self.assertEqual(pending, {"bounties", "events"})
                self.assertIsNone(kiosk.feed_cache["events"].value)
                self.assertEqual(kiosk.feed_cache["leaders"].value, [])

    def test_fallback_is_cached_and_failure_backs_off_then_recovers_via_rails(self):
        kiosk = self.kiosk(TOKEN)
        kiosk.rails.leaderboard.return_value = [("Local", "1 pt")]
        self.request.side_effect = TimeoutError()
        self.tick(kiosk)
        with self.assertLogs("welcomepi.feeds", "WARNING"):
            self.complete(kiosk, "leaders")
        self.assertEqual(kiosk.feed_cache["leaders"].due, 3600)
        self.seconds = 3600
        kiosk.rails.leaderboard.side_effect = OSError()
        self.tick(kiosk)
        with self.assertLogs("welcomepi.feeds", "WARNING"):
            self.complete(kiosk, "leaders")
        self.assertEqual(kiosk.board_data["leaders"], [("Temporarily unavailable", "")])
        self.seconds = 3604
        self.tick(kiosk)
        self.assertFalse(any(job == "leaders" for job, tag in kiosk.jobs))
        self.seconds += 1
        self.request.side_effect = self.fetch
        self.tick(kiosk)
        self.complete(kiosk, "leaders")
        self.assertEqual(kiosk.board_data["leaders"], [])
        self.assertEqual(kiosk.feed_cache["leaders"].due, self.seconds + 3600)
        self.assertEqual(kiosk.rails.leaderboard.call_count, 2)
