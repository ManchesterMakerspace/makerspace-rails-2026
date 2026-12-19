"""Rebuild derived account flags from ledger facts and persistent operator decisions."""
import hashlib
import json
import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from pymongo import UpdateOne

from .config import now
from .money import decode

DAYS = 3
_FLAGS = ("isTransfer", "matchedAccount", "reconciliationId", "excluded", "matchMethod", "disbursementMatchDate")
_PAYOUT = re.compile(r"\b(?:braintree|eventbrite)\b", re.I)


def pair_id(a, b):
    return hashlib.sha256(json.dumps(sorted([a, b])).encode()).hexdigest()[:24]


def _candidate(a, b):
    # Higher rank wins only if each side independently selects the other.
    if a.get("reference") and a["reference"] == b.get("reference"):
        return 3
    if "transfer" in (a.get("kind"), b.get("kind")):
        return 2
    return 1


def _disbursements(store, sources):
    """Batch by merchant's actual payout date and currency, never transaction creation."""
    batches = defaultdict(list)
    for account in sources:
        if account["type"] != "braintree":
            continue
        grouped = store.collection(account).aggregate([
            {"$match": {"disbursementDate": {"$exists": True}, "disbursementAmount": {"$ne": None},
                        "status": "settled", "fundsHeld": {"$ne": True}, "removed": {"$ne": True}}},
            {"$group": {"_id": {"day": "$disbursementDate", "currency": "$disbursementCurrency"},
                        "total": {"$sum": "$disbursementAmount"}}},
        ])
        for result in grouped:
            amount = decode(result["total"])
            if amount > Decimal(0):
                group = result["_id"]
                batches[group["currency"], amount].append((date.fromisoformat(group["day"]), account))
    return batches


def _payout(row, batches, day):
    if row["amount"] <= 0:
        return None
    label = " ".join(row.get(k) or "" for k in ("description", "payee", "merchant"))
    descriptor = _PAYOUT.search(label)
    if row["kind"] not in ("payout", "transfer") and not descriptor:
        return None
    candidates = [(paid, account) for paid, account in batches.get((row["currency"], row["amount"]), ())
                  if 0 <= (day - paid).days <= 5]
    if len(candidates) == 1 and (not descriptor or descriptor[0].lower() == "braintree"):
        paid, account = candidates[0]
        return {"excluded": True, "matchedAccount": account["name"], "matchMethod": "disbursement",
                "disbursementMatchDate": paid.isoformat()}
    if descriptor or row["kind"] == "payout":
        return {"excluded": True, "matchMethod": "processor-payout"}
    return None


def _write(collection, operations):
    for i in range(0, len(operations), 80):
        collection.bulk_write(operations[i:i + 80])


def reconcile(store):
    db = store.db.reconciliations
    # Persisted decisions are independent of the current provider snapshot.
    decisions = {d["_id"]: d["decision"] for d in db.find({"decision": {"$exists": True}})}
    sources = store.accounts()
    batches = _disbursements(store, sources)
    accounts = {a["_id"]: a for a in sources if a["type"] in ("plaid", "paypal")}
    rows, flags, neighbors = {}, {}, defaultdict(list)
    buckets = defaultdict(list)
    projection = dict.fromkeys((*_FLAGS, "activityDate", "amount", "currency", "reference",
                                "description", "payee", "merchant", "kind", "status", "removed"), 1)
    for uid, account in accounts.items():
        for raw in store.collection(account).find({}, projection).batch_size(300):
            row = decode(raw)
            key = (uid, row["_id"])
            flags[key] = {}
            rows[key] = row
            if row.get("removed") or row["status"] != "posted" or not row["amount"]:
                continue
            day = date.fromisoformat(row["activityDate"])
            payout = _payout(row, batches, day)
            if payout:
                flags[key] = payout
                continue
            for offset in range(-DAYS, DAYS + 1):
                other = (row["currency"], -row["amount"], day + timedelta(days=offset))
                for previous in buckets.get(other, ()):
                    if previous[0] == uid:
                        continue
                    decision = decisions.get(pair_id(key, previous))
                    if decision == "reject":
                        continue
                    rank = 4 if decision == "confirm" else _candidate(row, rows[previous])
                    neighbors[key].append((rank, previous))
                    neighbors[previous].append((rank, key))
            buckets[row["currency"], row["amount"], day].append(key)

    choices = {}
    for key, candidates in neighbors.items():
        highest = max(rank for rank, _ in candidates)
        best = [other for rank, other in candidates if rank == highest]
        if len(best) == 1:
            choices[key] = best[0]

    updates = []
    seen = now()
    for left, candidates in neighbors.items():
        for rank, right in candidates:
            if left >= right:
                continue
            rid = pair_id(left, right)
            matched = choices.get(left) == right and choices.get(right) == left
            if not matched and (choices.get(choices.get(left)) == left or
                                choices.get(choices.get(right)) == right):
                continue
            method = {4: "manual", 3: "reference", 2: "transfer", 1: "inferred"}[rank]
            if matched:
                for source, target in ((left, right), (right, left)):
                    flags[source] = {"isTransfer": True, "excluded": True, "reconciliationId": rid,
                                     "matchedAccount": accounts[target[0]]["name"], "matchMethod": method}
            updates.append(UpdateOne({"_id": rid}, {"$set": {
                "legs": [list(left), list(right)], "method": method, "checkedAt": seen,
                "status": "matched" if matched else "review"}}, upsert=True))
    _write(db, updates)
    db.update_many({"checkedAt": {"$ne": seen}, "status": {"$ne": "inactive"}},
                   {"$set": {"status": "inactive"}})
    for uid, account in accounts.items():
        changes = []
        for key, row in rows.items():
            if key[0] != uid or {k: row[k] for k in _FLAGS if k in row} == flags[key]:
                continue
            update = {"$unset": {k: "" for k in _FLAGS if k not in flags[key]}}
            if flags[key]:
                update["$set"] = flags[key]
            changes.append(UpdateOne({"_id": key[1]}, update))
        _write(store.collection(account), changes)


def decide(store, rid, action):
    collection = store.db.reconciliations
    row = collection.find_one({"_id": rid})
    if not row:
        raise ValueError("Unknown reconciliation")
    if action == "confirm":
        if row["status"] == "inactive" and row.get("decision") != "reject":
            raise ValueError("No longer a candidate")
        for leg in row["legs"]:
            if collection.find_one({"_id": {"$ne": rid}, "decision": "confirm",
                                    "legs": {"$elemMatch": {"$eq": leg}}}):
                raise ValueError("Undo the other manual match first")
    elif action not in ("undo", "reject"):
        raise ValueError("Unknown decision")
    update = {"$unset": {"decision": ""}} if action == "undo" else {"$set": {"decision": action}}
    collection.update_one({"_id": rid}, update)
    reconcile(store)
