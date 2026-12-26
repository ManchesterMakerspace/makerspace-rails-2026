from concurrent.futures import CancelledError, Future
from contextlib import redirect_stderr
from dataclasses import replace
from datetime import datetime, timedelta
from io import StringIO
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch
from urllib.error import HTTPError

from bson import ObjectId, json_util
from bson.timestamp import Timestamp
import mongomock

from PIL import Image

from welcomepi.app import Kiosk
from welcomepi.discovery import Place, Tool
from welcomepi.config import Settings
from welcomepi.data import RailsData, Skill
from welcomepi.directory import DirectoryRead, TOPIC
from welcomepi.display import Display
from welcomepi.impact import Metric, WeeklyImpact
from welcomepi.inputs import DoorFeed, start_mqtt, subscriptions
from welcomepi.ledger import Avatar, Details, Suggestion
from welcomepi.logs import kiosk_logging
from welcomepi.mqtt_receipt import MessagePreview
from welcomepi.reader import CardPresence, NDEF_COMMANDS, NDEF_INCOMPLETE
from welcomepi.recent import Checkin
from welcomepi.state import ApprovalScope, CardMatch, Directory, INFORMATION_SECONDS, Screen, UTC


NOW = datetime(2026, 11, 22, 15, tzinfo=UTC)


def records(first, uid, expiry=100000):
    person = {"_id": ObjectId(), "firstname": first, "status": "activeMember",
              "expirationTime": int(NOW.timestamp() + expiry) * 1000}
    card = {"_id": ObjectId(), "uid": uid, "member_id": person["_id"], "validity": "activeMember"}
    return person, card


def directory(*pairs):
    result = Directory()
    for person, card in pairs:
        result.update("members", "insert", person)
        result.update("cards", "insert", card)
    return result


class Transitions(unittest.TestCase):
    def setUp(self):
        self.pairs = [records("Mara", "01"), records("Lee", "02"), records("Jo", "03")]
        self.cache = directory(*self.pairs)
        self.mara, self.lee, self.jo = [self.cache.lookup(uid, NOW) for uid in ["01", "02", "03"]]
        self.s = Screen(0)

    def test_only_same_local_card_advances_the_member_sequence(self):
        for local in (True, False):
            screen = Screen(0)
            screen.scan(self.mara, local, 1)
            self.assertEqual(screen.page, "agenda")
            screen.scan(self.mara, False, 2)
            self.assertEqual(screen.page, "agenda")
            if not local:
                screen.scan(self.mara, True, 2.5)
                self.assertEqual(screen.page, "agenda")
            screen.scan(self.mara, True, 3)
            screen.scan(self.mara, False, 4)
            self.assertEqual(screen.page, "checkouts")
            screen.scan(self.mara, True, 5)
            self.assertEqual(screen.page, "details")
            screen.scan(self.mara, True, 6)
            self.assertEqual((screen.page, screen.member), ("board", None))

    def test_rapid_taps_wait_for_assignment_and_another_uid_starts_a_new_visit(self):
        signed = replace(self.mara, signed=True)
        self.s.scan(signed, True, 1)
        self.s.scan(signed, True, 2)
        self.assertEqual(self.s.waiting_taps, 1)
        self.s.set_scope(ApprovalScope(tools=frozenset(["lathe"])), 3)
        self.assertEqual(self.s.page, "details")
        self.s.scan(replace(signed, uid="09"), True, 4)
        self.assertEqual((self.s.page, self.s.member.uid, self.s.scope), ("agenda", "09", None))

    def test_board_member_sequence_uses_own_assignments(self):
        board = replace(self.mara, role="board_member")
        for scope, second in [(ApprovalScope(), "checkouts"), (ApprovalScope(frozenset(["wood"])), "details"),
                              (ApprovalScope(assignment_verified=False), "details")]:
            screen = Screen(0)
            screen.scan(board, True, 1)
            screen.set_scope(scope, 2)
            screen.scan(board, True, 3)
            self.assertEqual(screen.page, second)

    def test_newest_door_arrival_handoff_and_local_preemption(self):
        self.s.scan(self.mara, True, 1)
        self.s.scan(self.mara, True, 5)
        self.s.scan(self.lee, False, 20)
        self.s.scan(self.mara, True, 22)
        self.assertEqual((self.s.page, self.s.pending), ("details", self.lee))
        self.s.scan(self.jo, False, 33)
        self.s.tick(34.99, NOW)
        self.assertEqual(self.s.member, self.mara)
        self.s.tick(35, NOW)
        self.assertEqual((self.s.page, self.s.member, self.s.last_activity), ("agenda", self.jo, 33))
        self.s.scan(self.jo, True, 40)
        self.s.scan(self.lee, False, 41)
        self.s.scan(self.mara, True, 42)
        self.assertEqual((self.s.page, self.s.member, self.s.pending), ("agenda", self.mara, None))

    def test_local_dismissal_discards_waiting_arrivals(self):
        self.s.scan(self.mara, True, 0)
        self.s.scan(self.mara, True, 2)
        self.s.scan(self.lee, False, 24)
        self.s.scan(self.mara, True, 25)
        self.s.scan(self.mara, True, 26)
        self.s.tick(90, NOW)
        self.assertEqual((self.s.page, self.s.member, self.s.pending), ("board", None, None))

    def test_idle_cutoffs_from_last_input_and_wake(self):
        self.s.scan(self.mara, True, 7)
        self.s.tick(126.99, NOW)
        self.assertEqual(self.s.page, "agenda")
        self.s.tick(127, NOW)
        self.assertEqual(self.s.page, "board")
        self.s.tick(14406.99, NOW)
        self.assertEqual(self.s.page, "board")
        self.s.tick(14407, NOW)
        self.assertEqual(self.s.page, "sleep")
        self.s.scan(self.lee, False, 14408)
        self.assertEqual((self.s.page, self.s.member), ("agenda", self.lee))

    def test_reassignment_invalidates_pending_and_current_page(self):
        self.s.scan(self.mara, True, 1)
        self.s.scan(self.mara, True, 2)
        self.s.scan(self.lee, False, 3)
        self.cache.update("cards", "update", {**self.pairs[1][1], "member_id": self.jo.member_id})
        self.s.reconcile(self.cache, NOW, 4)
        self.assertIsNone(self.s.pending)
        self.cache.update("members", "update", {**self.pairs[0][0], "status": "suspended"})
        self.s.reconcile(self.cache, NOW, 5)
        self.assertEqual(self.s.page, "board")
        self.assertEqual(self.s.last_activity, 3)


class Inputs(unittest.TestCase):
    def test_skills_notices_only_forward_fresh_checkout_metadata(self):
        feed = DoorFeed()
        checkout = ObjectId()
        for op in ("insert", "update", "replace", "delete"):
            topic = f"tool_checkouts/{op}"
            body = json_util.dumps({"document": {"_id": checkout, "member_id": ObjectId(), "request_note": "private"}})
            for retained, age in ((False, 0), (True, 0), (False, 120), (False, -11)):
                message = f"{op} {int(NOW.timestamp()) - age} {body}".encode()
                event = feed.message(topic, message, retained, NOW, 8)
                expected = None if retained or age else ("information_change", "tool_checkouts", 8, op, checkout)
                self.assertEqual(event, expected)

    def test_held_tag_requires_removal_and_preserves_uid(self):
        presence = CardPresence()
        uid = bytes.fromhex("0004B103").hex().upper()
        sequence = [(uid, 1), (uid, 4), (None, 4.1), (uid, 4.2), (None, 5), (uid, 5.1)]
        self.assertEqual([presence.observe(tag, at) for tag, at in sequence], [uid, None, None, None, None, uid])

    def test_real_publisher_envelope_and_replay_guards(self):
        feed = DoorFeed()
        epoch = int(NOW.timestamp())
        doc = {"_id": ObjectId(), "uid": "00AB", "timeOf": NOW, "holder": "Unverified",
               "where": "Workshop door"}
        def msg(document=doc, published=epoch):
            return f'insert {published} {{"document": {json_util.dumps(document)} }}'.encode()
        # Retained/old records can update history without waking a screen.
        for packet, retained, reason in ((msg(), True, "retained"), (msg(published=epoch-121), False, "stale"),
                                         (msg({**doc, "timeOf": epoch-121}), False, "stale"),
                                         (msg(published=epoch+11), False, "future")):
            with self.assertLogs("welcomepi.inputs", "DEBUG") as logs:
                self.assertFalse(feed.message("checkins/insert", packet, retained, NOW, 8)[-1])
            self.assertEqual([r.levelname for r in logs.records], ["DEBUG", "WARNING"])
            self.assertIn(reason, logs.output[-1])
        kind, record, at, topic, fresh = feed.message("checkins/insert", msg(), False, NOW, 8)
        self.assertEqual((kind, record.uid, record.at, record.location, at, topic, fresh),
                         ("checkin", "00AB", NOW, "Workshop door", 8, "checkins/insert", True))
        with self.assertLogs("welcomepi.inputs", "WARNING") as logs:
            self.assertFalse(feed.message("checkins/insert", msg(), False, NOW, 9)[-1])
        self.assertIn("duplicate", logs.output[0])
        self.assertEqual(feed.message("checkins/insert", msg({**doc, "_id": "other", "where": None}),
                                      False, NOW, 9)[1].location, "blank:")
        member = {"_id": ObjectId(), "firstname": "Test", "otp_secret_encrypted": "discard"}
        batch = {"generation": "g", "after": 0, "revision": 1,
                 "changes": [{"collection": "members", "id": member["_id"], "record": member}]}
        packet = b"update 1 " + json_util.dumps({"document": batch}).encode()
        event = feed.message(TOPIC, packet, False, NOW, 0)
        self.assertEqual(event[-1], [("members", "replace", {"_id": member["_id"], "firstname": "Test"})])
        self.assertEqual(feed.message("members/insert", msg(member), False, NOW, 0)[3],
                         {"_id": member["_id"], "firstname": "Test"})
        self.assertEqual(feed.message(TOPIC, packet, True, NOW, 0), ("resync",))

    def test_station_bridge_formats_only_emit_invalidation_metadata(self):
        settings = Settings.load({"MLAB_URI": "stub", "LEDGER_URI": "stub", "MQTT_HOST": "broker"})
        operations = ("changed", "insert", "update", "replace", "delete")
        topics = [(f"welcomepi_stations/{op}", 2) for op in operations]
        self.assertTrue(set(topics).isdisjoint(subscriptions(settings)))
        settings = replace(settings, reservation_token="unit-test", floorplan_topics=("#",), snapshot_topics=("#",))
        self.assertTrue(set(topics).issubset(subscriptions(settings)))
        emit, stats = Mock(), Mock()
        with patch("welcomepi.inputs.mqtt.Client") as factory:
            factory.return_value.loop_start.return_value = 0
            client = start_mqtt(settings, emit, stats)
        station_id = ObjectId()
        for op in operations:
            doc = {"_id": station_id}
            if op in ("insert", "update", "replace"):
                doc.update(revision=4, token_digest="private", grants=["private"])
            message = SimpleNamespace(topic=f"welcomepi_stations/{op}", retain=False,
                                      payload=f'{op} 1 {json_util.dumps({"document": doc})}'.encode())
            client.on_message(client, None, message)
            args = (4,) if op == "update" else ()
            emit.assert_called_once_with("station_changed", str(station_id), *args)
            emit.reset_mock()
            message.retain = True
            client.on_message(client, None, message)
            emit.assert_not_called()
        for payload in (b'update 1 {"document":null}', b'update 1 {"document":{"name":"private"}}',
                        b'insert 1 {"document":{"_id":"other"}}'):
            client.on_message(client, None, SimpleNamespace(topic="welcomepi_stations/update",
                                                            retain=False, payload=payload))
        emit.assert_not_called()
        stats.unparsed.assert_not_called()

    def test_subscribe_ack_before_trusting_cache_and_malformed_event(self):
        settings = Settings.load({"MLAB_URI": "stub", "LEDGER_URI": "stub", "MQTT_HOST": "broker"})
        emit = Mock()
        with patch("welcomepi.inputs.mqtt.Client") as factory:
            factory.return_value.loop_start.return_value = 0
            factory.return_value.subscribe.return_value = (0, 1)
            client = start_mqtt(settings, emit)
        self.assertIs(client, factory.return_value)
        client.on_connect(client, None, None, 0)
        topics = subscriptions(settings)
        client.subscribe.assert_called_once_with(topics)
        emit.assert_not_called()
        client.on_subscribe(client, None, 1, [2] * len(topics))
        emit.assert_called_once_with("subscribed")
        with self.assertLogs("welcomepi.inputs"):
            client.on_message(client, None, SimpleNamespace(topic=TOPIC, retain=False,
                              payload=b'update 1 {"document":{"_id":{"$oid":"oops"}}}'))
        self.assertEqual(emit.call_args.args, ("resync",))
        reader_topic = "activity/checkins/activeMember/A0B1C2"
        with self.assertLogs("welcomepi.inputs", "DEBUG") as logs:
            client.on_message(client, None, SimpleNamespace(topic=reader_topic, retain=False,
                              payload=b'processed 1700000000 {"uid":"FF0001","_id":{"$oid":"invalid"}}'))
        self.assertEqual([r.levelname for r in logs.records], ["DEBUG", "WARNING"])
        for line in logs.output:
            self.assertIn(reader_topic, line)
            self.assertNotIn("FF0001", line)


class ManualExecutor:
    """Keep I/O in flight until the test chooses the completion order."""
    def submit(self, fn, *args):
        future = Future()
        future.run = lambda: fn(*args)
        return future

    def shutdown(self, **kwargs):
        pass


class Controller(unittest.TestCase):
    def setUp(self):
        self.at = 0
        self.clock = lambda: self.at
        self.pairs = [records("Mara", "AA"), records("Lee", "BB")]
        self.cache = directory(*self.pairs)
        self.display = Mock()
        self.display.probe.return_value = False
        self.display.lost_signal = False
        self.display.output.size = (800, 480)
        self.frames = []
        self.page_count = 1
        self.renderer = patch("welcomepi.app.render", side_effect=self.render)
        self.renderer.start()
        self.addCleanup(self.renderer.stop)
        settings = Settings.load({"MLAB_URI": "stub", "LEDGER_URI": "stub", "MQTT_HOST": "broker",
                                  "WELCOMEPI_LOCATION_PATTERNS": '["^Door A$"]'})
        self.k = Kiosk(settings, Mock(), Mock(), self.display,
                       clock=self.clock, wall=lambda: NOW + timedelta(seconds=self.at))
        self.addCleanup(self.k.close)
        self.k.work.shutdown()
        self.k.identity_work.shutdown()
        self.k.work = self.k.identity_work = ManualExecutor()
        self.k.web_board.worker.shutdown()
        self.k.web_board.worker = ManualExecutor()
        self.k.tick()

    def render(self, size, screen, now, data, page, *, variant, dimmed, insets, stroke, information_layout, strip,
               qr_bounds=None, date_labels=None, tap_badges=None):
        self.frames.append(SimpleNamespace(page=screen.page, member=screen.member, greeting=screen.greeting,
                                           record_first=screen.record_first, data=dict(data), jobs=list(self.k.jobs),
                                           number=page, variant=variant, dimmed=dimmed))
        return Mock(), self.page_count

    def finish(self, name, value=None, error=None, tag=None, known=False):
        if tag is None and (name, self.k.screen_tag()) in self.k.jobs:
            tag = self.k.screen_tag()
        tag = next(t for n, t in self.k.jobs if n == name) if tag is None else tag
        future = self.k.jobs[(name, tag)]
        if error:
            future.set_exception(error)
        else:
            if name == "lookup":
                match = CardMatch.LINKED if known or value is not None else CardMatch.ABSENT
                value = value, match
            if name == "snapshot" and isinstance(value, Directory):
                value = DirectoryRead("test", 0, value, [], int(self.k.wall().timestamp()))
            future.set_result(value)
        while not self.k.events.empty():
            self.k.handle(self.k.events.get_nowait())
        self.k.tick()

    def scan(self, uid, local=True):
        self.at += 1
        source = "local PN532 I2C /dev/i2c-1@0x24" if local else "MQTT checkins/insert (Door A)"
        self.k.handle(("scan", uid, local, self.at, source))
        self.k.tick()

    def named_checkin(self, name, uid="", member_id=None):
        frame_count = len(self.frames)
        record = Checkin(self.k.wall(), uid=uid, name=name, location="Door A", member_id=member_id)
        self.k.handle(("checkin", record, self.at, "activity/checkins/activeMember/reader-A", True))
        self.k.tick()
        self.assertGreater(len(self.frames), frame_count, "The first-name greeting was not displayed")
        return self.frames[frame_count]

    def test_audit_each_scan_with_verified_full_name_and_reader(self):
        self.pairs[0][0]["lastname"] = "Example"
        self.preload()
        with self.assertLogs("welcomepi.app", level="INFO") as log:
            self.scan("AA")
            self.scan("AA", False)
            self.scan("UNKNOWN")
            self.finish("lookup", None)
        info = [r.getMessage() for r in log.records if r.levelname == "INFO" and "Card scan" in r.getMessage()]
        self.assertEqual(info, ["Card scan at local PN532 I2C /dev/i2c-1@0x24, member Mara Example",
                                "Card scan at MQTT checkins/insert (Door A), member Mara Example",
                                "Card scan at local PN532 I2C /dev/i2c-1@0x24, member unknown"])
        warnings = [r.getMessage() for r in log.records if r.levelname == "WARNING"]
        self.assertEqual(len(warnings), 1)
        self.assertIn("No valid member found at local PN532 I2C", warnings[0])
        self.assertNotIn("UNKNOWN", str(log.output))

    def test_pending_scans_each_logged_once_on_reassignment_or_database_timeout(self):
        from pymongo.errors import ServerSelectionTimeoutError
        with self.assertLogs("welcomepi.app", level="INFO") as log:
            self.scan("AA")
            self.scan("AA", False)
            old_tag = next(t for n, t in self.k.jobs if n == "lookup")
            self.k.handle(("change", "cards", "update", self.pairs[0][1]))
            self.finish("lookup", self.cache.lookup("AA", NOW), tag=old_tag)
            self.scan("BB")
            self.finish("lookup", error=ServerSelectionTimeoutError("test-db:27017 timed out"))
        self.assertEqual(sum(r.getMessage().startswith("Card scan") for r in log.records), 2)
        self.assertEqual(sum(r.levelname == "WARNING" for r in log.records), 3)
        self.assertIn("MongoDB lookup failed: ServerSelectionTimeoutError: test-db:27017 timed out",
                      next(r.getMessage() for r in log.records if r.levelname == "ERROR"))
        self.assertNotIn("Mara", str(log.output))

    def preload(self):
        self.k.handle(("subscribed",))
        self.k.tick()
        self.finish("snapshot", self.cache)

    def local_card(self, uid):
        permission = Event()
        self.k.handle(("local_card", uid, self.at, "local PN532", permission))
        return permission

    def show_date(self):
        self.renderer.stop()
        self.k.dirty = True
        self.k.tick()
        self.display.output.reset_mock()

    def date_colors(self):
        colors = []
        for call in self.display.output.present_strip.call_args_list:
            tile, _ = call.args
            _, (r, _, b) = max(tile.getcolors(65536), key=lambda pair: abs(pair[1][0] - pair[1][2]))
            self.assertGreater(abs(r - b), 80)
            colors.append("blue" if b > r else "red")
        return colors

    def test_local_tap_feedback_waits_for_ndef_and_ignores_older_lookups(self):
        self.show_date()
        first = self.local_card("CC")
        self.assertEqual(self.date_colors(), ["blue"])
        self.finish("lookup", None)
        self.assertTrue(first.is_set())
        self.assertEqual(self.date_colors(), ["blue"])
        self.k.handle(("card_command", "CC", first, "rates"))
        second = self.local_card("DD")
        self.finish("verify_command", error=TimeoutError())
        self.assertEqual(self.date_colors(), ["blue", "blue"])
        self.finish("lookup", None)
        self.k.handle(("card_command", "DD", second, None))
        self.assertEqual(self.date_colors(), ["blue", "blue", "red"])
        self.display.output.present.assert_not_called()
        self.k.dirty = True
        self.k.tick()
        self.display.output.present.assert_called_once()
        self.scan("AA", local=False)
        self.finish("lookup", error=OSError())
        self.assertEqual(self.date_colors(), ["blue", "blue", "red"])

    def test_local_scan_feedback_on_invalid_member_request_error_removal_and_hold(self):
        self.show_date()
        self.local_card("AA")
        self.finish("lookup", known=True)
        self.local_card("BB")
        self.finish("lookup", error=TimeoutError())
        request = self.local_card("CC")
        self.finish("lookup", None)
        self.k.handle(("card_command", "CC", request, "rates"))
        self.finish("verify_command", error=TimeoutError())
        removed = self.local_card("DD")
        self.k.handle(("card_removed", removed))
        self.finish("lookup", None)
        self.assertFalse(removed.is_set())
        self.k.handle(("subscribed",))
        self.k.tick()
        self.finish("snapshot", error=HTTPError("https://station.example", 403, "", {}, None))
        self.local_card("AA")
        self.assertEqual(self.date_colors(), ["blue", "red"] * 5)

    def test_successful_local_member_and_ndef_are_blue_without_a_false_rejection(self):
        self.preload()
        self.show_date()
        self.local_card("AA")
        self.assertEqual(self.date_colors(), ["blue"])
        self.k.tick()
        self.assertTrue(self.k.screen.greeting)
        self.information_card("CC", "rates")
        self.assertEqual(self.date_colors(), ["blue", "blue"])
        self.information_card("DD", "skills")
        self.assertIsNone(self.k.visible_date)
        self.display.output.reset_mock()
        request = self.local_card("EE")
        self.k.tick()
        self.k.handle(("card_command", "EE", request, None))
        self.display.output.present_strip.assert_not_called()

    def information_card(self, uid, command):
        permission = self.local_card(uid)
        if not permission.is_set():
            self.assertTrue(any(name == "lookup" for name, _ in self.k.jobs))
            self.finish("lookup", None)
        self.assertTrue(permission.is_set())
        self.k.handle(("card_command", uid, permission, command))
        if any(name == "verify_command" for name, _ in self.k.jobs):
            self.finish("verify_command", (None, CardMatch.ABSENT))
        self.k.tick()
        self.assertEqual((self.k.screen.page, self.k.screen.info_uid), (command, uid))
        return permission

    def test_quiet_stripe_waits_30_minutes_and_mqtt_bursts_share_one_refresh(self):
        self.k.settings = replace(self.k.settings, reservation_shops=("wood",), dim_after_minutes=60)
        self.k.tick()
        self.finish("stripe", [])
        self.at = 1799
        self.k.tick()
        self.assertFalse(any(name == "stripe" for name, _ in self.k.jobs))
        self.at = 1800
        self.k.tick()
        self.assertTrue(any(name == "stripe" for name, _ in self.k.jobs))
        for _ in range(3):
            self.k.handle(("information_change", "reservations", self.at))
        self.finish("stripe", [])
        self.at += 14.99
        self.k.tick()
        self.assertFalse(any(name == "stripe" for name, _ in self.k.jobs))
        self.at = 1815
        self.k.tick()
        self.assertEqual(sum(name == "stripe" for name, _ in self.k.jobs), 1)
        self.finish("stripe", [])
        self.assertFalse(any(name == "stripe" for name, _ in self.k.jobs))

    def test_mqtt_changes_and_reconnects_cannot_shorten_a_failed_station_retry(self):
        self.preload()
        self.k.station = Mock(metadata=None, online=True)
        self.k.tick()
        self.k.handle(("information_change", "members", self.at))
        self.at = 2
        self.finish("station", error=TimeoutError())  # An invalidated read still failed.
        for self.at in (3, 15, 60, 61.99):
            self.k.handle(("station_changed", "mine"))
            self.k.handle(("information_change", "reservations", self.at))
            self.k.handle(("subscribed",))
            self.k.tick()
            self.assertFalse(any(name == "station" for name, _ in self.k.jobs))
        self.at = 62
        self.k.tick()
        self.finish("station", error=OSError())
        self.at = 121
        self.k.handle(("information_change", "tools", self.at))
        self.k.tick()
        self.assertFalse(any(name == "station" for name, _ in self.k.jobs))
        self.at = 122
        self.k.tick()
        self.assertIn(("station", (self.k.stripe_revision,)), self.k.jobs)

    def test_agenda_changes_to_the_same_section_wait_for_one_followup(self):
        self.preload()
        self.scan("AA")
        self.finish("reservations", [])
        self.at = 20
        self.k.handle(("information_change", "reservations", self.at))
        self.k.tick()
        self.finish("reservations", [])
        key = ("reservations", self.k.screen_tag())
        for self.at in (21, 25, 34.99):
            self.k.handle(("information_change", "reservations", self.at))
            self.k.tick()
            self.assertNotIn(key, self.k.jobs)
        self.at = 35
        self.k.tick()
        self.assertIn(key, self.k.jobs)
        self.finish("reservations", [])
        self.at = 60
        self.k.tick()
        self.assertNotIn(key, self.k.jobs)

    def test_quiet_personal_agenda_only_refreshes_changed_section(self):
        self.preload()
        self.local_card("AA")
        self.k.tick()
        for name in ("reservations", "events", "opportunities"):
            self.finish(name, [])
        self.at += 20
        self.k.tick()
        self.assertFalse(any((n, self.k.screen_tag()) in self.k.jobs for n in ("reservations", "events", "opportunities")))
        self.k.handle(("information_change", "eventbrite_events", self.at))
        self.k.tick()
        self.assertTrue(any(n == "events" for n, _ in self.k.jobs))
        self.assertFalse(any(n == "reservations" for n, _ in self.k.jobs))

    def test_station_notices_refresh_matching_station_and_preserve_scan_on_guard_update(self):
        self.k.station = SimpleNamespace(online=True, metadata={"id": "mine", "revision": 3})
        self.k.set_attendance_enabled(True)
        self.k.stripe_due = 100
        self.k.handle(("station_changed", "other", 4))
        self.k.handle(("station_changed", "mine", 3))
        self.assertEqual(self.k.stripe_due, 100)
        self.assertTrue(self.k.attendance.online)
        for notice in (("station_changed", "mine", 4), ("station_changed", "mine")):
            self.k.stripe_due = 100
            self.k.handle(notice)
            self.assertEqual(self.k.stripe_due, 0)
            self.assertFalse(self.k.attendance.online)

    def test_reservation_confirmation_in_either_physical_scan_order(self):
        self.preload()
        self.k.settings = replace(self.k.settings, reservation_shops=("wood",), reservation_token="unit-test")
        self.k.attendance.settings = self.k.settings
        self.k.set_attendance_enabled(True)
        row = {"resource": "Wood · Lathe", "endAt": "2026-11-22T16:00:00Z"}
        for member_first, action, heading in [(True, "check_in", "You have Checked In"),
                                             (False, "check_out", "You have Checked Out")]:
            self.at += 1
            if not member_first:
                self.information_card("CC", "reservations")
            self.local_card("AA")
            self.finish("attendance_preview", {"action": action, "confirmationToken": "one-action",
                                               "reservations": [row], "blocked": []})
            if member_first:
                self.assertIn("Scan the Reservations card", self.k.attendance.notice[0])
                self.information_card("CC", "reservations")
            self.assertIsNone(self.k.attendance.notice)
            self.finish("attendance_confirm", {"action": action, "reservations": [row], "blocked": []})
            self.assertEqual(self.k.attendance.notice[0], heading)
            self.assertIn("Wood · Lathe", self.k.attendance.notice[1][0])
            self.assertIn("11:00 AM EST", self.k.attendance.notice[1][0])
            self.assertNotIn(heading, str(self.k.board_data))
            self.at += 8
            self.k.tick()
            self.assertIsNone(self.k.attendance.notice)

    def test_expired_or_interrupted_pair_and_failed_commit_cannot_confirm(self):
        self.preload()
        self.k.settings = replace(self.k.settings, reservation_shops=("wood",), reservation_token="unit-test")
        self.k.attendance.settings = self.k.settings
        self.k.set_attendance_enabled(True)
        self.information_card("CC", "reservations")
        self.at += 31
        self.local_card("AA")
        self.finish("attendance_preview", {"action": "check_in", "confirmationToken": "one-action",
                                           "reservations": [{"resource": "Wood"}]})
        self.assertFalse(any(name == "attendance_confirm" for name, _ in self.k.jobs))
        self.information_card("DD", "rates")
        self.information_card("CC", "reservations")
        self.assertFalse(any(name == "attendance_confirm" for name, _ in self.k.jobs))
        self.local_card("AA")
        self.finish("attendance_preview", {"action": "check_in", "confirmationToken": "new-action",
                                           "reservations": [{"resource": "Wood"}]})
        self.finish("attendance_confirm", error=OSError("offline"))
        self.assertIn("could not be confirmed", self.k.attendance.notice[0])

    def test_second_card_at_deadline_can_finish_its_preview_after_the_deadline(self):
        self.preload()
        self.k.settings = replace(self.k.settings, reservation_tools=("saw",), reservation_token="unit-test")
        self.k.attendance.settings = self.k.settings
        self.k.set_attendance_enabled(True)
        self.information_card("CC", "reservations")
        self.at += 30
        self.local_card("AA")
        self.at += 2
        self.finish("attendance_preview", {"action": "check_out", "confirmationToken": "checkout",
                                           "reservations": [{"resource": "Saw"}]})
        self.assertTrue(any(name == "attendance_confirm" for name, _ in self.k.jobs))

    def test_impact_card_spotlights_for_a_full_minute_independently_of_pages_and_reads(self):
        self.preload()
        self.page_count = 2
        self.k.rails.impact_counts.return_value = {Metric.TOOL_SIGNOFFS: 3, Metric.VOLUNTEER_POINTS: 9}
        self.k.ledger.impact_counts.return_value = {Metric.KUDOS: 2}
        with patch.object(self.k.work, "submit", wraps=self.k.work.submit) as submitted:
            self.information_card("CC", "impact")
        read, *args = submitted.call_args.args
        self.at = 10  # The first query completes after the card was scanned.
        self.finish("information", read(*args))
        self.assertEqual(self.k.data["spotlight"], Metric.TOOL_SIGNOFFS)
        self.at = 18
        self.k.tick()
        self.assertEqual((self.frames[-1].number, self.frames[-1].data["spotlight"]), (1, Metric.TOOL_SIGNOFFS))

        self.at = 40
        self.k.handle(("information_change", "volunteer_credits", self.at))
        self.k.tick()
        self.finish("information", WeeklyImpact({Metric.TOOL_SIGNOFFS: 4, Metric.VOLUNTEER_POINTS: 10, Metric.KUDOS: 3}))
        key = ("information", self.k.screen_tag())
        for at, expected in [(69.99, Metric.TOOL_SIGNOFFS), (70, Metric.VOLUNTEER_POINTS),
                             (130, Metric.KUDOS), (190, Metric.TOOL_SIGNOFFS)]:
            self.at = at
            self.k.tick()
            self.assertEqual(self.k.data["spotlight"], expected)
            self.assertNotIn(key, self.k.jobs)
        self.assertEqual(self.k.screen.entered, 0)
        self.at = INFORMATION_SECONDS
        self.k.tick()
        self.assertEqual(self.k.screen.page, "board")

    def test_impact_handles_disappearing_and_single_metrics_and_dismisses_during_refresh(self):
        self.preload()
        self.information_card("CC", "impact")
        self.finish("information", WeeklyImpact({Metric.VOLUNTEER_POINTS: 1, Metric.TOURS: 2}))
        self.at = 20
        self.k.handle(("information_change", "volunteer_credits", self.at))
        self.k.tick()
        self.finish("information", WeeklyImpact({Metric.TOURS: 2}, ("Ledger",)))
        self.assertEqual(self.k.data["spotlight"], Metric.TOURS)
        self.at = 80
        self.k.tick()
        self.assertEqual(self.k.data["spotlight"], Metric.TOURS)

        self.k.handle(("information_change", "volunteer_tasks", self.at))
        self.k.tick()
        self.finish("information", WeeklyImpact({}))
        self.assertNotIn("spotlight", self.k.data)
        self.at = 100
        self.k.handle(("information_change", "volunteer_events", self.at))
        self.k.tick()
        tag = self.k.screen_tag()
        self.k.jobs["information", tag].set_running_or_notify_cancel()
        arrival = Checkin(self.k.wall(), name="Sample", location="Side door")
        self.k.handle(("checkin", arrival, self.at, "checkins/insert", True))
        self.finish("information", WeeklyImpact({Metric.EVENTS: 1}), tag=tag)
        self.assertEqual(self.k.screen.page, "board")
        self.assertNotIn("information", self.k.data)
        self.information_card("DD", "impact")
        self.local_card("EE")
        self.assertEqual(self.k.screen.page, "board")

    def test_information_card_wakes_and_pages_until_absolute_deadline(self):
        self.preload()
        self.at = 4 * 3600
        self.k.tick()
        self.assertEqual(self.k.screen.page, "sleep")
        self.page_count = 3
        self.information_card("CC", "rates")
        self.assertFalse(self.k.dimmed)
        self.finish("information", [("Rate", "Description")])
        self.at += 8
        self.k.tick()
        self.assertEqual(self.frames[-1].number, 1)
        entered = self.k.screen.entered
        self.at = entered + 299
        self.k.tick()
        self.assertNotIn(("information", self.k.screen_tag()), self.k.jobs)
        self.at = entered + 300
        self.k.tick()
        self.assertIn(("information", self.k.screen_tag()), self.k.jobs)
        self.finish("information", [])
        self.at = entered + INFORMATION_SECONDS - 0.01
        self.assertFalse(self.local_card("CC").is_set())
        self.k.tick()
        self.assertEqual((self.k.screen.page, self.k.screen.entered), ("rates", entered))
        self.at = entered + INFORMATION_SECONDS
        self.k.tick()
        self.assertEqual((self.k.screen.page, self.k.screen.info_uid), ("board", None))

    def test_configured_interval_and_coalesced_changes_only_reload_the_active_list(self):
        self.k.settings = replace(self.k.settings, information_refresh_seconds=90)
        self.preload()
        self.information_card("CC", "rates")
        key = ("information", self.k.screen_tag())
        self.finish("information", [])
        self.at = 89
        self.k.handle(("information_change", "eventbrite_events", self.at))
        self.k.tick()
        self.assertNotIn(key, self.k.jobs)
        self.at = 90
        self.k.tick()
        self.assertIn(key, self.k.jobs)
        self.finish("information", [])
        # A stream of relevant changes must not keep postponing the first one.
        for second in range(91, 122):
            self.at = second
            self.k.handle(("information_change", "invoice_options", self.at))
            self.k.tick()
            if key in self.k.jobs:
                break
        self.assertIn(key, self.k.jobs)
        self.assertGreater(self.at, 91)
        self.finish("information", [("New rate", "")])
        self.assertEqual(self.k.data["information"], [("New rate", "")])
        self.assertEqual(self.k.next_refresh, self.at + 90)
        self.assertEqual(self.k.screen.entered, 0)

    def tool_visit(self, count=1, reveal=True):
        self.preload()
        self.k.settings = replace(self.k.settings, insets=(5, 6, 7, 8))
        self.information_card("CC", "tool")
        tour = self.k.tour
        rows = [Tool(str(i), "Wheel", "Ceramics", "#43bdb6",
                     Place("1", (((15, 25),),), ((15, 25),)), description="Clay " * 170) for i in range(count)]
        tour.job.set_result(rows)
        self.k.tick()
        self.assertIsNone(tour.started)
        tour.job.set_result(tour.job.run())
        self.k.tick()
        with patch("welcomepi.tool_tour.illustration", return_value=(Image.new("RGB", (120, 120)), True)):
            tour.job.set_result(tour.job.run())
        self.k.tick()
        if reveal:
            for self.at in (2, 2.15, 4, 5, 7.5, 12.5, 13):
                self.k.tick()
            self.assertEqual(tour.shown, 13)
        return tour

    def test_tool_holds_deadline_skips_frames_and_only_updates_moving_regions(self):
        with patch.object(self.k.web_board, "update") as web:
            tour = self.tool_visit(reveal=False)
            web.reset_mock()
            output = self.display.output
            self.assertEqual(output.present.call_args.args[0].size, output.size)
            output.reset_mock()
            self.at = 1.95
            self.k.tick()
            output.present.assert_not_called()
            self.at = 2
            self.k.tick()
            self.at = 3.5
            self.k.tick()
            self.assertEqual(output.present_strip.call_count, 1)
            self.assertLessEqual(output.present_strip.call_args.args[0].width, 73)
            self.at = 7.5
            self.k.tick()
            output.reset_mock()
            self.at = 12.4
            self.k.tick()
            output.present.assert_not_called()
            self.assertIsNone(tour.shown)
            self.at = 12.5
            self.k.tick()
            self.display.output = None
            self.at = 30
            self.k.tick()
            self.assertIsNone(tour.shown)
            self.display.output = output
            self.display.probe.return_value = True
            self.k.tick()
            self.display.probe.return_value = False
            self.assertEqual(tour.shown, 30)
            self.at = 31
            self.k.tick()
            part, (x, y) = output.present_strip.call_args.args
            self.assertTrue(x >= 5 and y >= 6 and part.width < 100 and part.height < 60)
            self.at = 38
            self.k.tick()
            self.assertEqual(tour.last, ("page", 1))
            self.assertTrue(all(call.args[3] is None for call in web.call_args_list))
            self.at = 120
            self.k.tick()
            self.assertEqual(self.k.screen.page, "board")

    def test_tool_resize_reuses_media_and_does_not_restart_the_timer(self):
        tour = self.tool_visit()
        old = tour.attachment
        self.display.output.size = (480, 800)
        self.display.probe.return_value = True
        self.at += 1
        self.k.tick()
        with patch("welcomepi.tool_tour.illustration") as fetch:
            tour.job.set_result(tour.job.run())
            fetch.assert_not_called()
        self.display.probe.return_value = False
        self.k.tick()
        self.assertNotEqual(tour.attachment.size, old.size)
        self.assertEqual(tour.background.size, (468, 786))
        self.assertEqual(tour.shown, 13)

    def test_tool_retap_preserves_visit_zooms_back_and_stops_after_last_tool(self):
        tour = self.tool_visit(2)
        first = tour.tool.key
        self.information_card("CC", "tool")
        self.assertEqual(tour.mode, "return")
        self.at += 1
        self.k.tick()
        self.assertNotEqual(tour.tool.key, first)
        self.assertEqual(len(tour.seen), 2)
        tour.job.set_result(tour.job.run())
        self.k.tick()
        self.information_card("CC", "tool")
        self.at += 1
        self.k.tick()
        self.assertEqual(self.k.screen.page, "board")

    def test_unmatched_local_taps_reach_stderr_even_if_removed_before_lookup(self):
        with redirect_stderr(StringIO()) as stderr, patch("welcomepi.logs.LOCAL_SYSLOG") as local, \
                patch("welcomepi.logs.SysLogHandler") as syslog:
            local.is_socket.return_value = True
            with kiosk_logging(self.k.settings):
                removed = self.local_card("DEADBEEF")
                self.k.handle(("card_removed", removed))
                self.finish("lookup")
                self.assertFalse(removed.is_set())
                live = self.local_card("DEADBEEF")
                self.finish("lookup")
                self.assertTrue(live.is_set())
                self.k.handle(("reader_connected", False))
                self.preload()
                self.assertFalse(self.local_card("AA").is_set())
                self.assertTrue(self.local_card("DEADBEEF").is_set())
                self.scan("CC", local=False)
                self.finish("lookup")
        output = stderr.getvalue()
        self.assertEqual(output.count("No matching member card"), 3)
        self.assertEqual(output.count("reading NDEF"), 2)
        self.assertIn("NDEF skipped", output)
        self.assertIn("NDEF read interrupted by reader disconnect", output)
        self.assertNotIn("DEADBEEF", output)
        self.assertFalse(any("NDEF" in c.args[0].getMessage() for c in syslog.return_value.handle.call_args_list))

    def test_ndef_stderr_names_the_launched_screen_after_verification(self):
        with redirect_stderr(StringIO()) as stderr, patch("welcomepi.logs.LOCAL_SYSLOG") as local, \
                patch("welcomepi.app.random.choice", return_value="rates"):
            local.is_socket.return_value = False
            with kiosk_logging(self.k.settings):
                request = self.local_card("CC")
                self.finish("lookup", None)
                self.k.handle(("card_command", "CC", request, "tasks"))
                self.finish("verify_command", error=TimeoutError())
                self.preload()
                request = self.local_card("CC")
                self.k.handle(("card_command", "CC", request, "wild"))
                self.k.tick()
                self.assertEqual(self.k.screen.page, "rates")
                self.information_card("DD", "skills")
                self.information_card("DD", "skills")
        output = stderr.getvalue()
        self.assertNotIn("launching screen 'tasks'", output)
        self.assertIn("NDEF command 'wild' launching screen 'rates' (Membership Options)", output)
        self.assertEqual(output.count("NDEF command 'skills' launching screen 'skills' (What Makers Are Learning)"), 1)
        self.assertIn("NDEF command 'skills' retained current screen 'skills'", output)

    def test_wild_retap_rerolls_and_an_assigned_tag_can_never_choose_a_command(self):
        self.preload()
        with patch("welcomepi.app.random.choice", side_effect=["tool", "rates"]) as pick:
            request = self.local_card("AA")
            self.k.card_command("AA", request, "wild")
            self.assertFalse(request.is_set())
            pick.assert_not_called()
            for expected in ("tool", "rates"):
                request = self.local_card("CC")
                self.k.card_command("CC", request, "wild")
                self.k.tick()
                self.assertEqual(self.k.screen.page, expected)
            self.assertEqual(pick.call_count, 2)
            self.assertEqual(len(pick.call_args.args[0]), 10)
            self.assertNotIn("wild", pick.call_args.args[0])
            self.assertNotIn("floorplan", pick.call_args.args[0])

    def test_floorplan_needs_an_unassigned_card_and_retaps_extend_occupancy(self):
        self.preload()
        request = self.local_card("AA")
        self.k.card_command("AA", request, "floorplan")
        self.assertFalse(request.is_set())
        self.assertNotEqual(self.k.screen.page, "floorplan")
        self.at = 5
        request = self.local_card("CC")
        self.assertTrue(request.is_set())
        self.k.card_command("CC", request, "floorplan")
        with patch("welcomepi.app.draw_floorplan", return_value=Mock()) as paint, \
                patch.object(self.k.web_board, "update") as web:
            self.k.tick()
            self.assertEqual(self.k.screen.page, "floorplan")
            self.assertTrue(paint.call_args.args[3])
            self.assertIsNone(web.call_args.args[3])
            self.assertNotIn("information", {name for name, _ in self.k.jobs})
            self.at = 290
            self.local_card("CC")
            self.at = 589
            self.k.tick()
            self.assertEqual(self.k.screen.page, "floorplan")
            self.at = 590
            self.k.tick()
            self.assertEqual(self.k.screen.page, "board")

    def test_idle_map_respects_scans_and_filtered_arrivals_but_ignores_replays(self):
        self.preload()
        self.k.settings = self.k.floorplan.settings = replace(
            self.k.settings, floorplan_on_idle=True, location_names=("lobby",))

        def motion(at):
            self.at = at
            message = MessagePreview.from_payload("floorplan/lobby/x", b"90", self.k.wall(), at)
            self.k.handle(("floorplan", message, b"90", True))
            self.k.tick()

        with patch("welcomepi.app.draw_floorplan", return_value=Mock()) as paint:
            motion(599)
            self.assertEqual(self.k.screen.page, "board")
            motion(600)
            self.assertEqual(self.k.screen.page, "floorplan")
            self.assertFalse(paint.call_args.args[3])
            arrival = Checkin(self.k.wall(), name="Sample", location="Side door")
            self.k.checkin(arrival, 600, "activity/checkins/side", False)
            self.assertEqual(self.k.screen.page, "floorplan")
            self.k.checkin(arrival, 600, "activity/checkins/side", True)
            motion(1199)
            self.assertEqual(self.k.screen.page, "board")
            motion(1200)
            self.assertEqual(self.k.screen.page, "floorplan")
            self.local_card("BB")
            self.assertNotEqual(self.k.screen.page, "floorplan")
            self.assertEqual(self.k.floorplan.last_scan, 1200)

    def test_claim_only_on_displayed_card_success_celebrates_then_advances(self):
        tour = self.tool_visit(2)
        self.k.reporter = Mock()
        first = tour.tool
        with patch("welcomepi.tool_tour.deliver", return_value=True) as sent:
            self.local_card("AA")
            self.k.tick()
            self.assertEqual(tour.mode, "sending")
            self.assertEqual([c.args[0] for c in self.k.reporter.count.call_args_list],
                             ["cards_read", "cards_member"])
            tour.job.set_result(tour.job.run())
            self.assertEqual(sent.call_args.args[4:6], (first, tour.attachment))
        self.k.tick()
        self.assertEqual(tour.mode, "won")
        self.at += .2
        self.k.tick()
        tile, (_, y) = self.display.output.present_strip.call_args.args
        self.assertLess(y + tile.height, self.k.settings.insets[1] + tour.size[1] * .84)
        self.at += 2.5
        self.k.tick()
        self.assertNotEqual(tour.tool.key, first.key)

    def test_claim_failure_resumes_same_deadline_and_fresh_arrival_cancels_pending_delivery(self):
        tour = self.tool_visit()
        self.local_card("BB")
        self.k.tick()
        tour.job.set_result(False)
        self.k.tick()
        self.assertEqual(tour.mode, "failed")
        self.at += 4
        self.k.tick()
        self.assertEqual((tour.mode, tour.shown), ("tour", 13))
        self.local_card("AA")
        self.k.tick()
        pending = tour.job
        pending.set_running_or_notify_cancel()
        self.named_checkin("Lee", "BB")
        pending.set_result(True)
        self.k.tick()
        self.assertTrue(tour.cancelled.is_set())
        self.assertIsNone(self.k.tour)
        self.assertEqual(self.k.screen.page, "agenda")

    def test_tool_map_interrupts_normally_and_different_unassigned_card_replaces_collectible(self):
        tour = self.tool_visit(reveal=False)
        self.local_card("AA")
        self.k.tick()
        self.assertTrue(tour.cancelled.is_set())
        self.assertEqual(self.k.screen.page, "agenda")
        self.information_card("CC", "tool")
        self.information_card("DD", "tasks")
        self.assertIsNone(self.k.tour)

    def test_skills_opening_counts_distinct_visible_tools_and_retaps_only_widen(self):
        self.preload()
        tools = tuple(Skill(name, "Studio", "1", 12) for name in ("Saw", "Mill", "Lathe", "Press"))
        for uid, windows, next_days in (("CC", [(1, tools)], 3),
                                       ("DD", [(1, tools[:3]), (7, tools)], 30),
                                       ("EE", [(1, ()), (7, tools[:3]), (30, tools[:3])], 60)):
            with self.subTest(uid=uid):
                self.information_card(uid, "skills")
                end = self.k.wall()
                key = ("information", self.k.screen_tag())
                for days, rows in windows:
                    self.assertNotIn("information", self.k.data)
                    self.k.rails.skills.return_value = rows
                    self.at += 1
                    self.finish("information", self.k.jobs[key].run())
                    self.k.rails.skills.assert_called_with(days, end, ())
                self.assertNotIn(key, self.k.jobs)
                self.assertEqual(self.k.screen.skills_days, days)
                self.assertEqual(self.frames[-1].data["information"], rows)
                self.information_card(uid, "skills")
                self.assertEqual(self.k.screen.skills_days, next_days)
                self.finish("information", ())
                self.assertEqual(self.k.data["information"], ())

    def test_skills_live_grants_follow_receipt_order_across_retaps_refresh_and_revocation(self):
        self.preload()
        db = mongomock.MongoClient(tz_aware=True).skills
        self.k.rails.skills = RailsData(lambda: db).skills
        shop = db.shops.insert_one({"name": "Wood"}).inserted_id

        def grant(name, **fields):
            tool = db.tools.insert_one({"name": name, "shop_id": shop}).inserted_id
            return db.tool_checkouts.insert_one({"tool_id": tool, "checked_out_at": self.k.wall(), **fields}).inserted_id

        def complete():
            self.finish("information", self.k.jobs["information", self.k.screen_tag()].run())
            return {row.name: row.score for row in self.k.data["information"]}

        feed = DoorFeed()

        def notice(operation, checkout):
            self.at += 1
            now = self.k.wall()
            body = json_util.dumps({"document": {"_id": checkout}})
            packet = f"{operation} {int(now.timestamp())} {body}".encode()
            self.k.handle(feed.message(f"tool_checkouts/{operation}", packet, False, now, self.at))
            self.k.tick()

        grant("Press")
        self.information_card("CC", "skills")
        deadline = self.k.screen.entered + INFORMATION_SECONDS
        for _ in range(2):
            self.finish("information", self.k.jobs["information", self.k.screen_tag()].run())
        self.assertEqual(complete(), {"Press": 10})
        first, last = grant("Mill", approval_batch_id="group"), grant("Lathe", approval_batch_id="group")
        notice("insert", first)
        pending = self.k.jobs["information", self.k.screen_tag()]
        notice("insert", last)
        notice("insert", grant("Plane", renewed_from_id=ObjectId()))
        self.finish("information", pending.run())
        self.assertEqual([s.name for s in self.k.data["information"]], ["Press"])
        promoted = {"Press": 10, "Mill": 10, "Lathe": 11}
        self.assertEqual(complete(), promoted)
        notice("insert", first)
        self.assertNotIn(("information", self.k.screen_tag()), self.k.jobs)
        self.information_card("CC", "skills")
        self.assertEqual(self.k.screen.skills_days, 60)
        self.assertEqual(complete(), promoted)
        self.at = self.k.next_refresh
        self.k.tick()
        self.assertEqual(complete(), promoted)

        db.tool_checkouts.update_one({"_id": last}, {"$set": {"revoked_at": self.k.wall()}})
        notice("update", last)
        self.assertEqual(complete(), {"Press": 10, "Mill": 10})
        newest = grant("Saw")
        notice("insert", newest)
        self.assertEqual(complete()["Saw"], 11)
        replacement = grant("Router")
        notice("insert", replacement)
        self.assertEqual(complete(), {"Press": 10, "Mill": 10, "Saw": 10, "Router": 11})
        db.tool_checkouts.delete_one({"_id": replacement})
        notice("delete", replacement)
        self.assertEqual(complete(), {"Press": 10, "Mill": 10, "Saw": 10})
        self.assertEqual(self.k.screen.skills_days, 60)
        self.at = deadline
        self.k.tick()
        self.assertIsNone(self.k.screen.skills)
        self.assertEqual(self.k.screen.page, "board")

    def test_skills_checkout_change_discards_late_render_and_does_not_restart_the_window_search(self):
        self.preload()
        self.information_card("CC", "skills")
        rows = tuple(Skill(str(i), "Wood", "1", 1) for i in range(4))
        self.finish("information", rows)
        layout = (rows, 20, 700, 300, 0, "#ffffff", "#222222", tuple(self.k.shop_colors.items()))
        self.k.cloud_image(*layout)
        old_tag, token = self.k.data["cloud_tag"], self.k.cloud_cancel
        self.k.handle(("information_change", "tool_checkouts", self.at, "update", ObjectId()))
        self.k.tick()
        self.assertTrue(token.is_set())
        self.finish("cloud_image", Mock(), tag=old_tag)
        self.assertNotIn("cloud_image", self.k.data)
        self.finish("information", rows)
        self.k.cloud_image(*layout)
        new_tag = self.k.data["cloud_tag"]
        self.assertNotEqual(new_tag, old_tag)
        self.k.handle(("information_change", "tool_checkouts", self.at, "replace", ObjectId()))
        self.k.tick()
        self.finish("cloud_image", error=CancelledError(), tag=new_tag)
        self.finish("information", ())
        self.assertEqual(self.k.screen.skills_days, 1)
        self.assertEqual(self.k.data["information"], ())
        self.assertNotIn(("information", self.k.screen_tag()), self.k.jobs)

    def test_skills_read_failure_retries_and_refresh_keeps_the_selected_period(self):
        self.preload()
        self.information_card("CC", "skills")
        self.finish("information", error=OSError("offline"))
        self.assertTrue(self.k.data["skills_error"])
        self.assertEqual(self.k.screen.skills_days, 1)
        self.at = self.k.next_refresh
        self.k.tick()
        self.finish("information", ())
        self.finish("information", tuple(Skill(str(i), "Wood", "1", 1) for i in range(4)))
        self.assertFalse(self.k.data["skills_error"])
        self.at = self.k.next_refresh
        self.k.tick()
        self.finish("information", ())
        self.assertEqual(self.k.screen.skills_days, 7)
        self.assertEqual(self.k.data["information"], ())
        self.assertNotIn(("information", self.k.screen_tag()), self.k.jobs)

    def test_skills_retaps_change_window_and_discard_late_results_without_extending_visit(self):
        self.preload()
        self.information_card("CC", "skills")
        first = self.k.screen_tag()
        self.k.jobs["information", first].set_running_or_notify_cancel()
        deadline = self.k.screen.entered + INFORMATION_SECONDS
        for days in (3, 30, 60, 90, 90):
            self.at += 3
            self.information_card("CC", "skills")
            self.assertEqual(self.k.screen.skills_days, days)
        if ("information", first) in self.k.jobs:
            self.finish("information", ("obsolete",), tag=first)
        self.assertNotIn("information", self.k.data)
        self.at = deadline
        self.k.tick()
        self.assertEqual(self.k.screen.page, "board")
        self.information_card("CC", "skills")
        self.assertEqual(self.k.screen.skills_days, 1)

    def test_busy_times_paints_each_slice_and_retries_only_the_missing_slice(self):
        self.preload()
        self.information_card("CC", "busytimes")
        end = self.k.data["busy_end"]
        self.finish("information", {4: 2, 5: 0})
        self.assertEqual(self.frames[-1].data["busy_days"], 1)
        self.finish("information", error=OSError("offline"))
        self.assertEqual(self.k.data["busy_grid"][4:7], [2, 0, None])
        self.assertTrue(self.k.data["busy_error"])
        self.at = self.k.next_refresh
        self.k.tick()
        for day in range(2, 8):
            self.finish("information", {4: 1})
            self.assertEqual(self.frames[-1].data["busy_days"], day)
        self.assertEqual(self.k.data["busy_grid"][4], 8)
        self.assertEqual(self.k.data["busy_end"], end)
        self.assertNotIn(("information", self.k.screen_tag()), self.k.jobs)

    def test_cloud_worker_cannot_replace_a_greeting_and_palette_survives_a_failed_fetch(self):
        self.preload()
        self.information_card("CC", "skills")
        self.finish("palette", {"4": "#123456"})
        self.information_card("CC", "skills")
        self.finish("palette", error=OSError("offline"))
        self.assertEqual(self.k.shop_colors["4"], "#123456")
        self.assertIsNone(self.k.cloud_image((Skill("Lathe", "Metal", "4", 1),), 20, 700, 300, 0,
                                             "#ffffff", "#222222", tuple(self.k.shop_colors.items())))
        job = next(tag for name, tag in self.k.jobs if name == "cloud_image")
        cancel = self.k.cloud_cancel
        self.k.jobs["cloud_image", job].set_running_or_notify_cancel()
        self.scan("AA")
        self.assertTrue(cancel.is_set())
        self.finish("cloud_image", Mock(), tag=job)
        self.assertNotIn("cloud_image", self.k.data)
        self.assertEqual(self.k.screen.page, "agenda")

    def test_tasks_card_and_board_share_one_feed_across_member_visits(self):
        self.preload()
        initial = {"tasks": [("#4 Sweep", "Sweep the floor")], "opportunities": [("Open house", "2 pts")]}
        self.finish("bounties", initial)
        self.information_card("CC", "tasks")
        self.assertEqual(self.k.data["information"], initial["tasks"])
        self.assertEqual(self.k.board_data["opportunities"], initial["opportunities"])
        self.assertFalse(any(name in ("information", "bounties") for name, _ in self.k.jobs))
        self.k.handle(("information_change", "fix_tickets", self.at))
        self.assertNotIn("information", self.k.data)
        self.at += 15
        self.k.tick()
        self.finish("bounties", {"tasks": [], "opportunities": []})
        self.scan("AA")
        self.finish("opportunities", [("Eligible for Mara", "")])
        self.finish("events", [("Open house", "9:00 AM")])
        self.scan("BB")
        self.assertIn(("opportunities", self.k.screen_tag()), self.k.jobs)
        self.assertEqual(self.k.data["events"], [("Open house", "9:00 AM")])
        self.assertFalse(any(name == "events" for name, _ in self.k.jobs))
        self.assertEqual(self.k.board_data["opportunities"], [])

    def test_refresh_topics_reach_each_information_screen(self):
        self.preload()
        feed = DoorFeed()
        for command, topic in [("eventbrite", "eventbrite_events/insert"),
                               ("checkins", "checkins/delete"), ("rates", "invoice_options/insert"),
                               ("reservations", "tools/replace")]:
            with self.subTest(command=command, topic=topic):
                self.information_card(command, command)
                self.finish("information", [])
                self.at += 31
                operation = topic.split("/")[1]
                now = self.k.wall()
                payload = f'{operation} {int(now.timestamp())} {{"document":{{"_id":"example"}}}}'.encode()
                self.k.handle(feed.message(topic, payload, False, now, self.at))
                self.k.tick()
                self.assertIn(("information", self.k.screen_tag()), self.k.jobs)
                self.finish("information", [("Updated row", "")])
                self.assertEqual(self.k.data["information"], [("Updated row", "")])

    def test_mqtt_change_during_slow_read_keeps_followup_due_after_completion(self):
        self.preload()
        self.information_card("CC", "reservations")
        key = ("information", self.k.screen_tag())
        first_read = self.k.jobs[key]
        self.at = 10
        self.k.handle(("change", "members", "update", self.pairs[0][0]))
        self.at = 30
        self.k.tick()
        self.assertIs(self.k.jobs[key], first_read)
        self.finish("information", [("Prior booking", "")])
        self.assertIn(key, self.k.jobs)
        self.assertIsNot(self.k.jobs[key], first_read)
        self.finish("information", [("Current booking", "")])
        # A queued notification already covered by the newer read needs no third read.
        self.k.handle(("information_change", "reservations", 29))
        self.at = 61
        self.k.tick()
        self.assertNotIn(key, self.k.jobs)
        self.assertEqual(self.k.data["information"], [("Current booking", "")])

    def test_same_card_can_start_a_new_visit_when_tap_reaches_the_deadline_before_tick(self):
        self.preload()
        self.information_card("CC", "rates")
        self.at += INFORMATION_SECONDS
        self.information_card("CC", "rates")
        self.assertEqual(self.k.screen.entered, self.at)

    def test_long_information_layout_runs_off_thread_and_cannot_repaint_after_a_handoff(self):
        self.renderer.stop()  # Exercise the real renderer and its worker handoff.
        self.preload()
        self.information_card("CC", "rates")
        self.finish("information", [("A rate", "Instructions")])
        original = self.k.data["layout_tag"]
        self.at = 14
        pages = [[("title", "Page one")], [("title", "Page two")]]
        self.finish("information_layout", pages, tag=original)
        self.assertEqual((self.k.page_count, self.k.next_page), (2, 22))
        self.at = 300
        self.k.tick()
        self.finish("information", [("Another rate", "More instructions")])
        pending = self.k.data["layout_tag"]
        self.assertNotEqual(pending, original)
        self.assertEqual(self.k.page_count, 2)  # The old pages stay readable during refresh.
        self.k.jobs["information_layout", pending].set_running_or_notify_cancel()
        self.local_card("AA")
        self.finish("lookup", self.cache.lookup("AA", self.k.wall()))
        self.finish("information_layout", pages, tag=pending)
        self.assertEqual(self.k.screen.page, "agenda")
        self.assertNotIn("layout_pages", self.k.data)

    def test_different_local_cards_dismiss_before_lookup_and_late_results_are_ignored(self):
        self.preload()
        old = self.information_card("CC", "rates")
        old_tag = self.k.screen_tag()
        self.k.jobs["information", old_tag].set_running_or_notify_cancel()
        self.at += 1
        blank = self.local_card("DD")
        self.assertTrue(blank.is_set())
        self.assertEqual(self.k.screen.page, "board")  # Blank tag never emits a command.
        self.information_card("EE", "eventbrite")
        self.k.handle(("card_command", "CC", old, "rates"))
        self.k.handle(("card_command", "DD", blank, "checkins"))
        self.finish("information", [("Old rate", "")], tag=old_tag)
        self.assertEqual(self.k.screen.page, "eventbrite")
        self.assertNotIn("information", self.k.data)
        self.assertFalse(self.local_card("AA").is_set())
        self.assertEqual(self.k.screen.page, "agenda")

    def test_reader_counts_only_local_taps_and_distinguishes_registered_and_missing_cards(self):
        self.k.reporter = Mock()
        hour = int(NOW.timestamp())
        self.k.handle(("reader_connected", True))
        self.k.reporter.reader.assert_called_once_with(True, hour)
        self.local_card("AA")
        self.finish("lookup", self.cache.lookup("AA", NOW))
        self.local_card("BB")
        self.finish("lookup", known=True)
        self.local_card("CC")
        future = self.k.jobs["lookup", next(tag for name, tag in self.k.jobs if name == "lookup")]
        future.set_result((None, CardMatch.UNLINKED))
        self.k.handle(self.k.events.get_nowait())
        self.local_card("DD")
        self.finish("lookup", error=TimeoutError())
        self.preload()
        self.named_checkin("Mara", "AA")
        for uid, result in (("EE", None), ("FF", NDEF_INCOMPLETE)):
            permission = self.local_card(uid)
            self.assertTrue(permission.is_set())
            self.k.card_command(uid, permission, result)
            self.k.card_command(uid, permission, result)
        self.assertEqual(self.k.reporter.count.call_args_list, [call(graph, hour) for graph in (
            "cards_read", "cards_member", "cards_read", "cards_invalid", "cards_read", "cards_invalid",
            "cards_read", "cards_read", "cards_unregistered", "cards_read")])

    def test_count_original_commands_including_retaps_and_wild_before_selection(self):
        self.preload()
        self.k.reporter = Mock()
        expected = []
        with patch("welcomepi.app.random.choice", return_value="rates"):
            for i, command in enumerate(NDEF_COMMANDS):
                uid = f"FF{i:02X}"
                for _ in range(2):
                    request = self.local_card(uid)
                    if request.is_set():
                        self.k.card_command(uid, request, command)
                    expected.extend(["cards_read", command])
        self.assertEqual(self.k.reporter.count.call_args_list,
                         [call(graph, int(NOW.timestamp())) for graph in expected])

    def test_count_once_after_late_verification_in_original_hour(self):
        self.k.reporter = Mock()
        self.at = 3599
        request = self.local_card("CC")
        self.finish("lookup")
        self.k.card_command("CC", request, "rates")
        self.k.reporter.count.assert_called_once_with("cards_read", int(NOW.timestamp()))
        self.at += 2
        self.finish("verify_command", (None, CardMatch.ABSENT))
        self.k.card_command("CC", request, "rates")
        self.assertEqual(self.k.reporter.count.call_args_list,
                         [call("cards_read", int(NOW.timestamp())), call("rates", int(NOW.timestamp()))])

    def test_only_a_confirmed_missing_uid_can_read_ndef(self):
        request = self.local_card("DD")
        self.assertFalse(request.is_set())
        self.k.handle(("card_command", "DD", request, "tasks"))
        self.assertEqual(self.k.screen.page, "board")
        self.finish("lookup", error=OSError("offline"))
        self.assertFalse(request.is_set())
        request = self.local_card("AA")
        self.finish("lookup", known=True)  # Registered, ineligible membership.
        self.assertFalse(request.is_set())
        request = self.local_card("DD")
        self.finish("lookup")
        self.assertTrue(request.is_set())
        self.k.handle(("change", "cards", "insert", {**self.pairs[0][1], "uid": "DD"}))
        self.k.handle(("card_command", "DD", request, "rates"))
        self.assertEqual(self.k.screen.page, "board")

    def test_new_mqtt_checkin_interrupts_information_before_welcome_eligibility(self):
        self.preload()
        record = Checkin(NOW, name="Sample", location="Side door")
        self.information_card("CC", "checkins")
        self.k.handle(("checkin", record, self.at, "checkins/insert", False))
        self.assertEqual(self.k.screen.page, "checkins")
        self.k.handle(("checkin", record, self.at, "checkins/insert", True))
        self.assertEqual(self.k.screen.page, "board")
        pending = self.local_card("DD")
        self.k.handle(("checkin", replace(record, name="", member_id="123"), self.at, "checkins/insert", True))
        self.k.handle(("card_command", "DD", pending, "tasks"))
        self.assertEqual(self.k.screen.page, "board")
        self.information_card("EE", "reservations")
        self.named_checkin("Mara", "AA")
        self.assertEqual((self.k.screen.page, self.k.screen.member.first), ("agenda", "Mara"))

    def test_single_page_board_rotates_and_dims_without_refreshing_or_extending_activity(self):
        self.k.settings = replace(self.k.settings, idle_display="standby")
        self.at = 419
        self.k.tick()
        first = self.frames[-1]
        tag, data, jobs = self.k.screen_tag(), self.k.data, dict(self.k.jobs)
        with patch.object(self.k, "refresh") as refresh:
            self.at = 420
            self.k.tick()
            rotated = self.frames[-1]
            self.assertNotEqual(first.variant, rotated.variant)
            self.assertFalse(rotated.dimmed)
            self.k.tick()
            self.assertIs(self.frames[-1], rotated)
            refresh.assert_not_called()
        self.assertEqual((self.k.screen_tag(), self.k.jobs, self.k.screen.last_activity), (tag, jobs, 0))
        self.assertIs(self.k.data, data)
        self.at = 840
        self.k.tick()
        normal = self.frames[-1]
        self.assertNotEqual(normal.variant, rotated.variant)
        self.assertFalse(normal.dimmed)
        self.at = 900
        self.k.tick()
        self.assertEqual((self.frames[-1].dimmed, self.frames[-1].variant), (True, normal.variant))
        self.at = 1260
        self.k.tick()
        self.assertTrue(self.frames[-1].dimmed)
        self.assertNotEqual(self.frames[-1].variant, normal.variant)
        self.at = 14400
        self.k.tick()
        self.display.output.standby.assert_called_once_with()
        count = len(self.frames)
        self.at += 420
        self.k.tick()
        self.assertEqual(len(self.frames), count)
        self.display.output.standby.assert_called_once_with()

    def test_custom_dim_delay_can_precede_the_first_layout_change(self):
        self.k.settings = replace(self.k.settings, layout_interval_minutes=3, dim_after_minutes=1)
        first = self.frames[-1]
        for at, dimmed, rotated in ((59, False, False), (60, True, False), (179, True, False), (180, True, True)):
            with self.subTest(at=at):
                self.at = at
                self.k.tick()
                frame = self.frames[-1]
                self.assertEqual((frame.dimmed, frame.variant != first.variant), (dimmed, rotated))

    def test_default_black_idle_frame_keeps_signal_repaints_on_reconnect_and_wakes_on_activity(self):
        self.preload()
        output = self.display.output
        output.present.reset_mock()
        self.at = 14400
        self.k.tick()
        self.display.probe.assert_called_with(self.at, sleeping=False)
        image, = output.present.call_args.args
        self.assertEqual((image.size, image.mode, image.getbbox()), (output.size, "RGB", None))
        self.at += 5
        self.k.tick()
        output.present.assert_called_once()

        self.display.probe.return_value = True  # Reconnected monitor with a new mode.
        output.size = (480, 800)
        self.k.tick()
        image, = output.present.call_args.args
        self.assertEqual((image.size, image.getbbox()), (output.size, None))
        self.display.probe.return_value = False
        self.scan("AA")
        self.finish("lookup", self.cache.lookup("AA", self.k.wall()))
        self.assertEqual((self.frames[-1].member.first, self.frames[-1].dimmed), ("Mara", False))
        self.at += 14400
        self.k.tick()
        frame = self.named_checkin("Lee", uid="BB")
        self.assertEqual((frame.record_first, frame.dimmed), ("Lee", False))
        output.standby.assert_not_called()
        output.disable.assert_not_called()

    def test_wake_retries_saved_output_while_monitor_still_reports_disconnected(self):
        self.k.settings = replace(self.k.settings, idle_display="standby")
        self.preload()
        port = "card2-HDMI-A-2"
        connected = [port]
        with patch.dict("sys.modules", pykms=Mock()), \
                patch("welcomepi.display.connected_outputs", return_value=connected), \
                patch("welcomepi.display.Output") as open_output:
            self.k.display = Display("normal", "1")
            output = open_output.return_value
            output.size = (800, 480)
            self.at = 14399
            self.k.tick()
            self.at += 1  # Standby starts between connector polls.
            self.k.tick()
            output.standby.assert_called_once_with()
            output.active = False
            output.present.reset_mock()
            output.present.side_effect = [OSError("HDMI waking"), None]
            connected.clear()

            with self.assertLogs("welcomepi.app", "WARNING"):
                self.scan("AA")
                self.finish("lookup", self.cache.lookup("AA", self.k.wall()))
            output.present.assert_called_once()
            self.assertIsNone(self.k.screen.welcome_presented_at)
            self.at += 1
            self.k.tick()
            output.present.assert_called_once()
            self.at += 1
            self.k.tick()
            self.assertEqual(output.present.call_count, 2)
            self.assertEqual(self.k.screen.welcome_presented_at, self.at)
            self.assertEqual(self.frames[-1].member.first, "Mara")
            output.close.assert_not_called()
            open_output.assert_called_once()

    def test_pagination_and_data_updates_keep_the_current_layout_and_page_deadline(self):
        self.page_count = 3
        self.finish("leaders", [("Example", "1 pt")])
        first = self.frames[-1]
        self.at = 415
        self.k.tick()
        self.assertEqual((self.frames[-1].number, self.frames[-1].variant), (1, first.variant))
        self.at = 420
        self.k.tick()
        rotated = self.frames[-1]
        self.assertEqual(rotated.number, 1)
        self.assertNotEqual(rotated.variant, first.variant)
        self.finish("bounties", {"tasks": [], "opportunities": [("New task", "")]})
        self.assertEqual((self.frames[-1].number, self.frames[-1].variant), (1, rotated.variant))
        self.at = 423
        self.k.tick()
        self.assertEqual((self.frames[-1].number, self.frames[-1].variant), (2, rotated.variant))

    def test_repeated_member_visits_cycle_each_view_independently_of_refreshes(self):
        self.preload()
        variants = {view: [] for view in ("welcome", "agenda", "details", "board")}
        for _ in range(4):
            self.scan("AA")
            variants["welcome"].append(self.frames[-1].variant)
            self.finish("reservations", [("Lathe", "4 PM")])
            self.at += 3
            self.k.tick()
            variants["agenda"].append(self.frames[-1].variant)
            self.scan("AA")
            self.assertEqual(self.k.screen.page, "checkouts")
            self.scan("AA")
            variants["details"].append(self.frames[-1].variant)
            self.finish("details", Details([("Character sheet", [("Example", "")])]))
            self.assertEqual(self.frames[-1].variant, variants["details"][-1])
            self.scan("AA")
            variants["board"].append(self.frames[-1].variant)
        for sequence in variants.values():
            self.assertEqual(set(sequence), set(range(4)))
        self.assertEqual(len({variants[view][0] for view in ("welcome", "agenda", "details")}), 3)

    def location_reading(self, at, payload=b"1"):
        self.at = at
        message = MessagePreview.from_payload("sensors/lobby", payload, self.k.wall(), at)
        self.k.handle(("floorplan", message, payload, True))

    def test_scan_reminder_requires_reader_and_full_interval_since_last_interaction(self):
        self.k.settings = replace(self.k.settings, location_names=("lobby",))
        self.location_reading(0)
        self.k.tick()
        self.assertIsNone(self.k.visible_reminder)
        self.k.handle(("reader_connected", True))
        self.location_reading(0)
        self.k.tick()
        self.assertIsNotNone(self.k.visible_reminder)
        self.k.handle(("reader_connected", False))
        self.k.tick()
        self.assertIsNone(self.k.visible_reminder)
        self.k.handle(("reader_connected", True))
        self.location_reading(508)
        self.k.tick()
        self.assertIsNone(self.k.visible_reminder)
        self.location_reading(509)
        self.k.tick()
        self.assertEqual(self.k.last_reminder_activity, 509)
        self.location_reading(1018)
        self.scan("UNKNOWN")  # A local tap in the same batch supersedes the eligible reminder.
        self.assertEqual(self.k.last_reminder_activity, 1019)
        self.location_reading(1527)
        self.assertFalse(self.k.reminder_requested)
        self.location_reading(1528, b"12.5")
        self.assertFalse(self.k.reminder_requested)
        self.location_reading(1528)
        self.k.tick()
        self.assertEqual(self.k.last_reminder_activity, 1528)

    def test_welcome_presentations_restart_reminder_interval(self):
        self.k.settings = replace(self.k.settings, location_names=("lobby",))
        self.k.handle(("reader_connected", True))
        self.at = 200
        self.named_checkin("Mara")
        self.assertEqual(self.k.last_reminder_activity, 200)
        self.location_reading(330)
        self.k.tick()
        self.assertIsNone(self.k.visible_reminder)
        self.preload()
        self.scan("BB", local=False)
        self.assertTrue(self.k.screen.greeting)
        self.assertEqual(self.k.last_reminder_activity, self.at)
        self.at += 2
        self.k.tick()  # The enriched greeting has just been displayed.
        self.assertEqual(self.k.last_reminder_activity, self.at)

    def test_reminder_discards_failed_or_hidden_presentations(self):
        self.k.settings = replace(self.k.settings, location_names=("lobby",))
        self.k.handle(("reader_connected", True))
        for page in ("sleep", "tasks", "welcome", "agenda", "details"):
            self.k.screen.show(page, 0)
            self.location_reading(0)
            self.assertFalse(self.k.reminder_requested, page)
        self.k.screen.show("board", 0)
        self.display.output.present.side_effect = OSError("No signal")
        self.location_reading(0)
        self.k.tick()
        self.assertIsNone(self.k.visible_reminder)
        self.display.output.present.side_effect = None
        self.at = 2
        self.k.tick()
        self.assertIsNone(self.k.visible_reminder)
        self.location_reading(2)
        self.k.tick()
        self.assertIsNotNone(self.k.visible_reminder)

    def test_floorplan_location_readings_extend_the_dim_timer_and_brighten_the_awake_board(self):
        cfg = Settings.load({"MLAB_URI": "stub", "LEDGER_URI": "stub", "MQTT_HOST": "broker",
                             "FLOORPLAN_TOPICS": "sensors", "LOCATION_NAME": "Lobby|entry",
                             "WELCOMEPI_DIM_AFTER_MINUTES": "1"})
        self.k.settings = cfg
        with patch("welcomepi.inputs.mqtt.Client") as factory:
            factory.return_value.loop_start.return_value = 0
            client = start_mqtt(cfg, self.k.emit, self.k.stats)

        def receive(at, topic, payload, retained=False):
            self.at = at
            packet = SimpleNamespace(topic=topic, payload=payload, retain=retained)
            with patch("welcomepi.inputs.time.monotonic", return_value=at):
                client.on_message(client, None, packet)
            while not self.k.events.empty():
                self.k.handle(self.k.events.get_nowait())
            self.k.tick()

        receive(59, "/sensors/MainLobby/motion", b"1")
        receive(118, "sensors/kitchen", b"100")  # An SVG alias for lobby, absent from LOCATION_NAME.
        self.assertFalse(self.frames[-1].dimmed)
        receive(119, "other/lobby", b"100")  # Outside the configured subscription.
        self.assertTrue(self.frames[-1].dimmed)
        receive(120, "sensors/lobby", b"on")
        self.assertTrue(self.frames[-1].dimmed)
        receive(121, "sensors/ENTRY2", b"100", retained=True)
        self.assertFalse(self.frames[-1].dimmed)
        self.at = 181
        self.k.tick()
        self.assertTrue(self.frames[-1].dimmed)
        receive(14400, "sensors/lobby", b"1")
        self.assertEqual((self.k.screen.page, self.k.screen.last_activity), ("sleep", 0))

    def test_filtered_arrivals_and_unknown_local_taps_brighten_only_the_awake_board(self):
        self.k.settings = replace(self.k.settings, idle_display="standby")
        def door_event(fresh):
            record = Checkin(self.k.wall(), name="Example", location="Side door")
            self.k.handle(("checkin", record, self.at, "activity/checkins/side", fresh))
            self.k.tick()

        self.at = 900
        self.k.tick()
        self.at += 1
        door_event(False)
        self.assertTrue(self.frames[-1].dimmed)
        self.at += 1
        door_event(True)
        self.assertEqual((self.frames[-1].page, self.frames[-1].dimmed), ("board", False))
        self.at += 900
        self.k.tick()
        self.assertTrue(self.frames[-1].dimmed)
        self.scan("UNKNOWN")
        self.assertEqual((self.frames[-1].page, self.frames[-1].dimmed), ("board", False))
        with self.assertLogs("welcomepi.app", "WARNING"):
            self.finish("lookup", None)
        self.assertEqual(self.k.screen.last_activity, 0)
        self.at = 14400
        self.k.tick()
        count = len(self.frames)
        self.at += 1
        door_event(True)
        self.scan("UNKNOWN")
        with self.assertLogs("welcomepi.app", "WARNING"):
            self.finish("lookup", None)
        self.assertEqual((self.k.screen.page, len(self.frames)), ("sleep", count))
        self.display.output.standby.assert_called_once_with()
        self.scan("AA")
        self.finish("lookup", self.cache.lookup("AA", self.k.wall()))
        self.assertEqual((self.frames[-1].page, self.frames[-1].dimmed), ("agenda", False))

    def test_snapshot_race_and_reconnect(self):
        self.k.handle(("subscribed",))
        self.k.tick()
        person, card = self.pairs[0]
        self.k.handle(("directory_batch", "test", 0, 2, [
            ("cards", "replace", {**card, "uid": "00FF"}),
            ("members", "delete", {"_id": self.pairs[1][0]["_id"]})]))
        self.finish("snapshot", self.cache)
        self.assertIsNone(self.k.directory.lookup("AA", NOW))
        self.assertIsNone(self.k.directory.lookup("BB", NOW))
        self.scan("00FF")
        self.assertEqual(self.k.screen.member.member_id, person["_id"])
        self.k.handle(("disconnected",))
        self.k.tick()
        self.assertFalse(self.k.trusted)
        self.assertEqual(self.k.screen.page, "board")
        self.scan("00FF")
        with self.assertLogs("welcomepi.app"):
            self.finish("lookup", error=ConnectionError())
        self.assertEqual(self.k.screen.page, "board")
        self.k.handle(("subscribed",))
        self.k.tick()
        self.finish("snapshot", DirectoryRead("test", 4, None, [
            ("cards", "replace", card), ("members", "replace", self.pairs[1][0])], int(self.k.wall().timestamp())))
        self.scan("AA")
        self.assertEqual(self.k.screen.page, "agenda")

    def test_first_frame_before_agenda_io_and_old_avatar_discarded(self):
        self.preload()
        self.scan("AA", False)
        frame = self.frames[-1]
        self.assertEqual((frame.page, frame.member.first, frame.data), ("agenda", "Mara", {}))
        self.assertTrue(frame.greeting)
        self.assertFalse(any(n == "reservations" for n, _ in frame.jobs))
        self.finish("reservations", [("Lathe", "4:00 PM")])
        self.assertTrue(self.k.screen.dated_welcome_presented)
        self.at += 2.99
        self.k.tick()
        self.assertTrue(self.frames[-1].greeting)
        self.at = self.k.screen.welcome_presented_at + 3
        self.k.tick()
        self.assertFalse(self.frames[-1].greeting)
        self.assertEqual(set(self.frames[-1].data), {"reservations"})
        self.scan("AA")
        self.assertEqual(self.k.screen.page, "agenda")
        self.scan("AA")
        self.scan("AA")
        self.assertFalse(self.frames[-1].greeting)
        ref = Avatar("F1", "rev")
        self.finish("details", Details([], 2, ref))
        avatar_tag = next(t for n, t in self.k.jobs if n == "avatar")
        self.k.jobs[("avatar", avatar_tag)].set_running_or_notify_cancel()
        self.scan("BB")
        self.finish("avatar", object(), tag=avatar_tag)
        self.assertNotIn("avatar", self.k.data)
        self.assertEqual(self.k.screen.member.first, "Lee")
        self.assertTrue(self.frames[-1].greeting)

    def test_each_local_page_alternates_only_the_tap_badge_from_first_presentation(self):
        self.preload()
        self.renderer.stop()
        output = self.display.output
        self.scan("AA")
        self.finish("reservations", [("Lathe", "4 PM")])
        self.at += 3
        self.k.tick()
        agenda = output.present.call_args.args[0]
        started = self.at
        output.reset_mock()

        self.at = started + 1.99
        self.k.tick()
        output.present_strip.assert_not_called()
        self.at = started + 2
        self.k.tick()
        output.present.assert_not_called()
        output.present_strip.assert_called_once()
        prompt, (x, y) = output.present_strip.call_args.args
        box = (x, y, x + prompt.width, y + prompt.height)
        self.assertIn((255, 0, 0), {rgb for _, rgb in prompt.getcolors()})

        self.at = started + 3
        self.finish("opportunities", [("Sweep", "1 pt")])
        updated = output.present.call_args.args[0]
        self.assertEqual(updated.crop(box), prompt)
        self.at = started + 4
        self.k.tick()
        self.assertEqual(output.present_strip.call_args.args, (agenda.crop(box), (x, y)))
        self.at = started + 6
        self.k.tick()
        self.assertEqual(output.present_strip.call_args.args, (prompt, (x, y)))
        self.assertEqual(self.k.screen.last_activity, started - 3)

        self.scan("AA")
        self.assertEqual(self.k.screen.page, "checkouts")
        checkouts = output.present.call_args.args[0]
        output.reset_mock()
        self.at += 1
        self.k.tick()
        output.present_strip.assert_not_called()
        self.at += 1
        self.k.tick()
        second_prompt, (x, y) = output.present_strip.call_args.args
        self.assertEqual(second_prompt, prompt)
        self.at += 2
        self.k.tick()
        second_counter = checkouts.crop((x, y, x + prompt.width, y + prompt.height))
        self.assertNotEqual(second_counter, prompt)
        self.assertEqual(output.present_strip.call_args.args, (second_counter, (x, y)))

        self.scan("AA")
        self.assertEqual(self.k.screen.page, "details")
        output.reset_mock()
        self.at += 2
        self.k.tick()
        output.present_strip.assert_not_called()

    def test_suggestion_loads_after_complete_local_agenda_and_expires_without_tapping(self):
        self.preload()
        self.scan("AA")
        self.finish("opportunities", [("Sweep", "1 pt")])
        self.at += 3
        self.k.tick()
        self.assertFalse(self.frames[-1].greeting)
        self.assertFalse(any(n == "agenda_suggestion" for n, _ in self.k.jobs))
        self.finish("events", [])
        self.finish("reservations", [])
        tag = self.k.screen_tag()
        self.assertNotIn(("agenda_suggestion", tag), self.frames[-1].jobs)
        self.assertIn(("agenda_suggestion", tag), self.k.jobs)
        value = Suggestion("Explore a checkout. Ask an approver.", self.k.wall() + timedelta(seconds=5))
        self.finish("agenda_suggestion", value)
        self.assertEqual(self.frames[-1].data["agenda_suggestion"], value)
        self.assertEqual(self.k.screen_tag(), tag)
        self.assertNotIn("agenda_suggestion", self.k.board_data)
        self.at += 5
        self.k.tick()
        self.assertNotIn("agenda_suggestion", self.frames[-1].data)
        self.assertNotIn(("agenda_suggestion", tag), self.k.jobs)

    def test_suggestion_waits_for_admin_statistics_and_checkout_queue(self):
        self.pairs[0][0]["role"] = "admin"
        self.preload()
        self.scan("AA")
        self.finish("checkout_scope", ApprovalScope(tools=frozenset(["lathe"])))
        self.finish("opportunities", [])
        self.finish("reservations", [])
        self.finish("events", [])
        self.at += 3
        self.k.tick()
        tag = self.k.screen_tag()
        self.assertIn(("request_queue", tag), self.k.jobs)
        self.finish("request_queue", [("Pat", "Lathe")])
        self.assertNotIn(("agenda_suggestion", tag), self.k.jobs)
        self.finish("system_statistics", [("Uptime", "One day")])
        self.assertIn(("agenda_suggestion", tag), self.k.jobs)
        self.assertNotIn(("agenda_suggestion", tag), self.frames[-1].jobs)

    def test_suggestion_ignores_door_and_late_answers_from_previous_local_fob(self):
        self.preload()
        self.scan("AA", False)
        self.finish("reservations", [])
        self.finish("opportunities", [])
        self.finish("events", [])
        self.at += 3
        self.k.tick()
        self.assertFalse(any(n == "agenda_suggestion" for n, _ in self.k.jobs))
        self.scan("AA")
        self.finish("reservations", [])
        self.finish("opportunities", [])
        self.assertEqual(self.k.data["events"], [])
        self.assertFalse(any(name == "events" for name, _ in self.k.jobs))
        self.at += 3
        self.k.tick()
        tag = self.k.screen_tag()
        self.k.jobs["agenda_suggestion", tag].set_running_or_notify_cancel()
        self.scan("BB")
        self.finish("agenda_suggestion", Suggestion("Previous member", self.k.wall()+timedelta(hours=1)), tag=tag)
        self.assertNotIn("agenda_suggestion", self.k.data)
        self.assertNotIn("agenda_suggestion", self.k.board_data)

    def test_admin_local_queue_waits_for_hdmi_and_late_rows_cannot_follow_grant_changes(self):
        self.pairs[0][0]["role"] = "admin"
        self.preload()
        self.scan("AA", False)
        self.assertFalse(any(name in ("checkout_scope", "request_queue", "system_statistics") for name, _ in self.k.jobs))
        self.scan("AA")
        self.finish("checkout_scope", ApprovalScope(tools=frozenset(["lathe"])))
        self.finish("opportunities", [("Sweep", "1 pt")])
        self.assertFalse(any(name == "request_queue" for name, _ in self.k.jobs))
        self.at += 3
        with patch.object(self.display.output, "present", side_effect=OSError("unplugged")):
            self.k.tick()
        self.assertFalse(any(name == "request_queue" for name, _ in self.k.jobs))
        self.at += 2
        self.k.tick()
        tag = self.k.screen_tag()
        self.assertFalse(self.frames[-1].greeting)
        self.assertNotIn(("request_queue", tag), self.frames[-1].jobs)
        self.k.jobs["request_queue", tag].set_running_or_notify_cancel()
        self.k.handle(("information_change", "checkout_approvers", self.at))
        self.k.tick()
        self.finish("checkout_scope", ApprovalScope())
        self.finish("request_queue", [("Private", "Lathe · Wood")], tag=tag)
        self.assertNotIn("request_queue", self.k.data)
        self.assertNotIn("request_queue", self.k.board_data)
        self.scan("AA")
        self.assertEqual(self.k.screen.page, "details")

    def test_web_board_keeps_receiving_public_results_through_private_and_card_sessions(self):
        self.preload()
        self.display.output.size = (1920, 1080)
        self.finish("leaders", [("Public volunteer", "3 points")])
        with patch.object(self.k.web_board, "update", wraps=self.k.web_board.update) as publish:
            self.scan("AA")
            self.assertTrue(self.frames[-1].greeting)
            self.finish("opportunities", [("Member-specific task", "")])
            self.finish("bounties", {"tasks": [], "opportunities": [("Public task", "")]})
            self.finish("reservations", [("Member reservation", "")])
            self.at += 3
            self.k.tick()
            self.assertFalse(self.frames[-1].greeting)
            self.scan("AA")
            self.finish("checkout_columns", ([("Wood", "Member request")], []))
            self.scan("AA")
            self.finish("details", Details([("Kudos received", [("Private thanks", "")])]))
            self.information_card("CC", "eventbrite")
            self.finish("information", [("Card-only event", "")])
            self.at += 60
            self.k.handle(("information_change", "volunteer_credits", self.at))
            self.k.tick()
            self.finish("leaders", [("New volunteer", "5 points")])

        for call in publish.call_args_list:
            _, _, rows, displayed_board, _ = call.args
            self.assertIsNone(displayed_board)
            self.assertLessEqual(rows.keys(), {"recent", "leaders", "opportunities"})
            self.assertIn(rows.get("opportunities"), (None, [("Public task", "")]))
        self.assertEqual(rows["leaders"], [("New volunteer", "5 points")])
        self.assertEqual(self.frames[-1].data["information"], [("Card-only event", "")])
        self.assertFalse(self.k.web_board.future.done())  # A busy encoder never held up the greeting.

    def test_empty_agenda_finishes_greeting_without_replaying_it_on_member_refresh(self):
        self.preload()
        self.scan("BB", False)
        first_frame = self.frames[-1]
        self.finish("events", [])
        self.finish("opportunities", [])
        self.at += 5
        self.k.tick()
        self.assertTrue(self.frames[-1].greeting)
        self.assertTrue(first_frame.greeting)
        self.finish("reservations", [])
        self.assertFalse(self.frames[-1].greeting)
        agenda_variant = self.frames[-1].variant

        updated = {**self.pairs[1][0], "firstname": "Leigh"}
        self.k.handle(("change", "members", "update", updated))
        self.k.tick()
        self.assertEqual(self.frames[-1].member.first, "Leigh")
        self.assertFalse(self.frames[-1].greeting)
        self.assertEqual(self.frames[-1].variant, agenda_variant)

    def test_late_uncached_lookup_does_not_replace_newer_member(self):
        self.preload()
        self.scan("not-in-cache")
        self.scan("BB")
        self.finish("lookup", self.cache.lookup("AA", NOW))
        self.assertEqual(self.k.screen.member.first, "Lee")

    def test_old_tap_cannot_open_new_card_owners_page(self):
        self.scan("AA")
        old_lookup = next(t for n, t in self.k.jobs if n == "lookup")
        changed = {**self.pairs[0][1], "member_id": self.pairs[1][0]["_id"]}
        self.k.handle(("change", "cards", "update", changed))
        new_owner = directory((self.pairs[1][0], changed)).lookup("AA", NOW)
        self.finish("lookup", new_owner, tag=old_lookup)
        self.assertEqual(self.k.screen.page, "board")
        self.scan("AA")
        self.finish("lookup", new_owner)
        self.assertEqual(self.k.screen.member.first, "Lee")

    def test_current_snapshot_supersedes_inflight_direct_verification(self):
        self.k.handle(("subscribed",))
        self.k.tick()
        self.scan("AA")
        self.finish("lookup", self.cache.lookup("AA", NOW))
        self.finish("snapshot", self.cache)
        with self.assertLogs("welcomepi.app"):
            self.finish("verify", error=ConnectionError())
        self.assertTrue(self.k.trusted)
        self.assertEqual(self.k.screen.member.first, "Mara")

    def test_three_unchanged_awake_intervals_only_read_the_head(self):
        self.preload()
        self.k.settings = replace(self.k.settings, dim_after_minutes=30)
        stamp = Timestamp(int(NOW.timestamp()), 1)
        with patch.object(self.k.directory_reader, "head", return_value=("test", 0, stamp)) as head:
            for self.at in (300, 600, 900):
                self.k.tick()
                future = self.k.jobs["snapshot", self.k.epoch]
                self.finish("snapshot", future.run())
                self.assertTrue(self.k.trusted)
            self.assertEqual(head.call_count, 3)
            self.assertFalse(self.k.rails.mock_calls)

    def test_dim_headless_sleep_and_single_wake_catchup(self):
        self.preload()
        self.display.output = None
        self.k.settings = replace(self.k.settings, dim_after_minutes=1, reservation_shops=("wood",))
        self.finish("leaders", [])
        self.finish("bounties", {"tasks": [], "opportunities": []})
        self.finish("recent", [])
        self.finish("stripe", [])
        self.at = 59
        self.k.tick()
        self.assertFalse(self.k.paused)
        self.at = 60
        self.k.tick()
        self.assertTrue(self.k.paused)
        with patch.object(self.k, "submit", wraps=self.k.submit) as submit:
            self.k.handle(("directory_batch", "test", 0, 1, [("cards", "delete", self.pairs[1][1])]))
            self.assertNotIn("BB", self.k.directory.by_uid)
            self.k.handle(("directory_batch", "test", 2, 3, None))
            self.k.handle(("information_change", "reservations", self.at))
            for self.at in (300, 900, 3600, 14400, 14401):
                self.k.tick()
            self.assertEqual(self.k.screen.page, "sleep")
            submit.assert_not_called()
            # Wake with an apparently unassigned card before repair can finish.
            grant = self.local_card("BB")
            self.assertFalse(grant.is_set())
            owner = replace(self.cache.lookup("AA", NOW), uid="BB", card_id=self.pairs[1][1]["_id"])
            self.finish("lookup", owner)
            self.k.tick()
            self.k.tick()
            sources = [call.args[0] for call in submit.call_args_list]
            for name in ("snapshot", "leaders", "stripe"):
                self.assertEqual(sources.count(name), 1, name)
            self.assertFalse(grant.is_set())

    def test_live_assignment_between_ndef_read_and_acceptance(self):
        self.k.reporter = Mock()
        permission = self.local_card("DD")
        self.finish("lookup", None)
        self.assertTrue(permission.is_set())
        self.k.handle(("card_command", "DD", permission, "reservations"))
        self.assertEqual(self.k.screen.page, "board")
        self.finish("verify_command", (None, CardMatch.UNLINKED))
        self.k.reporter.count.assert_called_once_with("cards_read", int(NOW.timestamp()))
        self.assertEqual(self.k.screen.page, "board")

    def test_rejected_head_disables_an_inflight_absent_fob_result(self):
        self.k.handle(("subscribed",))
        self.k.tick()
        grant = self.local_card("CC")
        self.finish("snapshot", error=HTTPError("https://station.example", 401, "", {}, None))
        self.finish("lookup", None)
        self.assertFalse(grant.is_set())
        self.assertFalse(self.local_card("CC").is_set())
        self.assertFalse(any(name == "lookup" for name, _ in self.k.jobs))

    def test_4xx_holds_scans_for_ten_minutes_despite_mqtt_reconnects_and_gaps(self):
        self.k.handle(("subscribed",))
        self.k.tick()
        url = "https://station.example/api/welcomepi/directory/head?private-query"
        with self.assertLogs("welcomepi.app", "INFO") as logs:
            self.finish("snapshot", error=HTTPError(url, 403, "private-reason", {}, None))
            self.assertFalse(self.local_card("AA").is_set())
            self.assertFalse(any(name == "lookup" for name, _ in self.k.jobs))
        messages = "\n".join(logs.output)
        self.assertIn("directory/head", messages)
        self.assertIn("HTTP 403", messages)
        self.assertIn("Card scan at local PN532 skipped", messages)
        for text in ("MongoDB snapshot", "credential rejected", "member unknown", "private-"):
            self.assertNotIn(text, messages)
        self.at = 5
        self.k.handle(("disconnected",))
        self.k.handle(("subscribed",))
        self.k.handle(("directory_batch", "new", 0, 1, None))
        self.k.tick()
        self.assertIsNone(self.k.during_load)
        self.at = 599.99
        self.assertFalse(self.local_card("AA").is_set())
        self.k.tick()
        self.assertFalse(any(name in ("lookup", "snapshot") for name, _ in self.k.jobs))
        self.at = 600
        self.k.tick()
        self.assertIn(("snapshot", self.k.epoch), self.k.jobs)
        self.finish("snapshot", self.cache)
        self.local_card("AA")
        self.assertEqual(self.k.screen.member.first, "Mara")

    def test_reconnect_during_directory_request_preserves_denial_and_coalesces_reads(self):
        self.k.handle(("subscribed",))
        self.k.tick()
        original = ("snapshot", self.k.epoch)
        self.k.jobs[original].set_running_or_notify_cancel()
        for _ in range(3):
            self.k.handle(("disconnected",))
            self.k.handle(("subscribed",))
            self.k.tick()
            self.assertEqual([key for key in self.k.jobs if key[0] == "snapshot"], [original])
        self.finish("snapshot", error=HTTPError("https://station.example", 403, "", {}, None))
        self.at = 599
        self.k.handle(("resync",))
        self.k.tick()
        self.assertFalse(any(name == "snapshot" for name, _ in self.k.jobs))
        self.at = 600
        self.k.tick()
        self.assertIn(("snapshot", self.k.epoch), self.k.jobs)

    def test_each_new_4xx_restarts_the_timer_and_the_first_post_hold_tap_recovers(self):
        self.k.handle(("subscribed",))
        self.k.tick()
        for status in (400, 401, 404, 429, 499):
            self.at += 3  # Count from the actual error, not the request start.
            self.finish("snapshot", error=HTTPError("https://station.example", status, "", {}, None))
            self.at += 599
            self.local_card("AA")
            self.k.tick()
            self.assertFalse(any(name in ("lookup", "snapshot") for name, _ in self.k.jobs))
            self.at += 1
            self.local_card("AA")
            self.k.tick()
            self.assertIn(("snapshot", self.k.epoch), self.k.jobs)
        self.finish("snapshot", self.cache)
        self.assertEqual(self.k.screen.member.first, "Mara")

    def test_expired_directory_journal_rebuilds_after_hold_even_on_a_sleeping_kiosk(self):
        self.preload()
        self.at = 300
        self.k.tick()
        self.finish("snapshot", error=HTTPError("https://station.example/directory/changes", 410, "", {}, None))
        self.at = 14401
        self.k.tick()
        self.assertEqual(self.k.screen.page, "sleep")
        self.assertIsNone(self.k.during_load)
        self.local_card("AA")
        with patch.object(self.k.directory_reader, "read", return_value=self.cache) as read:
            self.k.tick()
            future = self.k.jobs["snapshot", self.k.epoch]
            self.finish("snapshot", future.run())
        self.assertIsNone(read.call_args.args[0])
        self.assertEqual(self.k.screen.member.first, "Mara")

    def test_non_client_errors_keep_the_short_retry_and_do_not_renew_a_hold(self):
        self.k.handle(("subscribed",))
        self.k.tick()
        self.finish("snapshot", error=HTTPError("https://station.example", 403, "", {}, None))
        self.at = 600
        self.local_card("AA")
        self.k.tick()
        self.finish("snapshot", error=HTTPError("https://station.example", 503, "", {}, None))
        self.assertTrue(any(name == "lookup" for name, _ in self.k.jobs))
        self.finish("lookup", self.cache.lookup("AA", self.k.wall()))
        self.assertEqual(self.k.screen.member.first, "Mara")
        self.assertEqual(self.k.next_snapshot, 605)
        self.at = 605
        self.k.tick()
        self.assertIn(("snapshot", self.k.epoch), self.k.jobs)

    def test_transient_directory_failures_back_off_and_success_restores_normal_polling(self):
        self.k.settings = replace(self.k.settings, dim_after_minutes=60)
        self.k.handle(("subscribed",))
        self.k.tick()
        for delay in (5, 10, 20, 40, 80, 160, 300, 300):
            self.finish("snapshot", error=HTTPError("https://station.example", 503, "", {}, None))
            self.k.handle(("directory_batch", "other", 0, 1, None))
            self.at += delay - 1
            self.k.tick()
            self.assertIsNone(self.k.during_load)
            self.at += 1
            self.k.tick()
            self.assertIn(("snapshot", self.k.epoch), self.k.jobs)
        self.finish("snapshot", self.cache)
        self.assertEqual(self.k.next_snapshot, self.at + 300)
        self.at += 300
        self.k.tick()
        self.finish("snapshot", error=TimeoutError())
        self.assertEqual(self.k.next_snapshot, self.at + 5)

    def test_paused_queued_work_and_late_station_failure(self):
        self.preload()
        self.k.settings = replace(self.k.settings, dim_after_minutes=1, reservation_shops=("wood",))
        self.k.station = Mock(metadata=None, online=True)
        self.k.tick()
        self.k.jobs["station", (self.k.stripe_revision,)].set_running_or_notify_cancel()
        queued = self.k.jobs["leaders", ("feed", self.k.feed_cache["leaders"].revision)]
        self.at = 60
        self.k.tick()
        self.assertTrue(queued.cancelled())
        with patch.object(self.k, "submit", wraps=self.k.submit) as submit:
            self.finish("station", error=OSError("offline"))
            self.k.tick()
            submit.assert_not_called()
        self.k.last_display_activity = self.at
        self.k.tick()
        self.assertIn(("leaders", ("feed", self.k.feed_cache["leaders"].revision)), self.k.jobs)

    def test_out_of_order_revocation_is_immediate_and_an_older_head_cannot_restore_trust(self):
        self.preload()
        self.local_card("AA")
        self.assertIsNotNone(self.k.screen.member)
        revoked = ("cards", "delete", {"_id": self.pairs[0][1]["_id"]})
        self.k.handle(("directory_batch", "test", 2, 3, [revoked]))
        self.assertIsNone(self.k.screen.member)
        self.assertNotIn("AA", self.k.directory.by_uid)
        self.k.tick()
        self.finish("snapshot", DirectoryRead("test", 1, None, [], int(NOW.timestamp())))
        self.assertFalse(self.k.trusted)
        self.assertFalse(self.local_card("AA").is_set())
        self.at += 5
        self.k.tick()
        self.finish("snapshot", DirectoryRead("test", 3, None, [revoked], int(NOW.timestamp())))
        self.assertTrue(self.k.trusted)
        self.assertNotIn("AA", self.k.directory.by_uid)

    def test_successful_but_lagging_directory_head_backs_off_until_caught_up(self):
        self.preload()
        self.k.settings = replace(self.k.settings, dim_after_minutes=60)
        gap = ("directory_batch", "test", 2, 3, None)
        self.k.handle(gap)
        self.k.tick()
        for delay in (5, 10, 20, 40, 80, 160, 300, 300):
            self.k.handle(gap)  # Also exercise buffered changes during a read.
            self.finish("snapshot", DirectoryRead("test", 1, None, [], int(self.k.wall().timestamp())))
            self.assertFalse(self.k.trusted)
            self.assertEqual(self.k.next_snapshot, self.at + delay)
            self.at += delay - 1
            self.k.handle(gap)
            self.k.tick()
            self.assertIsNone(self.k.during_load)
            self.at += 1
            self.k.tick()
            self.assertIn(("snapshot", self.k.epoch), self.k.jobs)
        self.finish("snapshot", DirectoryRead("test", 3, None, [], int(self.k.wall().timestamp())))
        self.assertTrue(self.k.trusted)
        self.assertEqual(self.k.next_snapshot, self.at + 300)
        self.k.handle(("directory_batch", "test", 4, 5, None))
        self.k.tick()
        self.finish("snapshot", DirectoryRead("test", 3, None, [], int(self.k.wall().timestamp())))
        self.assertEqual(self.k.next_snapshot, self.at + 5)

    def test_silent_final_revocation_is_applied_on_the_next_awake_check(self):
        self.preload()
        self.at = 299
        self.local_card("AA")
        self.assertIsNotNone(self.k.screen.member)
        self.at = 300
        self.k.tick()
        card = self.pairs[0][1]
        self.finish("snapshot", DirectoryRead("test", 1, None, [("cards", "delete", {"_id": card["_id"]})],
                                              int(self.k.wall().timestamp())))
        self.assertIsNone(self.k.screen.member)
        self.assertNotIn("AA", self.k.directory.by_uid)

    def test_day_rollover_while_board_visible(self):
        self.finish("bounties", {"tasks": [], "opportunities": []})
        first = self.k.screen_tag()
        self.at = (datetime(2026, 11, 23, 5, tzinfo=UTC) - NOW).total_seconds()
        self.k.screen.last_activity = self.k.last_display_activity = self.at - 300
        self.k.tick()
        self.assertNotEqual(first, self.k.screen_tag())
        self.assertIn(("bounties", ("feed", self.k.feed_cache["bounties"].revision)), self.k.jobs)

    def test_location_filter_logs_activity_and_updates_board_without_welcoming(self):
        self.preload()
        self.scan("AA")  # Local taps do not go into the recent door history.
        old_activity = self.k.screen.last_activity
        self.at += 10
        now = self.k.wall()
        stamp = int(now.timestamp())
        activity = DoorFeed()
        payload = f'welcome {stamp} {{"document": {{"_id": {stamp}, "name": "Lee", "uid": "BB", "reader": "Side door"}}}}'
        refused = activity.message("activity/checkins/activeMember/side-reader", payload.encode(), False, now, self.at)
        with self.assertLogs("welcomepi.app", "INFO") as messages:
            self.k.handle(refused)
            self.k.tick()
        self.assertIn("Side door", messages.output[0])
        self.assertIn("side-reader", messages.output[0])
        self.assertNotIn("BB", messages.output[0])
        self.assertIn("location", messages.output[0])
        self.assertEqual(messages.records[0].levelname, "WARNING")
        self.assertEqual((self.k.screen.member.first, self.k.screen.last_activity), ("Mara", old_activity))
        self.assertEqual([name for name, _ in self.k.recent.rows(now)], ["Lee"])

        self.k.screen.show("board", self.at)
        self.k.tick()
        self.assertEqual(self.frames[-1].data["recent"], self.k.recent.rows(now))
        self.at += 2
        now = self.k.wall()
        stamp = int(now.timestamp())
        payload = f'processed {stamp} {{"document": {{"_id":{stamp},"uid":"BB","time":{stamp},"where":"DOOR a","reader":"Side door"}}}}'
        self.k.handle(activity.message("activity/checkins/BB", payload.encode(), False, now, self.at))
        self.k.tick()
        self.assertEqual((self.k.screen.page, self.k.screen.member.first), ("agenda", "Lee"))
        self.assertEqual(len(self.k.recent.rows(now)), 1)

    def test_topic_reader_is_logged_but_does_not_supply_a_missing_location(self):
        self.preload()
        stamp = int(NOW.timestamp())
        payload = f'welcome {stamp} {{"document": {{"_id": {stamp}, "name": "River"}}}}'
        event = DoorFeed().message("activity/checkins/Door A", payload.encode(), False, NOW, self.at)
        with self.assertLogs("welcomepi.app", "INFO") as log:
            self.k.handle(event)
        self.k.tick()
        self.assertIn("activity/checkins/Door A (blank:)", log.output[0])
        self.assertEqual((self.k.screen.page, self.k.board_data["recent"]), ("board", [("River", "10:00 AM")]))

    def test_name_only_welcome_then_document_uid_on_another_feed(self):
        self.preload()
        now = self.k.wall()
        stamp = int(now.timestamp())
        feed = DoorFeed()
        brief = f'welcome {stamp} {{"document": {{"_id": {stamp}, "name": "Lee", "where": "Door A"}}}}'
        # The last topic segment happens to match another member's card.
        frame_count = len(self.frames)
        self.k.handle(feed.message("activity/checkins/activeMember/AA", brief.encode(), False, now, self.at))
        self.k.tick()
        first = self.frames[frame_count]
        self.assertEqual((first.page, first.record_first, first.member), ("welcome", "Lee", None))
        full = f'insert {stamp} {{_id: 123, uid: "BB", holder: "Lee Example", where: "Door A", time: {stamp}}}'
        self.k.handle(feed.message("checkins/insert", full.encode(), False, now, self.at))
        self.k.tick()
        self.assertEqual((self.k.screen.page, self.k.screen.member.uid), ("agenda", "BB"))
        self.assertEqual(self.k.recent.rows(now), [("Lee", "10:00 AM")])
        self.k.dirty = True
        self.k.tick()
        self.assertTrue(self.frames[-1].greeting)
        self.assertEqual(self.frames[-1].variant, first.variant)

    def test_uid_selects_its_owner_even_when_a_namesakes_full_name_is_in_the_record(self):
        self.pairs[0][0].update(firstname="Lee", lastname="Brook")
        self.pairs[1][0]["lastname"] = "Lake"
        self.preload()
        first = self.named_checkin("Lee Brook", "BB")
        self.assertEqual((first.page, first.record_first, first.member, first.data), ("welcome", "Lee", None, {}))
        self.assertFalse(any(name in ("lookup", "reservations", "details") for name, _ in first.jobs))
        self.k.tick()
        member = self.k.screen.member
        self.assertEqual((self.k.screen.page, member.member_id, member.last),
                         ("agenda", self.pairs[1][0]["_id"], "Lake"))
        self.assertFalse(any(name == "lookup" for name, _ in self.k.jobs))
        rows = [("Wood shop", "3:00 PM")]
        self.finish("reservations", rows)
        self.at += 3
        self.k.tick()
        self.assertEqual((self.frames[-1].greeting, self.frames[-1].data["reservations"]), (False, rows))
        self.scan("BB")
        self.assertEqual((self.k.screen.page, self.k.screen.member.uid), ("agenda", "BB"))
        self.scan("BB")
        self.assertEqual(self.k.screen.page, "checkouts")
        self.scan("BB")
        self.assertEqual((self.k.screen.page, self.k.screen.member.uid), ("details", "BB"))

    def test_cold_uid_lookup_starts_after_first_frame_and_uses_card_instead_of_recorded_name(self):
        with patch.object(self.k, "submit", wraps=self.k.submit) as submit:
            first = self.named_checkin("Mara", "bb")
            self.assertEqual((first.page, first.record_first, first.member), ("welcome", "Mara", None))
            self.assertFalse(any(name in ("lookup", "reservations") for name, _ in first.jobs))
            self.k.tick()
            lookup, = [c for c in submit.call_args_list if c.args[0] == "lookup"]
            self.assertEqual(lookup.args[2:4], (self.k.rails.scan_identity, "BB"))
        self.finish("lookup", self.cache.lookup("BB", NOW))
        self.k.tick()
        self.assertEqual(self.k.screen.member.member_id, self.pairs[1][0]["_id"])
        rows = [("Assembly bench", "9:00 AM")]
        self.finish("reservations", rows)
        self.at += 3
        self.k.tick()
        frame = self.frames[-1]
        self.assertEqual((frame.page, frame.member.first, frame.greeting, frame.data["reservations"]),
                         ("agenda", "Lee", False, rows))

    def test_missing_uid_keeps_greeting_public_even_with_a_unique_cached_name_and_member_id(self):
        self.preload()
        first = self.named_checkin("Mara", member_id=self.pairs[0][0]["_id"])
        self.assertEqual(first.record_first, "Mara")
        self.k.tick()
        self.assertEqual((self.k.screen.page, self.k.screen.member), ("welcome", None))
        self.assertFalse(any(name in ("lookup", "reservations", "details") for name, _ in self.k.jobs))
        self.scan("AA")
        self.assertEqual((self.k.screen.page, self.k.screen.member.uid), ("agenda", "AA"))

    def test_ineligible_or_unknown_card_keeps_private_data_off_the_screen(self):
        self.pairs[0][1]["validity"] = "revoked"
        self.preload()
        for uid, name in (("AA", "Lee"), ("UNKNOWN", "Mara")):
            with self.subTest(uid=uid):
                self.at += 1
                self.named_checkin(name, uid)
                self.k.tick()
                with self.assertLogs("welcomepi.app", level="WARNING") as logs:
                    self.finish("lookup", None, known=uid == "AA")
                self.assertEqual([r.levelname for r in logs.records], ["WARNING" if uid == "AA" else "ERROR"])
                self.assertIsNone(self.k.screen.member)
                self.assertFalse(any(name in ("reservations", "details") for name, _ in self.k.jobs))

    def test_late_card_lookup_cannot_replace_a_newer_name_only_arrival_at_the_same_door(self):
        self.named_checkin("Lee", "BB")
        self.k.tick()
        old = next(tag for name, tag in self.k.jobs if name == "lookup")
        self.k.jobs["lookup", old].set_running_or_notify_cancel()
        self.at += 1
        self.k.handle(("checkin", Checkin(self.k.wall(), name="Lee", location="Door A"),
                       self.at, "activity/checkins/activeMember/reader-A", True))
        self.k.tick()
        self.finish("lookup", self.cache.lookup("BB", NOW), tag=old)
        self.assertEqual((self.k.screen.page, self.k.screen.record_first, self.k.screen.member), ("welcome", "Lee", None))
        self.assertFalse(any(name in ("reservations", "details") for name, _ in self.k.jobs))

    def test_earlier_card_lookup_cannot_open_an_agenda_while_a_newer_uid_only_record_waits(self):
        self.named_checkin("Mara", "AA")
        old = next(tag for name, tag in self.k.jobs if name == "lookup" and tag[0] == "AA")
        self.at += 1
        self.k.handle(("checkin", Checkin(self.k.wall(), uid="BB", location="Door A"),
                       self.at, "activity/checkins/activeMember/reader-A", True))
        self.k.tick()
        new = next(tag for name, tag in self.k.jobs if name == "lookup" and tag[0] == "BB")
        self.finish("lookup", self.cache.lookup("AA", NOW), tag=old)
        self.assertIsNone(self.k.screen.member)
        self.assertFalse(any(name == "reservations" for name, _ in self.k.jobs))
        self.finish("lookup", self.cache.lookup("BB", NOW), tag=new)
        self.assertEqual((self.k.screen.page, self.k.screen.member.first, self.k.screen.member.uid), ("agenda", "Lee", "BB"))

    def test_cached_agenda_survives_a_namesake_and_closes_on_card_revocation(self):
        self.preload()
        self.named_checkin("Mara", "AA")
        self.k.tick()
        self.finish("reservations", [("Laser", "3:00 PM")])
        self.k.handle(("change", "members", "insert", records("Mara", "CC")[0]))
        self.k.tick()
        self.assertEqual(self.k.screen.member.member_id, self.pairs[0][0]["_id"])
        self.k.handle(("change", "cards", "update", {**self.pairs[0][1], "validity": "revoked"}))
        self.k.tick()
        self.assertEqual((self.frames[-1].page, self.k.screen.member), ("board", None))
        self.assertNotIn("reservations", self.frames[-1].data)

    def test_live_records_with_different_labels_update_one_history_entry_by_card(self):
        self.preload()
        self.named_checkin("Outdated Holder", "BB", member_id=self.pairs[0][0]["_id"])
        self.at += 10
        latest = Checkin(self.k.wall(), uid="bb", name="Another Label", location="Side door")
        self.k.handle(("checkin", latest, self.at, "activity/checkins/reader-B", True))
        self.k.tick()
        arrival, = self.k.recent.entries
        self.assertEqual((arrival.member_id, arrival.name, arrival.at),
                         (self.pairs[1][0]["_id"], "Lee", self.k.wall()))

    def test_name_only_welcome_times_out_and_preserves_private_details(self):
        self.preload()
        record = Checkin(NOW, name="River Example", location="Door A")
        self.k.handle(("checkin", record, self.at, "activity/checkins/#", True))
        self.k.tick()
        self.assertEqual(self.k.screen.record_first, "River")
        self.at += 120
        self.k.tick()
        self.assertEqual(self.k.screen.page, "board")
        self.scan("AA")
        self.scan("AA")
        self.assertEqual(self.k.screen.page, "checkouts")
        self.k.handle(("checkin", record, self.at, "activity/checkins/#", True))
        self.k.tick()
        self.assertEqual((self.k.screen.page, self.k.screen.member.first), ("checkouts", "Mara"))

    def test_startup_seed_merges_with_mqtt_and_board_refreshes_from_memory(self):
        with patch.object(self.k, "submit", wraps=self.k.submit) as submit:
            self.preload()
            old = Checkin(NOW - timedelta(hours=1), uid="AA", name="Mara", location="Door A")
            live = Checkin(NOW, uid="AA", name="Mara", location="Door A")
            self.k.handle(("checkin", live, self.at, "checkins/insert", True))
            self.k.tick()
            self.assertEqual(self.k.screen.page, "agenda")
            self.finish("recent", [old, Checkin(NOW - timedelta(hours=15), uid="BB", name="Lee")])
            self.k.handle(("disconnected",))
            self.k.tick()
            self.assertEqual(self.k.board_data["recent"], [("Mara", "10:00 AM"), ("Lee", "7 PM")])
            self.k.handle(("subscribed",))
            self.at = 14 * 3600  # Midnight in Manchester.
            self.k.screen.last_activity = self.at - 300
            self.k.tick()
            self.assertEqual(self.k.board_data["recent"], [("Mara", "10 AM")])
            self.at += 2 * 3600 + 61
            self.k.screen.last_activity = self.at - 300
            self.k.tick()
            self.assertEqual(self.k.board_data["recent"], [])
            self.assertEqual(sum(c.args[0] == "recent" for c in submit.call_args_list), 1)

    def test_broker_offline_during_startup_still_seeds_once_and_accepts_history_after_failure(self):
        self.at = 6
        self.k.tick()
        with self.assertLogs("welcomepi.app", "ERROR"):
            self.finish("recent", error=ConnectionError("seed unavailable"))
        self.at += 60
        self.k.tick()
        self.assertFalse(any(name == "recent" for name, tag in self.k.jobs))
        history = Checkin(NOW - timedelta(hours=2), uid="BB", name="Lee", location="Door A")
        self.k.handle(("checkin", history, self.at, "checkins/insert", False))
        self.k.tick()
        self.assertEqual((self.k.screen.page, self.k.board_data["recent"]), ("board", [("Lee", "8:00 AM")]))

    def test_ledger_failure_is_visible_only_on_requested_page(self):
        self.preload()
        self.scan("AA")
        self.scan("AA")
        self.scan("AA")
        with self.assertLogs("welcomepi.app"):
            self.finish("details", error=ConnectionError())
        self.assertIn("temporarily unavailable", self.k.data["details"].sections[0][1][0][0])
        self.scan("AA")
        self.assertEqual((self.k.screen.page, self.frames[-1].data), ("board", {"recent": []}))

    def test_a_fuller_copy_of_an_earlier_door_tap_respects_the_intervening_local_card(self):
        self.preload()
        for pending in (True, False):
            with self.subTest(pending=pending):
                feed = DoorFeed()
                self.at += 1
                stamp = int(self.k.wall().timestamp())

                def deliver(topic, operation, doc):
                    body = {"time": stamp, "where": "Door A", **doc}
                    payload = f"{operation} {stamp} {json_util.dumps(body)}".encode()
                    self.k.handle(feed.message(topic, payload, False, self.k.wall(), self.at))
                    self.k.tick()

                deliver("activity/checkins/activeMember/reader", "welcome", {"_id": stamp, "name": "Lee"})
                self.at += 1
                grant = self.local_card("CC")
                self.assertTrue(grant.is_set())
                if not pending:
                    self.k.handle(("card_command", "CC", grant, "rates"))
                self.at += 1
                full = {"_id": "stored", "uid": "BB", "holder": "Lee Example"}
                deliver("checkins/insert", "insert", full)
                deliver("checkins/insert", "insert", full)
                if pending:
                    self.k.handle(("card_command", "CC", grant, "rates"))
                self.assertEqual(self.k.screen.page, "rates")
                self.at += 1
                deliver("checkins/insert", "insert", {**full, "_id": "next"})
                self.assertEqual((self.k.screen.page, self.k.screen.member.uid), ("agenda", "BB"))
