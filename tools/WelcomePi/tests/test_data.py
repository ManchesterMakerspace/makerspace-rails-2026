from dataclasses import replace
from datetime import datetime, timedelta
import os
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from bson import ObjectId
import mongomock
from pymongo import MongoClient
from pymongo.errors import ServerSelectionTimeoutError

from welcomepi.data import RailsData
from welcomepi.impact import Metric, WeeklyImpact, read_impact
from welcomepi.ledger import LedgerData
from welcomepi.state import ApprovalScope, CardMatch, EASTERN, UTC, day_bounds


class Reads(TestCase):
    def setUp(self):
        port = os.environ.get("WELCOMEPI_TEST_MONGO_PORT")
        if port:
            client = MongoClient("127.0.0.1", int(port), tz_aware=True, serverSelectionTimeoutMS=3000)
            self.addCleanup(client.close)
        else:
            client = mongomock.MongoClient(tz_aware=True)
        prefix = "welcomepi_test_" + uuid4().hex
        self.db, self.ledger_db = client[prefix], client[prefix + "_ledger"]
        if port:
            self.addCleanup(client.drop_database, self.db.name)
            self.addCleanup(client.drop_database, self.ledger_db.name)
        self.source = RailsData(lambda: self.db, ["space"])
        self.ledger = LedgerData(lambda: self.ledger_db, self.source, {"U999"}, "")
        self.now = datetime(2026, 11, 23, 3, tzinfo=UTC)  # Sunday 10 pm in Manchester
        self.today = datetime(2026, 11, 22, tzinfo=UTC)  # Mongoid Date
        self.id = ObjectId()
        self.uid = "0004B0"
        self.db.members.insert_one({"_id": self.id, "firstname": "Robin", "lastname": "Demo",
                                    "status": "activeMember", "expirationTime": int(self.now.timestamp() + 86400) * 1000})
        self.db.cards.insert_one({"uid": self.uid, "validity": "activeMember", "member_id": self.id})
        self.member = self.source.identity(self.uid, self.now)

    def test_exact_unique_card_and_unexpired_unmerged_member(self):
        self.assertEqual(self.member, self.source.identity(self.uid, self.now))
        self.assertEqual(self.member, self.source.identity(self.uid.lower(), self.now))
        self.assertIsNone(self.source.identity("04B0", self.now))
        self.assertEqual(self.source.scan_identity("04B0", self.now), (None, CardMatch.ABSENT))
        self.assertEqual(self.source.scan_identity(self.uid, self.now + timedelta(days=1)), (None, CardMatch.LINKED))
        self.assertIsNone(self.source.identity(self.uid, self.now + timedelta(days=1)))
        self.db.members.update_one({"_id": self.id}, {"$set": {"merged_at": self.now}})
        self.assertEqual(self.source.scan_identity(self.uid, self.now), (None, CardMatch.UNLINKED))
        self.db.members.update_one({"_id": self.id}, {"$unset": {"merged_at": ""}})
        self.db.cards.insert_one({"uid": self.uid.lower(), "validity": "lost"})
        self.assertEqual(self.source.scan_identity(self.uid, self.now), (None, CardMatch.UNLINKED))
        self.assertIsNone(self.source.identity(self.uid, self.now))

    def test_impact_counts_signoffs_verified_tours_and_dashboard_members_in_window(self):
        start = self.now - timedelta(days=7)
        older, future = start - timedelta(milliseconds=1), self.now + timedelta(milliseconds=1)
        for changes in [{}, {"checked_out_at": start}, {"checked_out_at": older}, {"checked_out_at": future},
                        {"revoked_at": self.now}, {"renewed_from_id": ObjectId()}, {"reinstated_from_id": ObjectId()}]:
            self.db.tool_checkouts.insert_one({"checked_out_at": self.now, **changes})
        for changes in [{}, {"title": "Give a TOUR", "parent_task_id": ObjectId(), "completed_at": start},
                        {"status": "repeatable"}, {"status": "pending"}, {"title": "Setup", "description": "Tour"},
                        {"completed_at": older}, {"completed_at": future}]:
            self.db.volunteer_tasks.insert_one({"title": "Open house tours", "status": "completed",
                                                "completed_at": self.now, **changes})
        for changes in [{}, {"status": "pending", "startDate": start}, {"firstname": "Landlord"}, {"lastname": "Fob"},
                        {"status": "nonMember"}, {"startDate": older}, {"startDate": future}, {"merged_at": self.now}]:
            self.db.members.insert_one({"startDate": self.now, "status": "activeMember", **changes})
        self.assertEqual(read_impact(self.source, self.ledger, self.now),
                         WeeklyImpact({Metric.TOOL_SIGNOFFS: 2, Metric.TOURS: 2, Metric.NEW_MEMBERS: 2}))

    def test_skills_windows_filter_hidden_catalog_and_count_only_new_grants(self):
        shop, tool = ObjectId(), ObjectId()
        self.db.shops.insert_one({"_id": shop, "name": "Studio", "color_id": "24"})
        self.db.tools.insert_one({"_id": tool, "name": "Press", "shop_id": shop, "notes": "private"})
        for days in (0, 1, 3, 7, 30, 60, 90, 91):
            self.db.tool_checkouts.insert_one({"tool_id": tool, "checked_out_at": self.now - timedelta(days=days)})
        for field in ("revoked_at", "renewed_from_id", "reinstated_from_id"):
            self.db.tool_checkouts.insert_one({"tool_id": tool, "checked_out_at": self.now, field: self.now})
        for days, count in ((1, 2), (3, 3), (7, 4), (30, 5), (60, 6), (90, 7)):
            skill, = self.source.skills(days, self.now)
            self.assertEqual((skill.name, skill.shop, skill.color_id, skill.count), ("Press", "Studio", "24", count))
        for collection, record in ((self.db.tools, tool), (self.db.shops, shop)):
            collection.update_one({"_id": record}, {"$set": {"disabled": True}})
            self.assertEqual(self.source.skills(30, self.now), ())
            collection.update_one({"_id": record}, {"$unset": {"disabled": ""}})

    def test_skills_score_each_signoff_at_inclusive_age_boundaries_and_reweight_on_refresh(self):
        shop = self.db.shops.insert_one({"name": "Wood"}).inserted_id
        tick = timedelta(milliseconds=1)
        for minutes, before, after in ((15, 10, 4), (120, 4, 2), (1440, 2, 1)):
            tool = self.db.tools.insert_one({"name": str(minutes), "shop_id": shop}).inserted_id
            boundary = self.now - timedelta(minutes=minutes)
            for stamp in (boundary + tick, boundary, boundary - tick, self.now + timedelta(hours=1)):
                self.db.tool_checkouts.insert_one({"tool_id": tool, "checked_out_at": stamp})
            for offset, expected in ((timedelta(), 2 * before + after), (tick, before + 2 * after)):
                rows = self.source.skills(3, self.now + offset)
                skill = next(row for row in rows if row.name == str(minutes))
                self.assertEqual((skill.count, skill.score), (3, expected))

    def test_skills_promote_only_the_last_eligible_checkout_id_in_receipt_order(self):
        shop = self.db.shops.insert_one({"name": "Studio"}).inserted_id
        tools = [self.db.tools.insert_one({"name": "Press", "shop_id": shop, "disabled": i == 2}).inserted_id
                 for i in range(3)]

        def grant(index, **changes):
            return self.db.tool_checkouts.insert_one({"tool_id": tools[index], "checked_out_at": self.now,
                                                      "approval_batch_id": "group", **changes}).inserted_id

        first, last = grant(0), grant(1)
        grant(0)
        excluded = (grant(2), grant(0, revoked_at=self.now), grant(0, renewed_from_id=ObjectId()),
                    grant(0, reinstated_from_id=ObjectId()), grant(0, checked_out_at=self.now - timedelta(days=2)))
        rows = self.source.skills(1, self.now, (first, last, *excluded))
        self.assertEqual(sorted((s.count, s.score, s.promoted_by) for s in rows), [(1, 21, last), (2, 20, None)])
        rows = self.source.skills(1, self.now, (last, first))
        self.assertEqual(sorted((s.count, s.score, s.promoted_by) for s in rows), [(1, 10, None), (2, 11, first)])
        self.db.tool_checkouts.update_one({"_id": first}, {"$set": {"revoked_at": self.now}})
        rows = self.source.skills(1, self.now, (first,))
        self.assertEqual([(s.count, s.score, s.promoted_by) for s in rows], [(1, 10, None)] * 2)

    def test_busy_slices_use_canonical_stamps_and_partition_the_dst_boundary(self):
        end = datetime(2026, 11, 2, 5, 30, tzinfo=UTC)
        boundary = end - timedelta(days=1)
        for doc in ({"timeOf": boundary}, {"time": "2026-11-01T01:45:00-05:00"},
                    {"_id": str(int((boundary - timedelta(minutes=1)).timestamp() * 1000))},
                    {"timeOf": end}, {"timeOf": end + timedelta(days=1), "time": boundary}):
            self.db.checkins.insert_one(doc)
        recent = self.source.busy_slice(end)
        older = self.source.busy_slice(boundary)
        self.assertEqual((recent[1], older[1], sum(recent.values()), sum(older.values())), (2, 1, 2, 1))
        self.assertEqual(recent[2], 0)
        self.assertNotIn(23, self.source.busy_slice(datetime(2026, 3, 8, 20, tzinfo=UTC)))
        self.assertNotIn(2, self.source.busy_slice(datetime(2026, 3, 8, 20, tzinfo=UTC)))

    def test_impact_adds_concluded_public_occurrences_and_closed_volunteer_events(self):
        start = self.now - timedelta(days=7)
        for changes in [{}, {"ends_at": start, "status": "ended"}, {"ends_at": start - timedelta(seconds=1)},
                        {"ends_at": self.now + timedelta(seconds=1)}, {"status": "canceled"}, {"status": "draft"},
                        {"invalidated_at": start}, {"listed": False}, {"restricted": True}, {"series_parent": True},
                        {"organization_id": "other"}]:
            self.db.eventbrite_events.insert_one({"name": "Open house", "listed": True, "status": "live",
                "starts_at": start - timedelta(days=1), "ends_at": self.now, "organization_id": "space", **changes})
        for changes in [{"event_date": self.today}, {"event_date": self.today - timedelta(days=6)},
                        {"event_date": None, "closed_at": start}, {"event_date": self.today + timedelta(days=1)},
                        {"event_date": self.today - timedelta(days=7), "closed_at": self.now},
                        {"closed_at": start - timedelta(seconds=1)}, {"event_date": self.today, "status": "open"}]:
            self.db.volunteer_events.insert_one({"title": "Open house", "status": "closed", **changes})
        self.assertEqual(read_impact(self.source, self.ledger, self.now).totals, {Metric.EVENTS: 5})

    def test_impact_rounds_net_points_half_up_then_omits_nonpositive_display_values(self):
        start = self.now - timedelta(days=7)
        for amount, status, stamp in [(10.25, "approved", start), (-1.75, "reversal", self.now),
                                      (50, "pending", self.now), (100, "rejected", self.now),
                                      (20, "approved", start - timedelta(seconds=1))]:
            self.db.volunteer_credits.insert_one({"credit_value": amount, "status": status, "created_at": stamp})
        self.assertEqual(read_impact(self.source, self.ledger, self.now).totals, {Metric.VOLUNTEER_POINTS: 9})
        # 0.4, zero and a negative balance each disappear from the list.
        for adjustment in (-8.1, -0.4, -1):
            self.db.volunteer_credits.insert_one({"credit_value": adjustment, "status": "reversal",
                                                  "created_at": self.now})
            self.assertEqual(read_impact(self.source, self.ledger, self.now), WeeklyImpact({}))

    def test_impact_counts_only_ledger_grants_and_distinct_group_receipts_within_seven_elapsed_days(self):
        end = datetime(2026, 11, 1, 7, 0, tzinfo=UTC)  # Window includes the fall-back hour.
        start = end - timedelta(days=7)
        docs = [{"kind": "quest_group_completion", "at": start, "members": ["one", "two"]},
                {"kind": "quest_completion", "at": end, "member_id": "one"},
                {"kind": "quest_completion", "at": end, "member_id": "two"},
                {"kind": "kudos", "public": False, "xp_awarded": False, "at": start, "message": "Private text"},
                {"kind": "kudos", "public": True, "at": end, "deliveries": {"recipient": {}, "shared": {}}},
                {"kind": "kudos", "at": start - timedelta(milliseconds=1)},
                {"kind": "quest_group_completion", "at": end + timedelta(milliseconds=1)}]
        self.ledger_db.ledger_evidence.insert_many(docs)
        self.assertEqual(read_impact(self.source, self.ledger, end),
                         WeeklyImpact({Metric.GROUP_QUESTS: 1, Metric.KUDOS: 2}))

    def test_impact_retains_available_source_totals_and_distinguishes_outage_from_inactivity(self):
        self.db.members.update_one({"_id": self.id}, {"$set": {"startDate": self.now}})
        self.ledger_db.ledger_evidence.insert_one({"kind": "kudos", "at": self.now})
        down = ServerSelectionTimeoutError("unreachable")
        for source, expected in [(self.source, WeeklyImpact({Metric.KUDOS: 1}, ("Makerspace",))),
                                 (self.ledger, WeeklyImpact({Metric.NEW_MEMBERS: 1}, ("Ledger",)))]:
            with patch.object(source, "database", side_effect=down), self.assertLogs("welcomepi.impact", "WARNING"):
                self.assertEqual(read_impact(self.source, self.ledger, self.now), expected)
        with patch.object(self.source, "database", side_effect=down), patch.object(self.ledger, "database", side_effect=down), \
                self.assertLogs("welcomepi.impact", "WARNING"):
            self.assertEqual(read_impact(self.source, self.ledger, self.now), WeeklyImpact({}, ("Makerspace", "Ledger")))

    def test_card_uid_selects_the_assigned_member_even_with_identical_names(self):
        other_id = ObjectId()
        self.db.members.insert_one({"_id": other_id, "firstname": "Robin", "lastname": "Demo",
                                    "status": "activeMember", "expirationTime": self.member.expires_ms})
        self.db.cards.insert_one({"uid": "0004A0", "member_id": other_id, "validity": "activeMember"})
        self.assertEqual(self.source.identity("0004A0", self.now).member_id, other_id)
        self.assertEqual(self.source.identity(self.uid, self.now).member_id, self.id)
        for missing in (None, "", "Robin Demo"):
            self.assertIsNone(self.source.identity(missing, self.now))

    def test_held_reservations_overlap_half_open_window(self):
        shop = self.db.shops.insert_one({"name": "Wood"}).inserted_id
        tool = self.db.tools.insert_one({"name": "Lathe"}).inserted_id
        def book(start, end, status, member=None):
            self.db.reservations.insert_one({"member_id": member or self.id, "status": status,
                "shop_id": shop, "tool_ids": [str(tool)], "start_at": self.now + timedelta(hours=start),
                "end_at": self.now + timedelta(hours=end)})
        for args in [(-1, 0, "approved"), (-1, 1, "pending"), (1, 3, "unpaid"), (7, 10, "approved"),
                     (8, 15, "approved"), (2, 3, "denied"), (2, 3, "cancelled"), (2, 3, "approved", ObjectId())]:
            book(*args)
        rows = self.source.reservations(self.member, self.now)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0][0], "Wood · Lathe")
        self.assertIn("Pending", rows[0][1])
        self.assertIn("Mon 1:00 AM · Unpaid", rows[1][1])
        self.assertIn("Mon 5:00 AM", rows[2][1])

    def test_personal_checkout_columns_sort_each_shop_and_include_own_open_groups(self):
        art, wood = ObjectId(), ObjectId()
        self.db.shops.insert_many([{"_id": art, "name": "art"}, {"_id": wood, "name": "Wood"}])
        saw, lathe, pen = ObjectId(), ObjectId(), ObjectId()
        self.db.tools.insert_many([{"_id": saw, "name": "Saw", "shop_id": wood},
                                  {"_id": lathe, "name": "Lathe", "shop_id": wood},
                                  {"_id": pen, "name": "Pen", "shop_id": art}])
        group = self.db.tool_groups.insert_one({"name": "Bench tools", "shop_id": art}).inserted_id
        self.db.tool_checkout_requests.insert_many([
            {"member_id": self.id, "status": "open", "tool_id": saw},
            {"member_id": self.id, "status": "open", "tool_group_id": group},
            {"member_id": self.id, "status": "declined", "tool_id": lathe},
            {"member_id": ObjectId(), "status": "open", "tool_id": pen}])
        for tool, fields in [(lathe, {}), (pen, {"expires_on": self.today}),
                             (saw, {"expires_on": self.today - timedelta(days=1)})]:
            self.db.tool_checkouts.insert_one(dict(member_id=self.id, tool_id=tool, **fields))
        self.assertEqual(self.source.checkout_columns(self.member, self.now),
                         ([("art", "Bench tools"), ("Wood", "Saw")], [("art", "Pen"), ("Wood", "Lathe")]))

    def test_scoped_queue_ranks_latest_identifiable_arrival_then_oldest_request(self):
        shop, other = ObjectId(), ObjectId()
        self.db.shops.insert_many([{"_id": shop, "name": "Wood"}, {"_id": other, "name": "Metal"}])
        def tool(name, owner, **fields):
            return self.db.tools.insert_one(dict(name=name, shop_id=owner, **fields)).inserted_id
        lathe = tool("Lathe", shop)
        mill = tool("Mill", other, allow_pending=True)
        blocked = [tool("Grinder", other), tool("Hidden", shop, disabled=True), tool("Open", shop, open=True),
                   tool("Advanced", shop, prerequisite_ids=[str(lathe)])]
        self.db.checkout_approvers.insert_one({"member_id": self.id, "tool_ids": [str(mill)]})
        scope = self.source.checkout_scope(replace(self.member, managed_shops=frozenset([str(shop)]), signed=True))
        self.assertEqual(scope, ApprovalScope(frozenset([str(shop)]), frozenset([str(mill)])))
        def request(name, tool_id, days, **fields):
            person = dict(firstname=name, status="activeMember", expirationTime=self.member.expires_ms)
            person.update(fields)
            owner = self.db.members.insert_one(person).inserted_id
            self.db.tool_checkout_requests.insert_one(dict(member_id=owner, tool_id=tool_id, status="open",
                                                          request_date=self.now - timedelta(days=days)))
            return owner
        def arrive(owner, ago):
            self.db.checkins.insert_one({"member_id": owner, "timeOf": self.now - ago})
        oldest = request("Old", lathe, 10)
        arrive(oldest, timedelta(hours=3, seconds=1))
        arrive(request("Boundary", lathe, 1), timedelta(hours=3))
        recent = request("Recent", mill, 2, status="pending")
        for minutes in (179, 5):
            arrive(recent, timedelta(minutes=minutes))
        for _ in range(12):  # Beyond the size of the board's recent-arrival cache.
            arrive(ObjectId(), timedelta(minutes=1))
        for target in blocked:
            request("Ineligible", target, 20)
        request("Expired", lathe, 20, expirationTime=1)
        request("Pending", lathe, 20, status="pending")
        for fields in ({}, {"revoked_at": self.now}):
            owner = request("Conflict", lathe, 3)
            self.db.tool_checkouts.insert_one({"member_id": owner, "tool_id": lathe, **fields})
        request("Waiting", mill, 2)
        self.assertEqual(self.source.approvable_requests(scope, self.now),
                         [("Recent", "Mill · Metal"), ("Boundary", "Lathe · Wood"),
                          ("Old", "Lathe · Wood"), ("Waiting", "Mill · Metal")])

    def test_valid_checkouts_grace_through_eastern_day(self):
        for name, fields in [("Lathe", {"expires_on": self.today}), ("Saw", {}),
                             ("Mill", {"expires_on": self.today - timedelta(days=1)}),
                             ("Drill", {"revoked_at": self.now}), ("Laser", {"superseded_by_id": ObjectId()})]:
            tool = self.db.tools.insert_one({"name": name}).inserted_id
            self.db.tool_checkouts.insert_one({"member_id": self.id, "tool_id": tool, **fields})
        self.assertEqual(self.source.checkouts(self.member, self.now), [("Lathe", ""), ("Saw", "")])
        self.assertEqual(self.source.checkouts(self.member, self.now + timedelta(hours=2)), [("Saw", "")])

    def task(self, title, value, status="repeatable", **fields):
        return self.db.volunteer_tasks.insert_one(
            {"title": title, "credit_value": value, "status": status, **fields}).inserted_id

    def event(self, title, value, **fields):
        self.db.volunteer_events.insert_one({"title": title, "credit_value": value, "status": "open", **fields})

    def ranked(self, member, limit=10):
        return [title for title, _ in self.source.opportunities(member, self.now, limit)]

    def test_ranked_fill_after_reserved_slots_includes_leftover_weekday_tasks(self):
        for title, val in [("A", 2), ("B", 1.5), ("C", 1.75), ("D", 0.5)]:
            self.task(title, val, day_of_week=0)
        self.task("Wrong day", 9, day_of_week=1)
        self.task("Every day", 5, "available")
        self.task("Cooling", 8, "recurring", next_available=self.today + timedelta(days=1))
        self.event("Event today", 6, event_date=self.today)
        self.event("Undated", 1)
        self.event("Yesterday", 8, event_date=self.today - timedelta(days=1))
        self.assertEqual(self.ranked(self.member, 5), ["A", "C", "Event today", "Every day", "B"])
        self.assertEqual(self.ranked(None), ["A", "C", "B", "Event today", "Every day", "Undated", "D"])
        self.assertEqual(self.ranked(self.member, 1), ["A"])

    def test_sunday_or_monday_recurring_task_reserves_a_weekday_slot_after_cooldown(self):
        self.task("Cleanup", 1, "recurring", day_of_week=7)
        self.task("Cooling", 4, "recurring", day_of_week=7, next_available=self.today + timedelta(days=7))
        self.task("General", 5, "available")
        for days, expected in [(0, ["Cleanup", "General"]), (1, ["Cleanup", "General"]), (2, ["General"])]:
            rows = self.source.opportunities(None, self.now + timedelta(days=days), 10)
            self.assertEqual([title for title, _ in rows], expected)

    def test_reusable_claims_pending_repeat_claims_and_event_attendance(self):
        for title, status, child in [("Once", "reusable", "completed"), ("Working", "repeatable", "pending"),
                                     ("Again", "repeatable", "completed"), ("Released", "reusable", "denied")]:
            parent = self.task(title, 2, status)
            self.task("Child", 10, child, parent_task_id=parent, claimed_by_id=self.id)
        self.event("Already joined", 10, attendee_ids=[str(self.id)])
        self.event("Tomorrow", 1, event_date=self.today + timedelta(days=1))
        self.assertEqual(self.ranked(self.member), ["Again", "Released", "Tomorrow"])
        self.assertIn("Already joined", self.ranked(None))

    def test_personal_point_floor_applies_before_weekday_promotion_and_limit(self):
        self.task("Small task", 0.5, day_of_week=0)
        self.event("Small event", 0.75)
        self.event("Standard event", 1.0)
        self.task("Larger task", 1.5)
        self.assertEqual(self.ranked(self.member), ["Larger task", "Standard event"])
        self.assertEqual(self.source.opportunities(self.member, self.now, 2, 1.5), [("Larger task", "1.5 pts")])
        self.assertEqual(len(self.source.opportunities(self.member, self.now, 5, 0)), 4)
        self.assertEqual(len(self.ranked(None)), 4)

    def test_bounty_restrictions_and_staff_prerequisite_exemptions(self):
        tool = ObjectId()
        self.task("Staff or trained", 3, prerequisite_tool_ids=[str(tool)])
        self.event("Staff event", 2, prerequisite_tool_ids=[tool])
        for key, title, status, reporter in [(10, "Cooling fan", "open", ObjectId()),
                                             (ObjectId(), "My report", "open", self.id),
                                             (9, "Closed report", "resolved", ObjectId())]:
            self.db.fix_tickets.insert_one({"_id": key, "status": status, "reporter_id": reporter})
            self.task(title, 4, ticket_id=key, prerequisite_tool_ids=[tool])
        self.task("Orphan bounty", 5, ticket_id=8)
        self.assertEqual(self.ranked(self.member), [])
        self.assertEqual(self.ranked(replace(self.member, role="resource_manager")), ["Staff or trained", "Staff event"])
        self.db.tool_checkouts.insert_one({"member_id": self.id, "tool_id": tool})
        self.assertEqual(self.ranked(self.member), ["Cooling fan", "Staff or trained", "Staff event"])
        self.assertEqual(self.ranked(None), ["Cooling fan", "My report", "Staff or trained", "Staff event"])

    def test_eventbrite_scope_and_local_day(self):
        for title, extra in [("Public class", {}), ("Draft", {"status": "draft"}),
                             ("Private", {"restricted": True}), ("Unlisted", {"listed": False}),
                             ("Old", {"invalidated_at": self.now}), ("Series", {"series_parent": True}),
                             ("Other org", {"organization_id": "other"}),
                             ("Tomorrow", {"starts_at": self.now + timedelta(hours=2)})]:
            self.db.eventbrite_events.insert_one({"listed": True, "name": title, "status": "live",
                "starts_at": self.now, "organization_id": "space", **extra})
        self.assertEqual(self.source.eventbrite(self.now), [("Public class", "10:00 PM")])

    def test_net_leaderboard_resolves_members_before_limiting(self):
        def credit(member_id, status, value):
            self.db.volunteer_credits.insert_one({"member_id": member_id, "status": status, "credit_value": value})
        credit(self.id, "approved", 6.5)
        credit(self.id, "reversal", -2)
        credit(self.id, "pending", 100)
        for i in range(12):
            missing = ObjectId()
            credit(missing, "approved", 10)
            if i % 2:
                self.db.members.insert_one({"_id": missing, "merged_at": self.now})
        self.assertEqual(self.source.leaderboard(), [("Robin D.", "4.5 pts")])

    def test_task_card_lists_all_claimable_parents_with_public_details(self):
        shop = self.db.shops.insert_one({"name": "Metal"}).inserted_id
        hidden_shop = self.db.shops.insert_one({"name": "Staff", "disabled": True}).inserted_id
        tools = [self.db.tools.insert_one(row).inserted_id for row in [
            {"name": "Lathe", "shop_id": shop}, {"name": "Hidden saw", "shop_id": shop, "disabled": True},
            {"name": "Staff drill", "shop_id": hidden_shop}]]
        self.task("Polish", .5, "repeatable", task_number=5, day_of_week=0, shop_id=shop,
                  description="Polish the bench.", prerequisite_tool_ids=[str(t) for t in tools])
        self.task("Restock", 2, "available", task_number=1, description="Refill the bins.", shop_id=hidden_shop)
        self.task("Next week", 2, "repeatable", day_of_week=1)
        self.task("Cooling", 2, "recurring", next_available=self.today + timedelta(days=1))
        self.task("Child", 1, "available", parent_task_id=ObjectId())
        self.task("Mine", 1, "claimed")
        self.task("Closed bounty", 3, "available", ticket_id=42)
        self.db.fix_tickets.insert_one({"_id": 42, "status": "resolved"})
        self.event("Volunteer event", 1)
        rows = self.source.information("tasks", self.now)
        self.assertEqual(rows, [("#1 Restock", "2 pts · Refill the bins."),
                                ("#5 Polish", "0.5 pts · Polish the bench. · Metal · Requires Lathe")])

    def test_reservation_card_across_members_and_midnight_with_exclusive_boundaries(self):
        shop = self.db.shops.insert_one({"name": "Wood"}).inserted_id
        tool = self.db.tools.insert_one({"name": "Router", "shop_id": shop}).inserted_id
        second = self.db.members.insert_one({"firstname": "Avery", "lastname": "Example"}).inserted_id
        for title, owner, status, begin, end in [
            ("Assembly", self.id, "pending", -1, 2), ("Cutting", second, "unpaid", 2, 3),
            ("Bench", self.id, "approved", 7.99, 10), ("Ended", self.id, "approved", -1, 0),
            ("Tomorrow", self.id, "approved", 8, 10), ("Cancelled", self.id, "cancelled", 0, 1),
            ("Denied", self.id, "denied", 0, 1)]:
            self.db.reservations.insert_one({"title": title, "member_id": owner, "status": status,
                "shop_id": shop, "tool_ids": [str(tool)], "start_at": self.now + timedelta(hours=begin),
                "end_at": self.now + timedelta(hours=end)})
        rows = self.source.information("reservations", self.now)
        self.assertEqual([label for label, _ in rows], ["Assembly", "Cutting", "Bench"])
        self.assertEqual(rows[0][1], "Wood · Router · Robin D. · Sun Nov 22, 2026 · 9:00 PM EST – "
                         "Mon Nov 23, 2026 · 12:00 AM EST · Pending · In progress")
        self.assertIn("Avery E.", rows[1][1])
        self.assertIn("Unpaid", rows[1][1])
        self.assertNotIn("In progress", rows[1][1])
        self.assertIn("Approved", rows[2][1])

    def test_scoped_reservations_match_shop_or_tool_and_sort_first(self):
        wood, metal, art = [self.db.shops.insert_one({"name": n}).inserted_id for n in ("Wood", "Metal", "Art")]
        saw = self.db.tools.insert_one({"name": "Saw", "shop_id": wood}).inserted_id
        self.source.hours, self.source.tool_names, self.source.shop_names = 2, ("saw",), ("metal",)
        for title, shop, tools, minutes in [("Unrelated", art, [], -90), ("Whole wood", wood, [], -60),
                                            ("Metal booking", metal, [], 5), ("Saw booking", wood, [str(saw)], 30),
                                            ("Beyond", metal, [], 125)]:
            self.db.reservations.insert_one({"title": title, "shop_id": shop, "tool_ids": tools,
                "member_id": self.id, "reservation_scope": "tools" if tools else "shop", "status": "approved",
                "start_at": self.now + timedelta(minutes=minutes), "end_at": self.now + timedelta(hours=3)})
        self.assertEqual([row.title for row in self.source.reservation_stripe(self.now)],
                         ["Whole wood", "Metal booking", "Saw booking", "Beyond"])
        self.assertEqual([title for title, _ in self.source.reservation_details(self.now)],
                         ["Whole wood", "Metal booking", "Saw booking", "Unrelated"])
        self.assertEqual([label for label, _ in self.source.reservations(self.member, self.now)],
                         ["Wood", "Metal", "Wood · Saw", "Art"])

    def test_checkin_card_keeps_each_visit_in_last_24_elapsed_hours_across_dst(self):
        end = datetime(2026, 11, 1, 7, 5, tzinfo=UTC)
        start = end - timedelta(hours=24)
        fall_back = end.replace(hour=6, minute=30)
        self.db.members.update_one({"_id": self.id}, {"$set": {"firstname": "Robin Ann", "lastname": "Van Dyke"}})
        docs = [
            {"member_id": str(self.id), "timeOf": fall_back},
            {"cardUID": self.uid.lower(), "time": str(int((fall_back.timestamp() - 3600) * 1000))},
            {"holder": "Previous Owner", "uid": self.uid, "timeOf": end.isoformat()},
            {"name": "Quinn James", "_id": int(start.timestamp())},  # oldest inclusive edge
            {"holder": "Older", "time": start - timedelta(milliseconds=1)},
            {"holder": "Later", "time": end + timedelta(milliseconds=1)},
            {"name": "Ash", "time": int(end.timestamp()) - 5},
            {"time": int(end.timestamp()) - 6},
        ]
        self.db.checkins.insert_many(docs)
        rows = self.source.information("checkins", end)
        self.assertEqual([name for name, _ in rows], ["Previous O.", "Ash", "Member", "Robin Ann V.",
                                                      "Robin Ann V.", "Quinn J."])
        self.assertEqual([detail for _, detail in rows[3:]],
                         ["Sun Nov 1, 2026 · 1:30 AM EST", "Sun Nov 1, 2026 · 1:30 AM EDT",
                          "Sat Oct 31, 2026 · 3:05 AM EDT"])

    def test_checkin_card_omits_email_and_card_identifiers_from_legacy_holder_labels(self):
        for idx, fields in enumerate([{"name": "guest@example.test"},
                                      {"holder": "DEADBEEF"},
                                      {"holder": "AA:BB:CC:DD"},
                                      {"holder": "1234567"},
                                      {"holder": "04A2B38F visitor"},
                                      {"holder": self.uid.lower(), "cardUID": self.uid}]):
            self.db.checkins.insert_one({"timeOf": self.now - timedelta(seconds=idx), **fields})
        self.assertEqual([name for name, _ in self.source.information("checkins", self.now)],
                         ["Member"] * 5 + ["Robin D."])

    def test_recent_seed_normalizes_legacy_times_and_includes_exact_window_edges(self):
        end = self.now.replace(hour=13)  # The 16-hour window crosses local midnight.
        start = end - timedelta(hours=16)
        t = int(end.timestamp())
        for i, value in enumerate([t, (t - 1) * 1000, end - timedelta(seconds=2),
                                   (end - timedelta(seconds=3)).isoformat(), str(t - 4), str((t - 5) * 1000)]):
            self.db.checkins.insert_one({"holder": f"Demo{i} Example", ("time" if i % 2 else "timeOf"): value})
        self.db.checkins.insert_one({"_id": int(start.timestamp()), "name": "At cutoff"})
        self.db.checkins.insert_one({"holder": "Old", "timeOf": start - timedelta(seconds=1), "time": t})
        self.db.checkins.insert_one({"holder": "Future", "timeOf": end + timedelta(milliseconds=1)})
        self.assertEqual([event.name for event in self.source.recent(end)],
                         [f"Demo{i} Example" for i in range(6)] + ["At cutoff"])

    def test_recent_seed_resolves_multiple_cards_before_taking_ten_unique_members(self):
        self.db.cards.insert_one({"uid": "00EE", "member_id": self.id})
        for i in range(12):
            self.db.checkins.insert_one({"name": f"Guest{i}", "timeOf": self.now - timedelta(minutes=i + 1)})
        for i in range(18):
            card = {"uid": self.uid.lower()} if i % 2 else {"cardUID": "00ee"}
            self.db.checkins.insert_one({**card, "reader": "entry", "timeOf": self.now - timedelta(seconds=i)})
        entries = self.source.recent(self.now)
        self.assertEqual([r.name for r in entries], ["Robin Demo"] + [f"Guest{i}" for i in range(9)])
        self.assertEqual((entries[0].member_id, entries[0].at, entries[0].location), (self.id, self.now, "entry"))

    def test_local_day_bounds_follow_daylight_saving_time(self):
        for instant, hours in [(datetime(2026, 3, 8, 14, tzinfo=UTC), 23), (datetime(2026, 11, 1, 14, tzinfo=UTC), 25)]:
            begin, finish = day_bounds(instant)
            self.assertEqual(finish - begin, timedelta(hours=hours))
            self.assertEqual(finish.astimezone(EASTERN).hour, 0)

    def test_suggestion_is_member_scoped_and_expires_without_changing_details(self):
        key = str(self.id)
        text = "Explore the lathe checkout. Ask a shop approver about training."
        end = self.now + timedelta(hours=1)
        self.ledger_db.ledger_checkout_suggestions.insert_many([
            {"_id": key, "paragraph": text, "expiration": end, "dm": {"ts": "private"}},
            {"_id": str(ObjectId()), "paragraph": "Different member", "expiration": end}])
        details = self.ledger.details(self.member, self.now)
        self.assertEqual(details.suggestion.paragraph, text)
        self.assertEqual(set(vars(details.suggestion)), {"paragraph", "expiration"})
        self.assertEqual([title for title, _ in details.sections], ["Kudos received", "Current checkouts"])
        self.db.slack_users.insert_one({"member_id": self.id, "slack_id": "U123"})
        self.ledger_db.ledger_participants.insert_one({"_id": key, "opted_in": True, "rank": 0})
        sheet = self.ledger.details(self.member, self.now)
        self.assertEqual(sheet.sections[0][0], "Character sheet")
        self.assertEqual(sheet.suggestion, details.suggestion)
        self.assertIsNone(self.ledger.details(self.member, end).suggestion)
        self.ledger_db.ledger_catalog.insert_one({"_id": "control", "paused": True})
        self.assertIsNone(self.ledger.suggestion(self.member, self.now))
        with patch.object(self.ledger, "database", side_effect=ServerSelectionTimeoutError("down")):
            self.assertIsNone(self.ledger.suggestion(self.member, self.now))

    def test_private_kudos_only_after_recipient_delivery(self):
        self.assertEqual(self.ledger.details(self.member, self.now).sections[0],
                         ("Kudos received", [("Want to thank a user for their help? Type /kudos in Slack to send a thank you!", "")]))
        for i, status in enumerate(["delivered", "pending", "failed", "delivered"]):
            self.ledger_db.ledger_evidence.insert_one({"kind": "kudos", "public": False, "recipient": str(self.id),
                "message": f"Thanks {i}", "deliveries": {"recipient": {"status": status}}, "at": self.now + timedelta(days=i)})
        self.ledger_db.ledger_participants.insert_one({"_id": str(self.id), "opted_in": False})
        self.assertEqual(self.ledger.details(self.member, self.now).sections[0],
                         ("Kudos received", [("Thanks 3", ""), ("Thanks 0", "")]))

    def test_character_identity_rank_progress_and_avatar_visibility(self):
        key = str(self.id)
        db = self.ledger_db
        self.db.slack_users.insert_one({"member_id": self.id, "slack_id": "U123"})
        db.ledger_participants.insert_one({"_id": key, "opted_in": True, "rank": 1, "xp": "25.5",
                                           "metrics": {"first_build": 1}})
        db.ledger_awards.insert_one({"member_id": key})
        db.ledger_catalog.insert_one({"_id": "rank_display", "ranks": [{"name": "Maker", "slot": 1}]})
        db.ledger_avatars.insert_one({"_id": "current:" + key, "rank": 1, "slack_id": "U123", "kind": "current",
                                      "revision": "r1", "avatar": {"file_id": "F1", "sha256": "a" * 64},
                                      "avatar512": {"file_id": "F2", "sha256": "b" * 64}})
        shop = self.db.shops.insert_one({"name": "Shop"}).inserted_id
        base = self.db.tools.insert_one({"name": "Orientation", "shop_id": shop, "open": True}).inserted_id
        tool = self.db.tools.insert_one({"name": "Lathe", "shop_id": shop, "prerequisite_ids": [base]}).inserted_id
        self.db.tool_checkouts.insert_one({"member_id": self.id, "tool_id": tool})
        details = self.ledger.details(self.member, self.now)
        self.assertEqual(details.avatar.file_id, "F2")
        self.assertEqual(details.avatar.full_file_id, "F1")
        def replace_full_image(*args):
            db.ledger_avatars.update_one({"_id": "current:" + key}, {"$set": {"avatar.file_id": "F3"}})
            return object()
        with patch("welcomepi.ledger.fetch_avatar", side_effect=replace_full_image):
            self.assertIsNone(self.ledger.download(self.member, details.avatar))
        self.assertEqual(details.sections[0][1], [("Maker", "25.5 XP"), ("Deepest cleared skill", "Lathe"),
                                                   ("Recorded achievements", "1")])
        self.assertEqual(details.sections[1][1], [("First Build", "1")])
        db.ledger_avatars.update_one({"_id": "current:" + key}, {"$unset": {"avatar512": ""}})
        with self.assertLogs("welcomepi.ledger.avatar", "ERROR") as log:
            self.assertIsNone(self.ledger.details(self.member, self.now).avatar)
        self.assertIn("missing a file reference", log.output[0])
        with patch.object(self.ledger, "database") as database, self.assertLogs("welcomepi.ledger.avatar", "ERROR") as log:
            database.return_value.ledger_avatars.find_one.side_effect = ServerSelectionTimeoutError("unavailable")
            self.assertIsNone(self.ledger.artwork(self.member, {"rank": 1}, "U123"))
        self.assertIn("ServerSelectionTimeoutError", log.output[0])
        db.ledger_avatars.update_one({"_id": "current:" + key}, {"$set": {"rank": 2}})
        with self.assertNoLogs("welcomepi.ledger.avatar"):
            self.assertIsNone(self.ledger.details(self.member, self.now).avatar)
        db.ledger_avatars.update_one({"_id": "current:" + key}, {"$set": {"rank": 1}})
        db.ledger_participants.update_one({"_id": key}, {"$set": {"preferences.avatars": False}})
        with self.assertNoLogs("welcomepi.ledger.avatar"):
            self.assertIsNone(self.ledger.details(self.member, self.now).avatar)
        db.ledger_catalog.insert_one({"_id": "control", "paused": True})
        self.assertEqual(self.ledger.details(self.member, self.now).sections[0][1][0][0], "The Ledger is paused.")
        db.ledger_catalog.delete_one({"_id": "control"})
        self.db.slack_users.insert_one({"member_id": ObjectId(), "slack_id": "U123"})
        self.assertIsNone(self.ledger.details(self.member, self.now).rank)
