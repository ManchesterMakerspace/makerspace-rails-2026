"""Use local calendar keys to make retries and daylight saving transitions safe."""
import logging
import signal
from datetime import date, timedelta
from functools import partial

from apscheduler.schedulers.blocking import BlockingScheduler

from .config import DATA, EASTERN, SOCKET, now
from .money import encode
from .reports import render, snapshot
from .sync import check_capacity, report_error, sync


def sunday(day):
    return day - timedelta(days=(day.weekday() + 1) % 7)


def capture(store, instant):
    for account in store.accounts():
        if account.get("balances"):
            store.db.balance_snapshots.insert_one(encode({
                "accountId": account["_id"], "capturedAt": instant, "balances": account["balances"]}))
    store.db.membership_snapshots.insert_one(encode(snapshot(store, instant)))


def due(day, hour):
    """Report schedules use inclusive Eastern calendar dates."""
    if hour >= 6:
        end = day - timedelta(days=1)
        if day == sunday(day):
            yield "weekly", day - timedelta(days=7), end
        if day.day == 1:
            yield "monthly", end.replace(day=1), end
    if hour >= 22:
        yield "nightly", sunday(day), day


def tick(store, slack, instant):
    local = instant.astimezone(EASTERN)
    today = local.date()
    jobs = store.db.jobs

    def run(key, operation):
        job = jobs.find_one({"_id": key})
        if job and (job["status"] == "complete" or
                    (job["status"] == "failed" and job["retryAt"] > instant)):
            return
        jobs.update_one({"_id": key}, {"$set": {"status": "running", "job": key.split("/")[0]},
                                      "$setOnInsert": {"createdAt": instant}}, upsert=True)
        try:
            result = operation()
            if key.startswith("sync/") and result:
                # The importer already logged each source separately.
                jobs.update_one({"_id": key}, {"$set": {"status": "failed",
                                 "retryAt": now() + timedelta(minutes=15), "error": "PartialSync"}})
                return
        except Exception as error:
            jobs.update_one({"_id": key}, {"$set": {"status": "failed",
                             "retryAt": now() + timedelta(minutes=15), "error": type(error).__name__}})
            report_error(slack, error, f"Scheduled {key.split('/')[0]} failed")
        else:
            jobs.update_one({"_id": key}, {"$set": {"status": "complete", "finishedAt": now()}})

    run(f"capture/{today}", lambda: capture(store, now()))
    run(f"capacity/{today}", lambda: check_capacity(store, slack))
    # Also refresh before scheduled reports. An unavailable provider must not
    # prevent a report on the sources that did respond.
    slot = max(h for h in (0, 4, 6, 8, 12, 16, 20, 22) if h <= local.hour)
    sync_key = f"sync/{today}/{slot}"
    partial_failure = jobs.find_one({"_id": sync_key, "status": "failed", "error": "PartialSync"})
    run(sync_key, partial(sync, store, slack, failed_only=bool(partial_failure)))
    last = store.db.settings.find_one({"_id": "scheduler"})
    day = date.fromisoformat(last["day"]) if last else today
    pending = []
    while day <= today:
        for kind, start, end in due(day, local.hour if day == today else 23):
            if kind == "nightly":
                if day == today and slack.enabled:
                    pending.append((f"nightly/{day}", start, end))
                continue
            pending.append((f"{kind}/{day}", start, end))
            if kind == "weekly" and slack.enabled and day == sunday(today):
                pending.append((f"post/{day}", start, end))
        day += timedelta(days=1)
    # Persist scheduled windows before marking the day seen. Never invent
    # historical membership snapshots for days the daemon was offline.
    for key, start, end in pending:
        jobs.update_one({"_id": key}, {"$setOnInsert": {
            "status": "pending", "createdAt": instant, "job": key.split("/")[0],
            "start": start.isoformat(), "end": end.isoformat()}}, upsert=True)
    if not last or last["day"] != today.isoformat():
        store.db.settings.update_one({"_id": "scheduler"}, {"$set": {"day": today.isoformat()}}, upsert=True)
    for job in jobs.find({"status": {"$in": ["running", "pending", "failed"]},
                          "job": {"$in": ["weekly", "monthly", "post", "nightly"]}}).sort("start", 1):
        start, end = date.fromisoformat(job["start"]), date.fromisoformat(job["end"])
        kind = job["job"]
        if kind in ("post", "nightly"):
            if (kind == "post" and end + timedelta(days=1) != sunday(today)) or (
                    kind == "nightly" and end != today):
                jobs.update_one({"_id": job["_id"]}, {"$set": {"status": "superseded"}})
                continue
            if not slack.enabled:
                continue
            action = slack.weekly if kind == "post" else slack.nightly
            run(job["_id"], partial(action, start, end))
        else:
            run(job["_id"], partial(render, store, start, end, ("html", "pdf"), DATA / "reports" / kind))


def serve(store, slack):
    scheduler = BlockingScheduler(timezone=EASTERN)

    def cycle():
        try:
            tick(store, slack, now())
        except Exception as error:
            report_error(slack, error, "Scheduling failed")

    slack.serve(SOCKET)
    scheduler.add_job(cycle, "cron", minute="*/5", next_run_time=now(), max_instances=1, coalesce=True,
                      misfire_grace_time=240)
    signal.signal(signal.SIGTERM, lambda *_: scheduler.shutdown(wait=True))
    logging.info("Analytics backend ready")
    scheduler.start()
