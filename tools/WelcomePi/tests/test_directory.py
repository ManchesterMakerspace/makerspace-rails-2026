from concurrent.futures import CancelledError
from datetime import datetime, timedelta
from io import BytesIO
import json
import os
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from uuid import uuid4

from bson import ObjectId
from bson.timestamp import Timestamp
from pymongo import MongoClient
from pymongo.write_concern import WriteConcern

from welcomepi import polling
from welcomepi.data import RailsData
from welcomepi.directory import DirectoryReader
from welcomepi.state import UTC


class Dispatch(TestCase):
    def test_already_issued_query_can_finish_but_next_cursor_batch_and_fallback_are_paused(self):
        db = Mock()
        database = polling.ReadDatabase(db)
        source = Mock()
        db.__getitem__ = Mock(return_value=source)
        issued = iter([{"_id": 1}, {"_id": 2}])
        source.aggregate.return_value = issued
        paused = False

        def work():
            nonlocal paused
            cursor = database["members"].aggregate([])
            self.assertEqual(next(cursor), {"_id": 1})
            paused = True
            with self.assertRaises(CancelledError):
                next(cursor)
            with self.assertRaises(CancelledError):
                database["cards"].find_one({"uid": "AB"})

        polling.run(lambda: paused, work)
        self.assertEqual(next(issued), {"_id": 2})
        source.find_one.assert_not_called()


class Bearer(TestCase):
    def test_head_and_journal_identify_the_kiosk_and_send_the_station_token(self):
        source = Mock()
        source.station.rails_uri = "https://example.org"
        source.station.token = "station-token"
        source.station.custom_headers = (("X-Kiosk", "front:desk"),)
        stamp = int(datetime.now(UTC).timestamp())
        responses = [
            {"generation": "g", "revision": 2, "snapshotTime": [stamp, 1]},
            {"generation": "g", "target": 2, "after": 2, "changes": []},
        ]
        with patch("welcomepi.station.build_opener") as opener:
            send = opener.return_value.open
            send.side_effect = [BytesIO(json.dumps(body).encode()) for body in responses]
            reader = DirectoryReader(source)
            generation, revision, _ = reader.head()
            reader.page(generation, revision, revision)
        self.assertEqual(send.call_count, 2)
        for call in send.call_args_list:
            request = call.args[0]
            self.assertIn("WelcomePi/1.0", request.get_header("User-agent"))
            self.assertEqual(request.get_header("X-kiosk"), "front:desk")
            self.assertEqual(request.get_header("Authorization"), "Bearer station-token")

    def test_rejected_token_never_reads_mongo_metadata_or_directory(self):
        for code in (401, 403, 503):
            source = Mock()
            source.station.rails_uri = "https://example.org"
            reader = DirectoryReader(source)
            error = HTTPError("https://example.org", code, "unavailable", {}, None)
            with patch("welcomepi.station.request", side_effect=error), self.assertRaises(HTTPError):
                reader.read(None, 0, lambda: None)
            source.db.assert_not_called()
            self.assertFalse(source.db.mock_calls)

    def test_bearer_repair_reads_the_reported_id_at_the_verified_time(self):
        key = ObjectId()
        stamp = Timestamp(int(datetime.now(UTC).timestamp()), 7)
        source = Mock()
        source.station.rails_uri = "https://station.example"
        source.station.token = "station-token"
        reader = DirectoryReader(source)
        head = {"generation": "g", "revision": 2, "snapshotTime": [stamp.time, stamp.inc]}
        page = {"generation": "g", "target": 2, "after": 2,
                "changes": [{"collection": "cards", "id": {"$oid": str(key)}, "deleted": True}]}
        with patch("welcomepi.station.request", side_effect=[head, page]) as request, \
                patch.object(reader, "records", return_value=[]) as records:
            repair = reader.read("g", 1, lambda: None)
        self.assertEqual(repair.changes, [("cards", "delete", {"_id": key})])
        records.assert_called_once_with("cards", [key], stamp)
        self.assertEqual([c.args for c in request.call_args_list], [
            ("station-token", "https://station.example/api/welcomepi/directory/head"),
            ("station-token", "https://station.example/api/welcomepi/directory/changes?generation=g&after=1&target=2")])
        self.assertFalse(source.db.mock_calls)

    def test_expired_and_rejected_change_pages_reach_the_hold_timer_without_an_immediate_head_read(self):
        source = Mock()
        source.station.rails_uri = "https://example.org"
        reader = DirectoryReader(source)
        for code in (401, 410, 429):
            with patch.object(reader, "head", return_value=("g", 3, Timestamp(1, 1))) as head, \
                    patch("welcomepi.station.request", side_effect=HTTPError("", code, "", {}, None)):
                with self.assertRaises(HTTPError) as failure:
                    reader.read("g", 2, lambda: None)
                self.assertEqual(failure.exception.code, code)
                head.assert_called_once()
        self.assertFalse(source.db.mock_calls)


@skipUnless(os.environ.get("WELCOMEPI_TEST_MONGO_PORT"), "requires a disposable MongoDB replica set")
class Tokenless(TestCase):
    def setUp(self):
        client = MongoClient("127.0.0.1", int(os.environ["WELCOMEPI_TEST_MONGO_PORT"]), tz_aware=True)
        self.addCleanup(client.close)
        self.db = client.get_database("welcomepi_test_" + uuid4().hex, write_concern=WriteConcern("majority"))
        self.addCleanup(client.drop_database, self.db.name)
        self.reader = DirectoryReader(RailsData(lambda: self.db))
        self.a, self.b, self.card = ObjectId(), ObjectId(), ObjectId()
        self.db.members.insert_many([{"_id": self.a, "firstname": "Before"}, {"_id": self.b, "firstname": "After"}])
        self.db.cards.insert_one({"_id": self.card, "uid": "AB", "member_id": self.a})
        self.pin(0)

    def pin(self, revision, generation="g"):
        stamp = self.db.command("ping")["operationTime"]
        self.db.welcomepi_directory_head.replace_one({"_id": "directory"}, {
            "generation": generation, "revision": revision, "snapshotTime": [stamp.time, stamp.inc]}, upsert=True)

    def test_cold_snapshot_then_tokenless_targeted_repair_and_tombstone(self):
        self.db.cards.update_one({"_id": self.card}, {"$set": {"member_id": self.b}})
        cold = self.reader.read(None, 0, lambda: None)
        self.assertEqual(cold.snapshot.cards[self.card]["member_id"], self.a)
        self.db.members.delete_one({"_id": self.a})
        for revision, collection, key in ((1, "cards", self.card), (2, "members", self.a)):
            self.db.welcomepi_directory_changes.insert_one({"generation": "g", "revision": revision,
                "collection": collection, "id": key, "deleted": collection == "members",
                "expiresAt": datetime.now(UTC) + timedelta(days=7)})
        self.pin(2)
        self.db.cards.delete_one({"_id": self.card})  # A later source change must not leak through this target.
        repair = self.reader.read("g", 0, lambda: None)
        self.assertIsNone(repair.snapshot)
        self.assertEqual(repair.revision, 2)
        for change in repair.changes:
            cold.snapshot.update(*change)
        self.assertEqual(cold.snapshot.cards[self.card]["member_id"], self.b)
        self.assertNotIn(self.a, cold.snapshot.members)

    def test_three_unchanged_board_intervals_issue_only_head_reads_for_the_directory(self):
        source = self.reader.source
        now = datetime.now(UTC)
        self.db.volunteer_credits.insert_one({"member_id": self.a, "status": "approved", "credit_value": 3})
        shop = self.db.shops.insert_one({"name": "Wood"}).inserted_id
        source.shop_names = ("wood",)
        self.db.reservations.insert_one({"title": "Booking", "shop_id": shop, "reservation_scope": "shop",
            "member_id": self.a, "start_at": now, "end_at": now + timedelta(hours=1), "status": "approved"})
        source.directory_members = self.reader.read(None, 0, lambda: None).snapshot.members
        self.db.command("profile", 2)
        try:
            for _ in range(3):
                self.assertEqual(self.reader.read("g", 0, lambda: None).changes, [])
                self.assertEqual(source.leaderboard()[0][0], "Before")
                self.assertEqual(source.reservation_stripe(now)[0].owner, "Before")
                source.opportunities(None, now, 10)
        finally:
            self.db.command("profile", 0)
        commands = [event["command"] for event in self.db["system.profile"].find({"command": {"$exists": True}})]
        collections = [cmd.get("find", cmd.get("aggregate")) for cmd in commands]
        self.assertEqual(collections.count("welcomepi_directory_head"), 3)
        self.assertTrue({"members", "cards"}.isdisjoint(collections))
        for cmd in commands:
            for stage in cmd.get("pipeline", []):
                self.assertNotIn(stage.get("$lookup", {}).get("from"), ("members", "cards"))

    def test_expired_page_resnapshots_and_old_source_time_fails_closed(self):
        self.pin(5)
        result = self.reader.read("g", 0, lambda: None)
        self.assertIsNotNone(result.snapshot)
        self.assertEqual(result.revision, 5)
        self.pin(0, generation="new")
        self.assertEqual(self.reader.read("g", 5, lambda: None).generation, "new")
        self.db.welcomepi_directory_head.update_one({}, {"$set": {"snapshotTime": [1, 1]}})
        with self.assertRaisesRegex(ValueError, "stale"):
            self.reader.read("new", 0, lambda: None)
