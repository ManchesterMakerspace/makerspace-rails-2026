"""Read-only Rails analytics. Nothing containing an individual's identity is persisted."""
from __future__ import annotations

import calendar
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from analytics.config import EASTERN
from analytics.money import decode

DAY = timedelta(days=1)
PERSON = {"firstname": {"$ne": "Landlord"}, "lastname": {"$ne": "Fob"}}
MEMBER = {**PERSON, "merged_at": None}
GOOD = {"status": {"$in": ["activeMember", "pending"]}}


def midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, EASTERN).astimezone(UTC)


def utc(value: datetime) -> datetime:
    # The default PyMongo decoder returns naive UTC.
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


def previous_month(when: datetime) -> datetime:
    year, month = (when.year, when.month - 1) if when.month > 1 else (when.year - 1, 12)
    return when.replace(year=year, month=month, day=min(when.day, calendar.monthrange(year, month)[1]))


def _subscribed(row):
    return row.get("subscription") is True or bool(str(row.get("subscription_id") or "").strip())


def _renewals(db, candidates):
    # WeeklyMembershipReport also checks household and earned plans for these reminders.
    households = {
        str(row["groupName"]) for row in db.groups.find(
            {"groupName": {"$ne": None}}, {"groupName": 1, "subscription": 1, "subscription_id": 1})
        if _subscribed(row)
    }
    earned = {row["member_id"] for row in db.earned_memberships.find(
        {"status": {"$ne": "suspended"}, "member_id": {"$ne": None}}, {"member_id": 1})}
    return sum(
        not _subscribed(row) and row["_id"] not in earned
        and str(row.get("groupName")) not in households
        for row in candidates
    )


def _members(db, now, now_ms):
    # Match lib/service/analytics.rb, including inclusive expiry and the rolling
    # calendar month in the Rails server's UTC clock. Lost has no status filter.
    then = previous_month(now)
    active = {**GOOD, "expirationTime": {"$gte": now_ms}}
    counters = {
        "totalMembers": active,
        "newMembers": {**GOOD, "startDate": {"$gte": then}},
        "lostMembers": {"expirationTime": {"$gte": int(then.timestamp()) * 1000, "$lt": now_ms}},
        "subscribedMembers": {
            **active, "$or": [{"subscription_id": {"$ne": None}}, {"subscription": True}],
        },
    }
    facets = {key: [{"$match": match}, {"$count": "n"}] for key, match in counters.items()}
    facets["renewals"] = [
        {"$match": {**GOOD, "expirationTime": {"$gte": now_ms, "$lte": now_ms + 14 * 86_400_000}}},
        {"$project": {"groupName": 1, "subscription": 1, "subscription_id": 1}},
    ]
    result = next(db.members.aggregate([{"$match": MEMBER}, {"$facet": facets}]), {})
    counts = {key: result[key][0]["n"] if result.get(key) else 0 for key in counters}
    counts["renewalsDue"] = _renewals(db, result.get("renewals", []))
    return counts


def _dollars(invoice):
    # Legacy Rails invoice amounts are dollar floats. Round each invoice before summing.
    try:
        value = Decimal(str(decode(invoice).get("amount")))
        if value.is_finite():
            return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        pass
    # A damaged invoice still counts. Do not present a partial dollar total.
    return None


def _total(values):
    return None if None in values else sum(values, Decimal("0.00"))


def _invoices(db, now, now_ms):
    # The Rails Past Due lookup deliberately differs from the four member facets.
    # It checks status and expiration, with no merged_at predicate.
    due = db.invoices.aggregate([
        {"$match": {"due_date": {"$lt": now}, "settled_at": None, "transaction_id": None,
                    "membership_paid_confirmed_at": None}},
        {"$lookup": {"from": "members", "localField": "member_id", "foreignField": "_id", "as": "member"}},
        {"$match": {"member": {"$elemMatch": {**PERSON, **GOOD, "expirationTime": {"$gte": now_ms}}}}},
        {"$project": {"_id": 0, "due_date": 1, "amount": 1}},
    ])
    aging = {key: {"count": 0, "amount": Decimal("0.00")} for key in ("under30", "30to59", "60plus")}
    for row in due:
        days = (now - utc(row["due_date"])).days
        bucket = aging["under30" if days < 30 else "30to59" if days < 60 else "60plus"]
        bucket["count"] += 1
        bucket["amount"] = _total([bucket["amount"], _dollars(row)])
    pending = db.invoices.find({"refunded": False, "refund_requested": {"$ne": None}}, {"amount": 1, "_id": 0})
    refunds = [_dollars(row) for row in pending]
    return {
        "pastDueInvoices": sum(b["count"] for b in aging.values()),
        "pastDueAmount": _total([b["amount"] for b in aging.values()]), "aging": aging,
        "refundsPending": len(refunds), "refundRequestedInvoiceAmount": _total(refunds),
    }


def snapshot(store, now: datetime) -> dict:
    """Take one point-in-time reading, ready to store as an aggregate-only document."""
    now = utc(now)
    now_ms = int(now.timestamp()) * 1000
    return {"capturedAt": now, **_members(store.membership, now, now_ms),
            **_invoices(store.membership, now, now_ms)}


def _visitors(db, start, end):
    # CheckinTimeHelper accepts both seconds and milliseconds in either field.
    owners = {str(card["uid"]): card["member_id"] for card in db.cards.find(
        {"uid": {"$ne": None}, "member_id": {"$ne": None}}, {"_id": 0, "uid": 1, "member_id": 1})
        if str(card["uid"]).strip()}
    query = {"$or": [
        {field: {"$gte": start * scale, "$lt": end * scale}}
        for field in ("timeOf", "time") for scale in (1, 1000)
    ]}
    visitors = set()
    for checkin in db.checkins.find(query, {"_id": 0, "uid": 1, "timeOf": 1, "time": 1}):
        owner = owners.get(str(checkin.get("uid")))
        raw = checkin.get("timeOf")
        if raw is None or not str(raw).strip():
            raw = checkin.get("time")
        try:
            value = int(raw)
        except (TypeError, ValueError, OverflowError):
            continue
        seconds = value // 1000 if value > 10_000_000_000 else value
        if owner is not None and start <= seconds < end:
            visitors.add(owner)
    return len(visitors)


def activity(store, start: date, end: date) -> dict:
    """Report period facts separately from the six point-in-time dashboard cards."""
    db = store.membership
    lower, upper = midnight(start), midnight(end + DAY)
    window = {"$gte": lower, "$lt": upper}
    begin, stop = int(lower.timestamp()), int(upper.timestamp())
    cutoff = min(stop, int(datetime.now(UTC).timestamp()))
    joins = db.members.count_documents({**MEMBER, "startDate": {"$gte": lower, "$lt": datetime.fromtimestamp(cutoff, UTC)}})
    expirations = db.members.count_documents({
        **MEMBER, "expirationTime": {"$gte": begin * 1000, "$lt": cutoff * 1000},
    })
    return {
        "joins": joins, "expirations": expirations,
        "visitors": _visitors(db, begin, stop),
        "tasks": db.volunteer_tasks.count_documents({"status": "completed", "completed_at": window}),
        "credits": db.volunteer_credits.count_documents({"status": "approved", "created_at": window}),
    }
