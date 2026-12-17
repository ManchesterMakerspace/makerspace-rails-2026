"""Provider synchronization, dated coverage and restartable historical imports."""
import logging
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from pymongo import UpdateOne

from . import providers
from .config import DATA, EASTERN, now
from .money import decode, encode
from .reconcile import reconcile


@contextmanager
def writer():
    """Serialize financial rebuilds across the backend and docker compose exec CLI."""
    import fcntl
    DATA.mkdir(exist_ok=True, parents=True)
    with (DATA / "writer.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def coverage(ranges, start, end):
    intervals = sorted([*ranges, [start.isoformat(), end.isoformat()]])
    result = []
    for lo, hi in intervals:
        if result and date.fromisoformat(lo) <= date.fromisoformat(result[-1][1]) + timedelta(days=1):
            result[-1][1] = max(hi, result[-1][1])
        else:
            result.append([lo, hi])
    return result


def _balances(coll, account, latest, intervals):
    """Walk backwards from the current balance, or calculate activity since import."""
    points = dict(account.get("balances") or {})
    points.update(latest)
    anchors = {}
    for currency, point in points.items():
        if point.get("observedAt") and point.get("current") is not None:
            observed = point["observedAt"].astimezone(EASTERN).date().isoformat()
            anchors[currency] = next(((lo, observed) for lo, hi in intervals if lo <= observed <= hi), None)
    sums = {}
    currencies = set(points)
    projection = {"amount": 1, "currency": 1, "runningBalance": 1, "activityDate": 1}
    where = {"status": {"$in": ["settled", "posted"]}, "removed": {"$ne": True}}
    if not anchors:
        # Processors have no wallet anchor. Sum in MongoDB rather than downloading
        # the entire ledger on every sync.
        for item in coll.aggregate([{"$match": where},
                                    {"$group": {"_id": "$currency", "total": {"$sum": "$amount"}}}]):
            sums[item["_id"]] = decode(item["total"])
            points.setdefault(item["_id"], {})
        for code, point in points.items():
            point.update(anchored=False, running=sums.get(code, Decimal(0)))
        return points
    changes = []
    for doc in coll.find(where, projection).sort([("activityDate", -1), ("_id", -1)]).batch_size(250):
        row = decode(doc)
        code = row["currency"]
        currencies.add(code)
        total = sums.get(code, Decimal("0"))
        point = points.setdefault(code, {})
        dates = anchors.get(code)
        if not dates or not dates[0] <= row["activityDate"] <= dates[1]:
            if "runningBalance" in row:
                changes.append(UpdateOne({"_id": row["_id"]}, {"$unset": {"runningBalance": ""}}))
            continue
        anchor = point["current"]
        if row.get("runningBalance") != anchor - total:
            changes.append(UpdateOne({"_id": row["_id"]}, {"$set": encode({"runningBalance": anchor - total})}))
        if len(changes) >= 80:
            coll.bulk_write(changes)
            changes.clear()
        sums[code] = total + row["amount"]
    if changes:
        coll.bulk_write(changes)
    for code in currencies:
        point = points[code]
        point["anchored"] = point.get("current") is not None
        point["running"] = point["current"] if point["anchored"] else sums.get(code, Decimal(0))
    return points


def _import(store, account, credentials, start, end, throttle, *, historical):
    kind = account["type"]
    coll = store.collection(account)
    cursor = None if historical else account.get("cursor")
    if kind == "eventbrite" and not historical:
        cursor = "incremental"
    points, count, checkpoint = {}, 0, None
    for page in providers.fetch(account, credentials, start, end, cursor, throttle):
        store.ingest(account, page)
        points.update(page.balances)
        count += len(page.transactions)
        if page.cursor:
            checkpoint = page.cursor
    # An institution can supply less history than requested. Avoid declaring
    # unobserved bank history or pre-organization years fully covered.
    if kind in ("plaid", "eventbrite", "braintree"):
        first = coll.find_one({"removed": {"$ne": True}}, {"activityDate": 1},
                              sort=[("activityDate", 1), ("_id", 1)])
        first_day = date.fromisoformat(first["activityDate"]) if first else end
        if kind == "plaid" and not historical and not cursor:
            start = first_day
        elif start.year == 1998 or kind == "plaid":
            start = min(end, max(first_day, start))
    intervals = coverage(account.get("coverage", []), start, end)
    fields = {"balances": _balances(coll, account, points, intervals), "coverage": intervals,
              "coverageStart": intervals[-1][0], "coverageEnd": intervals[-1][1]}
    if not historical:
        fields["lastSuccessfulSync"] = now()
        if checkpoint:
            fields["cursor"] = checkpoint
    # Commit the incremental cursor only after every page and derived balance succeeded.
    store.db.accounts.update_one({"_id": account["_id"]}, {"$set": encode(fields)})
    return count


def _credentials(store, account):
    if account["status"] != "active":
        raise ValueError("Finish account setup before importing")
    return store.load_profile(account["credentialProfileId"], account["type"])


def report_error(slack, exc, event):
    payload = exc.payload if isinstance(exc, providers.ProviderError) else {"code": type(exc).__name__}
    logging.error("%s %s", event, payload)
    if slack and payload.get("code") not in {"HISTORY_NOT_READY", "RATE_LIMIT_DEFERRED"}:
        slack.alert(event, payload)


def sync(store, slack=None, account_id=None, *, failed_only=False):
    today = now().astimezone(EASTERN).date()
    throttle = providers.Throttle(store.db.cooldowns)
    failures = 0
    with writer():
        accounts = [store.get(account_id)] if account_id else store.accounts()
        for account in accounts:
            if failed_only and not account.get("lastFailure"):
                continue
            try:
                credentials = _credentials(store, account)
                prior = account.get("lastSuccessfulSync")
                start = (prior.astimezone(EASTERN).date() - timedelta(days=7) if prior
                         else today - timedelta(days=62))
                if account["type"] == "plaid" and not account.get("cursor"):
                    start = date(1998, 1, 1)
                count = _import(store, account, credentials, start, today, throttle, historical=False)
                logging.info("%s sync processed %d rows", account["type"], count)
                store.db.accounts.update_one({"_id": account["_id"]}, {"$unset": {"lastFailure": ""}})
            except Exception as exc:
                failures += 1
                report_error(slack, exc, "Account synchronization failed")
                store.db.accounts.update_one({"_id": account["_id"]}, {"$set": {"lastFailure": now()}})
        reconcile(store)
    return failures


def backfill(store, account_id=None, start=None, end=None, resume=None):
    jobs = store.db.jobs
    throttle = providers.Throttle(store.db.cooldowns)
    if resume:
        job = jobs.find_one({"_id": resume, "job": "backfill"})
        if not job:
            raise ValueError("Unknown backfill")
        account_id = job["accountId"]
        if job["status"] == "complete":
            return resume
        start, end = date.fromisoformat(job["next"]), date.fromisoformat(job["end"])
    account = store.get(account_id)
    credentials = _credentials(store, account)
    if not resume:
        earliest = providers.earliest(account, credentials, throttle)
        today = now().astimezone(EASTERN).date()
        start, end = start or earliest, end or today
        if start > end or end > today or start < earliest:
            raise ValueError(f"Range outside provider history. Earliest available request is {earliest}")
        job = {"_id": str(uuid4()), "createdAt": now(), "job": "backfill",
               "accountId": account_id, "start": start.isoformat(), "end": end.isoformat(),
               "next": start.isoformat(), "status": "ready", "processed": 0}
        jobs.insert_one(job)
    job_id = job["_id"]
    print(f"Backfill {job_id}", flush=True)
    # Cursor-based sources replay a full uncommitted sequence on failure.
    size = {"paypal": 31, "braintree": 366}.get(account["type"], (end - start).days + 1)
    try:
        jobs.update_one({"_id": job_id}, {"$set": {"status": "running"}})
        while start <= end:
            limit = min(start + timedelta(days=size - 1), end)
            with writer():
                account = store.get(account_id)
                count = _import(store, account, credentials, start, limit, throttle, historical=True)
            start = limit + timedelta(days=1)
            jobs.update_one({"_id": job_id}, {"$set": {"next": start.isoformat()},
                                              "$inc": {"processed": count}})
        with writer():
            reconcile(store)
        jobs.update_one({"_id": job_id}, {"$set": {"status": "complete", "finishedAt": now()}})
    except BaseException:
        jobs.update_one({"_id": job_id}, {"$set": {"status": "interrupted"}})
        raise
    return job_id


def check_capacity(store, slack):
    # Dedicated cluster, three databases. Include the size of the indexes.
    usage = collections = 0
    for db in (store.db, store.transactions, store.profiles.database):
        stats = db.command("dbStats", scale=1)
        usage += stats["dataSize"] + stats["indexSize"]
        collections += stats["collections"]
    level = max(usage / 500_000_000, collections / 500) * 100
    for threshold in (95, 85, 70):
        if level >= threshold:
            report_error(slack, providers.ProviderError("atlas", f"CAPACITY_{threshold}"),
                         "Atlas capacity warning")
            break
    return usage, collections
