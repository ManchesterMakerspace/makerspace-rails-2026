"""Projected, read-only queries against the makerspace Rails collections."""
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
import re
from threading import Lock

from bson import ObjectId
from pymongo import MongoClient, ReadPreference

from . import polling, portal
from .config import DEFAULT_RAILS_URI, DEFAULT_RESERVATION_HOURS
from .impact import Metric
from .logs import MongoFailures
from .recent import Checkin, RECENT_WINDOW, RecentCheckins
from .state import (CARD_FIELDS, EASTERN, MEMBER_FIELDS, RESERVATION_SCAN_PROMPT, UTC, ApprovalScope, CardMatch, Directory, checkin_time, clock_label,
                    day_bounds, identify, local_datetime, uid_key)


def database_provider(uri, listener=None):
    """Connect on a worker, including SRV DNS and TLS initialization."""
    lock = Lock()
    database = None

    def get():
        nonlocal database
        with lock:
            if database is None:
                client = MongoClient(uri, connect=False, tz_aware=True, appname="WelcomePi",
                                     serverSelectionTimeoutMS=3000, connectTimeoutMS=3000,
                                     socketTimeoutMS=6000, maxPoolSize=8, retryReads=False,
                                     event_listeners=[listener if listener is not None else MongoFailures()])
                database = polling.ReadDatabase(client.get_default_database())
        return database

    return get


def object_id(value):
    return ObjectId(value) if isinstance(value, str) and ObjectId.is_valid(value) else value


def names(collection, ids, *, enabled_only=False):
    ids = {object_id(value) for value in ids if value is not None}
    if not ids:
        return {}
    query = {"_id": {"$in": list(ids)}}
    if enabled_only:
        query["disabled"] = {"$ne": True}
    return {str(row["_id"]): row["name"] for row in collection.find(query, ["name"]) if row.get("name")}


def uid_filter(uid):
    # Door records and the local NFC reader can use different hex letter casing.
    if re.fullmatch(r"[0-9A-Fa-f]+", uid) and not uid.isdecimal():
        return re.compile(r"^" + uid + r"$", re.I)
    return uid


def points(value):
    return f"{value:g} pt" if value == 1 else f"{value:g} pts"


def task_label(title, number, value, description, shop, required):
    if number is not None:
        title = f"#{number} {title}"
    details = [points(value), description, shop]
    if required:
        details.append("Requires " + ", ".join(required))
    return title, " · ".join(filter(None, details))


def short_name(first, last):
    first, last = (first or "").strip(), (last or "").strip()
    return (first or "Member") + (" " + last[0] + "." if last else "")


def checkin_name(record, directory):
    # Some older holder fields contain contact details or the UID. An independently
    # resolved member can still supply a name when the recorded label is unusable.
    raw = record.name
    identifier = r"(?:0[xX])?(?:[a-fA-F0-9]{2}[-: ]?){4,}|[A-F0-9]{4,}|[0-9]+"
    if raw and ("@" in raw or uid_key(raw) == uid_key(record.uid) or re.fullmatch(identifier, raw)
                or any(re.fullmatch(identifier, word) for word in raw.split())):
        record = replace(record, name="")
    entry = record.with_directory(directory)
    member = directory.members.get(entry.member_id, {})
    first, last = member.get("firstname"), member.get("lastname")
    if entry.name.casefold() == " ".join(filter(None, (first, last))).strip().casefold():
        return short_name(first, last)
    # A historical label can belong to a past owner of this card.
    parts = entry.name.split()
    return short_name(parts[0] if parts else None, parts[-1] if len(parts) > 1 else None)


@dataclass(frozen=True)
class StripeReservation:
    title: str
    owner: str
    resources: str
    status: str
    start: datetime
    end: datetime
    checked_in: bool
    in_scope: bool = False

    def timing(self, now):
        ongoing = self.start <= now < self.end
        return (ongoing, ongoing and now > self.start and not self.checked_in,
                ongoing and self.end - now < timedelta(minutes=30),
                self.end > now and self.start <= now + timedelta(minutes=30))


@dataclass(frozen=True)
class PersonalSchedule:
    rows: list


@dataclass(frozen=True)
class Skill:
    name: str
    shop: str
    color_id: str
    count: int
    weight: int | None = None
    promoted_by: ObjectId | None = None

    @property
    def score(self):
        return self.count if self.weight is None else self.weight


def signoff_weight(now):
    tiers = ((15, 10), (120, 4), (1440, 2))
    return {"$switch": {
        "branches": [{"case": {"$gte": ["$checked_out_at", now - timedelta(minutes=minutes)]}, "then": points}
                     for minutes, points in tiers],
        "default": 1,
    }}


def new_signoffs(window):
    return {"checked_out_at": window, "revoked_at": None, "renewed_from_id": None, "reinstated_from_id": None}


def weekday_hour(stamp):
    local = stamp.astimezone(EASTERN)
    return (local.isoweekday() % 7) * 24 + local.hour


class RailsData:
    def __init__(self, database, organization_ids=(), *, hours=DEFAULT_RESERVATION_HOURS, tools=(), shops=(),
                 attendance_enabled=False, refresh_minutes=30, station=None, rails_uri=DEFAULT_RAILS_URI,
                 custom_headers=()):
        self.rails_uri = rails_uri
        self.custom_headers = custom_headers
        self.database = database
        self.directory_members = None
        self.organization_ids = organization_ids
        self.hours, self.tool_names, self.shop_names = hours, tools, shops
        self.attendance_enabled = attendance_enabled
        self.refresh_minutes, self.station = refresh_minutes, station

    @property
    def db(self):
        return self.database()

    def identity(self, uid, now):
        member, _ = self.scan_identity(uid, now)
        return member

    def scan_identity(self, uid, now):
        """Only an exact, confirmed miss may enable reading a local card's NDEF."""
        if not isinstance(uid, str) or not uid.strip():
            return None, CardMatch.UNLINKED
        # Resolve the UID and owner in a single majority-committed snapshot.
        collection = self.db.cards.with_options(read_preference=ReadPreference.PRIMARY)
        cards = list(collection.aggregate([
            {"$match": {"uid": uid_filter(uid)}}, {"$limit": 2},
            {"$lookup": {"from": "members", "localField": "member_id", "foreignField": "_id", "as": "owner"}},
            {"$project": {**dict.fromkeys(CARD_FIELDS, 1), **{"owner." + k: 1 for k in MEMBER_FIELDS}}},
        ], readConcern={"level": "snapshot"}))
        if not cards:
            return None, CardMatch.ABSENT
        if len(cards) != 1 or uid_key(cards[0]["uid"]) != uid_key(uid):
            return None, CardMatch.UNLINKED
        member = next((row for row in cards[0]["owner"] if row.get("merged_at") is None), None)
        return identify(cards[0], member, now), CardMatch.LINKED if member else CardMatch.UNLINKED

    def valid_tool_filter(self, member_id, now):
        # Mongoid Date is stored as midnight UTC for the calendar label.
        today = datetime.combine(now.astimezone(EASTERN).date(), time.min, UTC)
        return {"member_id": member_id, "revoked_at": None, "superseded_by_id": None,
                "$or": [{"expires_on": None}, {"expires_on": {"$gte": today}}]}

    def checked_out(self, member_id, tool_id, now):
        query = dict(self.valid_tool_filter(member_id, now), tool_id=object_id(tool_id))
        return bool(self.db.tool_checkouts.count_documents(query, limit=1))

    def valid_tools(self, member_id, now):
        query = self.valid_tool_filter(member_id, now)
        return {row["tool_id"] for row in self.db.tool_checkouts.find(query, ["tool_id"])
                if row.get("tool_id") is not None}

    def checkouts(self, member, now):
        tools = names(self.db.tools, self.valid_tools(member.member_id, now))
        return [(name, "") for name in sorted(tools.values(), key=str.casefold)]

    def checkout_scope(self, member):
        assignment = self.db.checkout_approvers.find_one({"member_id": member.member_id}, ["shop_ids", "tool_ids"]) or {}
        return ApprovalScope(member.managed_shops.union(assignment.get("shop_ids") or ()),
                             frozenset(assignment.get("tool_ids") or ()))

    def checkout_columns(self, member, now):
        requested_tools, requested_groups = set(), set()
        for row in self.db.tool_checkout_requests.find({"member_id": member.member_id, "status": "open"},
                                                       ["tool_id", "tool_group_id"]):
            if row.get("tool_group_id") is not None:
                requested_groups.add(object_id(row["tool_group_id"]))
            elif row.get("tool_id") is not None:
                requested_tools.add(object_id(row["tool_id"]))
        held = {object_id(key) for key in self.valid_tools(member.member_id, now)}
        tools = list(self.db.tools.find({"_id": {"$in": list(held | requested_tools)}}, ["name", "shop_id"]))
        groups = list(self.db.tool_groups.find({"_id": {"$in": list(requested_groups)}}, ["name", "shop_id"]))
        shops = names(self.db.shops, (row.get("shop_id") for row in tools + groups))

        def rows(targets):
            entries = [(shops.get(str(t.get("shop_id")), "Unknown shop"), t["name"]) for t in targets if t.get("name")]
            return sorted(entries, key=lambda pair: (pair[0].casefold(), pair[1].casefold()))

        return (rows(groups + [t for t in tools if t["_id"] in requested_tools]),
                rows(t for t in tools if t["_id"] in held))

    def approvable_requests(self, scope, now):
        # Match CheckoutCreation and ToolCheckoutRequestEligibility within the actor's assignments.
        criteria = {"disabled": {"$ne": True}, "open": {"$ne": True}, "$or": [
            {"shop_id": {"$in": [object_id(k) for k in scope.shops]}},
            {"_id": {"$in": [object_id(k) for k in scope.tools]}}]}
        tools = {t["_id"]: t for t in self.db.tools.find(criteria, ["name", "shop_id", "allow_pending", "prerequisite_ids"])}
        shops = names(self.db.shops, (t.get("shop_id") for t in tools.values()), enabled_only=True)
        tool_ids = [key for key, t in tools.items() if str(t.get("shop_id")) in shops]
        requests = list(self.db.tool_checkout_requests.find({"status": "open", "tool_group_id": None,
                            "tool_id": {"$in": tool_ids}}, ["member_id", "tool_id", "request_date"])
                        .sort([("request_date", 1), ("_id", 1)]))
        if not requests:
            return []
        ids = list({r.get("member_id") for r in requests})
        members = {m["_id"]: m for m in self.db.members.find({"_id": {"$in": ids}, "merged_at": None},
                   ["firstname", "lastname", "status", "expirationTime"])}
        today = datetime.combine(now.astimezone(EASTERN).date(), time.min, UTC)
        active, current, revoked = defaultdict(set), defaultdict(set), defaultdict(set)
        for row in self.db.tool_checkouts.find({"member_id": {"$in": ids}, "superseded_by_id": None},
                                               ["member_id", "tool_id", "expires_on", "revoked_at"]):
            owner, key = row["member_id"], str(row.get("tool_id"))
            if row.get("revoked_at") is not None:
                revoked[owner].add(key)
            else:
                current[owner].add(key)
                if row.get("expires_on") is None or row["expires_on"] >= today:
                    active[owner].add(key)

        candidates = []
        for row in requests:
            owner, tool = row.get("member_id"), tools[row["tool_id"]]
            person = members.get(owner, {})
            eligible = (person.get("status") == "activeMember" and (person.get("expirationTime") or 0) > now.timestamp() * 1000
                        or person.get("status") == "pending" and tool.get("allow_pending"))
            key = str(tool["_id"])
            if (eligible and key not in active[owner] and not (key in revoked[owner] and key not in current[owner])
                    and all(str(k) in active[owner] for k in tool.get("prerequisite_ids") or () if k)):
                label = short_name(person.get("firstname"), person.get("lastname"))
                candidates.append((str(owner), (label, f"{tool['name']} · {shops[str(tool['shop_id'])]}")))
        if not candidates:
            return []
        end = now.astimezone(UTC)
        events = list(self._checkin_records(end - timedelta(hours=3), end))
        directory = self._checkin_directory(events)
        latest = {}
        for event in events:
            owner = event.with_directory(directory).member_id
            if owner is not None:
                key = str(owner)
                latest[key] = max(latest.get(key, 0), event.at.timestamp())
        # Stable sort retains request_date and _id order within each arrival time.
        candidates.sort(key=lambda entry: -latest.get(entry[0], 0))
        return [entry for _, entry in candidates]

    def information(self, command, now):
        if command == "eventbrite":
            return portal.eventbrite(self.rails_uri, self.custom_headers)
        if command == "rates":
            return portal.rates(self.rails_uri, self.custom_headers)
        if command == "reservations":
            return self.reservation_details(now)
        if command == "tasks":
            return self.task_details(now)
        if command == "checkins":
            return self.checkin_details(now)
        raise ValueError("Unknown information card")

    def _public_resources(self, shop_ids, tool_ids):
        # Public catalog visibility requires both the tool and its shop to be enabled.
        tool_ids = {object_id(key) for key in tool_ids}
        tools = list(self.db.tools.find({"_id": {"$in": list(tool_ids)}, "disabled": {"$ne": True}},
                                        ["name", "shop_id"])) if tool_ids else []
        shops = names(self.db.shops, set(shop_ids) | {tool.get("shop_id") for tool in tools}, enabled_only=True)
        tool_names = {str(tool["_id"]): tool["name"] for tool in tools
                      if tool.get("name") and str(tool.get("shop_id")) in shops}
        return shops, tool_names

    def _reservation_resources(self, now, member=None, *, prefetch=False):
        query = {"status": {"$in": ["approved", "pending", "unpaid"]},
                 "start_at": {"$lt": now + timedelta(hours=self.hours, minutes=self.refresh_minutes if prefetch else 0)}, "end_at": {"$gt": now}}
        fields = ["start_at", "end_at", "shop_id", "tool_ids", "reservation_scope", "title", "status", "checked_in_at"]
        if member:
            query["member_id"] = member.member_id
        else:
            fields.append("member_id")
        rows = list(self.db.reservations.find(query, fields).sort([("start_at", 1), ("_id", 1)]))
        shop_ids = {r.get("shop_id") for r in rows}
        tool_ids = {tool for r in rows for tool in r.get("tool_ids") or []}
        if member:
            shops, tools = names(self.db.shops, shop_ids), names(self.db.tools, tool_ids)
        else:
            shops, tools = self._public_resources(shop_ids, tool_ids)
        matches = self._station_matcher()
        for row in sorted(rows, key=lambda row: not matches(row)):
            resources = [shops.get(str(row.get("shop_id")))]
            resources.extend(tools.get(str(tool)) for tool in row.get("tool_ids") or [])
            yield row, list(filter(None, resources)), matches(row)

    def _station_matcher(self):
        config = self.station.metadata if self.station else None
        if config is not None:
            grants = config["scope"]
            def matches(row):
                shop = str(row.get("shop_id"))
                return (shop in grants["shops"] or
                        (shop in grants["tools"].values() if row.get("reservation_scope") == "shop"
                         else any(grants["tools"].get(str(tool)) == shop for tool in row.get("tool_ids") or [])))
            return matches

        def named(collection, labels, fields):
            if not labels:
                return []
            patterns = [re.compile("^" + re.escape(name) + "$", re.I) for name in labels]
            return list(collection.find({"disabled": {"$ne": True}, "name": {"$in": patterns}}, fields))

        shops = {str(row["_id"]) for row in named(self.db.shops, self.shop_names, ["_id"])}
        tools = named(self.db.tools, self.tool_names, ["shop_id"])
        parents = set(names(self.db.shops, {row.get("shop_id") for row in tools}, enabled_only=True))
        ids = {str(row["_id"]) for row in tools if str(row.get("shop_id")) in parents}
        return lambda row: (str(row.get("shop_id")) in shops or
                            (str(row.get("shop_id")) in parents if row.get("reservation_scope") == "shop"
                             else any(str(tool) in ids for tool in row.get("tool_ids") or [])))

    def personal_snapshot(self, member, now):
        return PersonalSchedule(self.personal_reservations(member, now))

    def personal_reservations(self, member, now):
        # Include the remainder of the two-minute personal session in the read.
        if self.station and self.station.online:
            return self.station.display(self.hours + 2 / 60, member)
        rows = self._reservation_resources(now, member, prefetch=True)
        return [StripeReservation(r.get("title") or "Reservation", "", " · ".join(resources), r["status"],
                                  r["start_at"], r["end_at"], bool(r.get("checked_in_at")), match)
                for r, resources, match in rows]

    def reservations(self, member, now):
        return self.personal_labels(self.personal_reservations(member, now), now)

    def personal_labels(self, rows, now):
        now = now.astimezone(UTC)
        today = now.astimezone(EASTERN).date()

        def when(dt):
            date = dt.astimezone(EASTERN)
            prefix = date.strftime("%a ") if date.date() != today else ""
            return prefix + clock_label(dt)

        result = []
        prompted = False
        for row in rows:
            if row.end <= now or row.start >= now + timedelta(hours=self.hours):
                continue
            label = row.resources or row.title
            period = f"{when(row.start)} – {when(row.end)}"
            if row.status != "approved":
                period += " · " + row.status.title()
            if self.attendance_enabled and row.in_scope and not prompted and row.start <= now + timedelta(minutes=30):
                period += " · " + RESERVATION_SCAN_PROMPT
                prompted = True
            result.append((label, period))
        return result

    def public_reservations(self, now, *, stripe=False):
        schedule = [(r, resources, match) for r, resources, match in self._reservation_resources(now, prefetch=stripe)
                    if match or not stripe]
        ids = {object_id(row["member_id"]) for row, _, _ in schedule if row.get("member_id") is not None}
        if self.directory_members is None:
            people = self.db.members.find({"_id": {"$in": list(ids)}, "merged_at": None},
                                          ["firstname", "lastname"]) if ids else ()
        else:
            people = map(self.directory_members.get, ids)
        owners = {str(m["_id"]): short_name(m.get("firstname"), m.get("lastname")) for m in people if m}
        return [StripeReservation(row.get("title") or "Reservation", owners.get(str(row.get("member_id")), "Member"),
                                  " · ".join(resources), row["status"], row["start_at"], row["end_at"],
                                  bool(row.get("checked_in_at")), match) for row, resources, match in schedule]

    def reservation_details(self, now):
        rows = []
        prompted = False
        schedule = (self.station.display(self.hours) if self.station and self.station.online
                    else self.public_reservations(now))
        for row in schedule:
            period = f"{local_datetime(row.start)} – {local_datetime(row.end)}"
            details = [row.resources, row.owner, period, row.status.title()]
            if row.start <= now:
                details.append("In progress")
            if self.attendance_enabled and row.in_scope and not prompted and row.start <= now + timedelta(minutes=30):
                details.append(RESERVATION_SCAN_PROMPT)
                prompted = True
            rows.append((row.title, " · ".join(filter(None, details))))
        return rows

    def reservation_stripe(self, now):
        return self.public_reservations(now, stripe=True)

    def _eventbrite_query(self, **dates):
        query = {**dates, "listed": True, "restricted": {"$ne": True},
                 "invalidated_at": None, "series_parent": {"$ne": True},
                 "status": {"$in": ["live", "started", "ended", "completed"]}}
        if self.organization_ids:
            query["organization_id"] = {"$in": self.organization_ids}
        return query

    def eventbrite(self, now):
        start, end = day_bounds(now)
        query = self._eventbrite_query(starts_at={"$gte": start, "$lt": end})
        return [(row["name"], clock_label(row["starts_at"])) for row in
                self.db.eventbrite_events.find(query, ["name", "starts_at"]).sort([("starts_at", 1), ("_id", 1)])
                if row.get("name")]

    def impact_counts(self, start, end):
        db = self.db
        window = {"$gte": start, "$lte": end}
        credits = db.volunteer_credits.aggregate([
            {"$match": {"created_at": window, "status": {"$in": ["approved", "reversal"]}}},
            {"$group": {"_id": None, "points": {"$sum": {"$toDecimal": "$credit_value"}}}},
        ])
        points = Decimal(str(next(credits, {}).get("points", 0)))
        # Mongoid stores an event's calendar date at UTC midnight. Include the
        # last seven Manchester dates, with closure time as the fallback for undated events.
        today = datetime.combine(end.astimezone(EASTERN).date(), time.min, UTC)
        dates = {"$gte": today - timedelta(days=6), "$lte": today}
        volunteer_events = db.volunteer_events.count_documents({"status": "closed", "$or": [
            {"event_date": dates}, {"event_date": None, "closed_at": window},
        ]})
        hosted = db.eventbrite_events.count_documents(self._eventbrite_query(ends_at=window)) + volunteer_events
        return {
            Metric.TOOL_SIGNOFFS: db.tool_checkouts.count_documents(new_signoffs(window)),
            Metric.VOLUNTEER_POINTS: int(points.to_integral_value(rounding=ROUND_HALF_UP)),
            Metric.EVENTS: hosted,
            Metric.TOURS: db.volunteer_tasks.count_documents({
                "status": "completed", "completed_at": window, "title": re.compile("tour", re.IGNORECASE)}),
            Metric.NEW_MEMBERS: db.members.count_documents({
                "startDate": window, "status": {"$in": ["activeMember", "pending"]}, "merged_at": None,
                "firstname": {"$ne": "Landlord"}, "lastname": {"$ne": "Fob"}}),
        }

    def _claimable_tasks(self, date_key, weekday, fields, member=None):
        # Rails stores the recurring Sunday-or-Monday option as 7.
        recurring_days = [None, weekday, 7] if weekday in (0, 1) else [None, weekday]
        tasks_query = {"parent_task_id": None, "$or": [
            {"status": "available"},
            {"status": {"$in": ["reusable", "repeatable"]}, "day_of_week": {"$in": [None, weekday]}},
            {"status": "recurring", "day_of_week": {"$in": recurring_days},
             "$or": [{"next_available": None}, {"next_available": {"$lte": date_key}}]}]}
        tasks = list(self.db.volunteer_tasks.find(tasks_query, fields + ["status", "day_of_week", "ticket_id"]))
        ticket_ids = [t["ticket_id"] for t in tasks if t.get("ticket_id") is not None]
        tickets = {t["_id"]: t for t in self.db.fix_tickets.find(
            {"_id": {"$in": ticket_ids}, "status": {"$in": ["open", "in_progress", "waiting_for_parts"]}},
            ["reporter_id"])} if ticket_ids else {}
        available = []
        for task in tasks:
            if task.get("ticket_id") is not None:
                ticket = tickets.get(task["ticket_id"])
                if not ticket or (member and ticket.get("reporter_id") == member.member_id):
                    continue
            available.append(task)
        return available

    def task_details(self, now):
        today = now.astimezone(EASTERN).date()
        tasks = self._claimable_tasks(datetime.combine(today, time.min, UTC), (today.weekday() + 1) % 7,
                                      ["task_number", "title", "description", "credit_value", "shop_id",
                                       "prerequisite_tool_ids"])
        shops, tools = self._public_resources((t.get("shop_id") for t in tasks),
            (tool for task in tasks for tool in task.get("prerequisite_tool_ids") or []))
        rows = []
        for task in sorted(tasks, key=lambda t: (t.get("task_number") is None, t.get("task_number"), str(t["_id"]))):
            required = [tools[str(t)] for t in task.get("prerequisite_tool_ids") or [] if str(t) in tools]
            rows.append(task_label(task["title"], task.get("task_number"), task.get("credit_value", 1),
                                   task.get("description"), shops.get(str(task.get("shop_id"))), required))
        return rows

    def opportunities(self, member, now, limit, min_points=1.0):
        today = now.astimezone(EASTERN).date()
        date_key = datetime.combine(today, time.min, UTC)
        weekday = (today.weekday() + 1) % 7
        fields = ["title", "credit_value", "prerequisite_tool_ids"]
        tasks = self._claimable_tasks(date_key, weekday, fields, member)
        events_query = {"status": "open", "$or": [{"event_date": None}, {"event_date": {"$gte": date_key}}]}
        cleared, claimed_once, in_progress = set(), set(), set()
        if member:
            cleared = {str(tool) for tool in self.valid_tools(member.member_id, now)}
            events_query["attendee_ids"] = {"$nin": [member.member_id, str(member.member_id)]}
            claims = self.db.volunteer_tasks.find({
                "claimed_by_id": member.member_id, "parent_task_id": {"$ne": None},
                "status": {"$in": ["claimed", "pending", "completed"]}}, ["parent_task_id", "status"])
            for claim in claims:
                claimed_once.add(claim["parent_task_id"])
                if claim["status"] != "completed":
                    in_progress.add(claim["parent_task_id"])

        def qualified(row, *, bounty=False):
            if not member or (not bounty and member.role in ("admin", "board_member", "resource_manager")):
                return True
            return all(str(tool) in cleared for tool in row.get("prerequisite_tool_ids", []))

        # Each candidate is ranked once across tasks and events. Only multi-use
        # parent tasks can earn a reserved weekday slot.
        candidates = []
        for task in tasks:
            linked = task.get("ticket_id") is not None
            blocked = claimed_once if task["status"] == "reusable" else in_progress
            if task["_id"] in blocked or not qualified(task, bounty=linked):
                continue
            # The query has already matched the configured weekday and cooldown.
            priority = task["status"] != "available" and task.get("day_of_week") is not None
            candidates.append((task, "task", priority))
        for event in self.db.volunteer_events.find(events_query, fields + ["event_date"]):
            if qualified(event):
                candidates.append((event, "event", False))
        if member:
            candidates = [c for c in candidates if c[0].get("credit_value", 1) >= min_points]
        candidates.sort(key=lambda c: (-c[0].get("credit_value", 1), c[0]["title"].casefold(),
                                       str(c[0]["_id"]), c[1]))
        promoted = [c for c in candidates if c[2]][:min(limit, 2 if member else 3)]
        promoted_ids = {(kind, row["_id"]) for row, kind, _ in promoted}
        rest = (c for c in candidates if (c[1], c[0]["_id"]) not in promoted_ids)
        chosen = (promoted + list(rest))[:limit]
        return [(row["title"], points(row.get("credit_value", 1))) for row, _, _ in chosen]

    def leaderboard(self):
        pipeline = [
            {"$match": {"status": {"$in": ["approved", "reversal"]}}},
            {"$group": {"_id": "$member_id", "total": {"$sum": "$credit_value"}}},
            {"$sort": {"total": -1, "_id": 1}},
        ]
        members = self.directory_members
        if members is not None:
            leaders = []
            with self.db.volunteer_credits.aggregate(pipeline) as totals:
                for row in totals:
                    member = members.get(row["_id"])
                    if member:
                        leaders.append((short_name(member.get("firstname"), member.get("lastname")), points(row["total"])))
                        if len(leaders) == 10:
                            break
            return leaders
        pipeline += [
            {"$lookup": {"from": "members", "localField": "_id", "foreignField": "_id", "as": "member"}},
            {"$unwind": "$member"}, {"$match": {"member.merged_at": None}}, {"$limit": 10},
            {"$project": {"first": "$member.firstname", "last": "$member.lastname", "total": 1}},
        ]
        return [(short_name(row.get("first"), row.get("last")), points(row["total"]))
                for row in self.db.volunteer_credits.aggregate(pipeline)]

    def skills(self, days, now, approvals=()):
        group = {"_id": "$tool_id", "count": {"$sum": 1}, "weight": {"$sum": signoff_weight(now)}}
        if approvals:
            # Match only live candidates in the same read that excludes revoked and renewed grants.
            group["matches"] = {"$addToSet": {"$cond": [
                {"$in": ["$_id", list(approvals)]}, "$_id", None,
            ]}}
        counts = self.db.tool_checkouts.aggregate([
            {"$match": new_signoffs({"$gte": now - timedelta(days=days), "$lte": now})},
            {"$group": group},
        ], maxTimeMS=5000)
        by_tool = {row["_id"]: row for row in counts}
        if not by_tool:
            return ()
        visible = {"disabled": {"$ne": True}}
        tools = list(self.db.tools.find({**visible, "_id": {"$in": list(by_tool)}}, ["name", "shop_id"]))
        shops = {row["_id"]: row for row in self.db.shops.find(
            {**visible, "_id": {"$in": list({tool.get("shop_id") for tool in tools})}}, ["name", "color_id"])
            if row.get("name")}
        skills, matches = {}, {}
        for tool in tools:
            shop = shops.get(tool.get("shop_id"))
            if not shop or not tool.get("name"):
                continue
            tool_id = tool["_id"]
            row = by_tool[tool_id]
            skills[tool_id] = Skill(tool["name"], shop["name"], str(shop.get("color_id", "1")),
                                    row["count"], row["weight"])
            for checkout in row.get("matches", ()):
                if checkout is not None:
                    matches[checkout] = tool_id

        # Receipt order, not query order or tool name, decides which visible approval wins.
        for checkout in reversed(approvals):
            if checkout in matches:
                winner = matches[checkout]
                other = max((row.score for key, row in skills.items() if key != winner), default=0)
                skills[winner] = replace(skills[winner], weight=other + 1, promoted_by=checkout)
                break
        return tuple(skills.values())

    def _dated_checkins(self, start, end, fields, *, timeout=None):
        seconds, finish = start.timestamp(), end.timestamp()
        # Both legacy fields contain seconds, milliseconds and BSON dates.
        # ISO strings may carry a different zone; normalize before the final cut.
        ranges = [(seconds, finish), (seconds * 1000, finish * 1000), (start, end),
                  (str(int(seconds)), str(int(finish))), (str(int(seconds * 1000)), str(int(finish * 1000))),
                  ((start - timedelta(days=1)).date().isoformat(), (end + timedelta(days=2)).date().isoformat())]
        query = {"$or": [{field: {"$gte": low, "$lte": high}}
                         for field in ("timeOf", "time", "_id") for low, high in ranges]}
        cursor = self.db.checkins.find(query, fields)
        if timeout:
            cursor = cursor.max_time_ms(timeout).batch_size(256)
        for doc in cursor:
            stamp = checkin_time(doc) or checkin_time({"time": doc["_id"]})
            if stamp is not None and start <= stamp <= end:
                yield doc, stamp

    def _checkin_records(self, start, end):
        fields = ["timeOf", "time", "holder", "name", "uid", "cardUID", "member_id", "where", "reader"]
        for doc, stamp in self._dated_checkins(start, end, fields):
            yield Checkin.from_document(doc, stamp)

    def busy_slice(self, end):
        end = end.astimezone(UTC)
        start = end - timedelta(hours=24)
        counts = {}
        hour = start.replace(minute=0, second=0, microsecond=0)
        while hour < end:
            counts[weekday_hour(hour)] = 0
            hour += timedelta(hours=1)
        for _, stamp in self._dated_checkins(start, end, ["timeOf", "time"], timeout=5000):
            if stamp < end:
                counts[weekday_hour(stamp)] += 1
        return counts

    def _checkin_directory(self, events):
        # Resolve cards in bulk once, including multiple cards assigned to the
        # same member. Name-only history remains usable without a current card.
        directory = Directory()
        uids = {uid_key(event.uid) for event in events if event.uid}
        member_ids = {event.member_id for event in events if event.member_id is not None}
        if uids:
            for card in self.db.cards.find({"uid": {"$in": [uid_filter(uid) for uid in uids]}}, ["uid", "member_id"]):
                directory.update("cards", "insert", card)
                if card.get("member_id"):
                    member_ids.add(card["member_id"])
        if member_ids:
            ids = member_ids | {object_id(key) for key in member_ids}
            for member in self.db.members.find({"_id": {"$in": list(ids)}, "merged_at": None},
                                               ["firstname", "lastname"]):
                directory.update("members", "insert", member)
            for key in member_ids - directory.members.keys():
                if object_id(key) in directory.members:
                    directory.members[key] = directory.members[object_id(key)]
        return directory

    def recent(self, now):
        end = now.astimezone(UTC)
        candidates = {}
        for event in self._checkin_records(end - RECENT_WINDOW, end):
            key = event.member_id, uid_key(event.uid), event.name.casefold()
            if key not in candidates or event.order() > candidates[key].order():
                candidates[key] = event

        directory = self._checkin_directory(candidates.values())
        history = RecentCheckins()
        for event in sorted(candidates.values(), key=Checkin.order, reverse=True):
            history.add(event.with_directory(directory), end)
        return history.entries

    def checkin_details(self, now):
        end = now.astimezone(UTC)
        records = sorted(self._checkin_records(end - timedelta(hours=24), end),
                         key=Checkin.order, reverse=True)
        directory = self._checkin_directory(records)
        return [(checkin_name(record, directory), local_datetime(record.at)) for record in records]
