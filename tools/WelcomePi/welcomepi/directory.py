"""Read one verified directory revision, through Rails or the tokenless metadata grant."""
from dataclasses import dataclass
from datetime import datetime
import time
from urllib.parse import urlencode

from bson import ObjectId
from bson.timestamp import Timestamp
from pymongo import ReadPreference
from pymongo.read_concern import ReadConcern

from . import station
from .state import CARD_FIELDS, MEMBER_FIELDS, Directory, UTC


TOPIC = "welcomepi-sync/v1/directory/update"
FIELDS = {"members": MEMBER_FIELDS, "cards": CARD_FIELDS}
PAGE_SIZE = 100


def directory_http_error(error):
    """Report the failed operation without exposing request parameters or response text."""
    path = (error.geturl() or "").partition("?")[0]
    endpoint = "directory/changes" if path.endswith("/directory/changes") else "directory/head"
    reasons = {401: "station credential rejected", 403: "request forbidden, check portal access rules",
               410: "directory history expired, full reload required",
               503: "directory verification unavailable"}
    reason = reasons.get(error.code, "request failed")
    return f"GET /api/welcomepi/{endpoint} returned HTTP {error.code} ({reason})"


class HistoryExpired(Exception):
    pass


@dataclass
class DirectoryRead:
    generation: str
    revision: int
    snapshot: Directory | None
    changes: list
    verified_seconds: int


def decode_batch(document):
    generation, after, revision = (document[k] for k in ("generation", "after", "revision"))
    if not isinstance(generation, str) or not generation or type(after) is not int or type(revision) is not int:
        raise ValueError("Invalid directory position")
    reset = after == revision == 0 and "changes" not in document
    if not reset and not 0 <= after < revision:
        raise ValueError("Invalid directory range")
    if "changes" not in document:
        return generation, after, revision, None
    rows = document["changes"]
    if not isinstance(rows, list) or len(rows) != revision - after:
        raise ValueError("Incomplete directory batch")
    records = []
    seen = set()
    for item in rows:
        name, key, record = (item[k] for k in ("collection", "id", "record"))
        if name not in FIELDS or not isinstance(key, (str, int, ObjectId)) or (name, key) in seen:
            raise ValueError("Invalid directory key")
        seen.add((name, key))
        if record is None:
            records.append((name, "delete", {"_id": key}))
        elif isinstance(record, dict) and record.get("_id") == key:
            records.append((name, "replace", {k: record[k] for k in FIELDS[name] if k in record}))
        else:
            raise ValueError("Invalid directory record")
    return generation, after, revision, records


class DirectoryReader:
    def __init__(self, source):
        self.source = source

    def metadata(self, name):
        return self.source.db["welcomepi_directory_" + name].with_options(
            read_preference=ReadPreference.PRIMARY, read_concern=ReadConcern("majority"))

    def head(self):
        device = self.source.station
        if device:
            row = station.request(device.token, device.rails_uri + "/api/welcomepi/directory/head",
                                  custom_headers=device.custom_headers)
        else:
            row = self.metadata("head").find_one({"_id": "directory"})
        if (not row or not isinstance(row.get("generation"), str) or not row["generation"] or
                not isinstance(row.get("revision"), int) or isinstance(row["revision"], bool) or row["revision"] < 0):
            raise ValueError("Directory head unavailable")
        stamp = Timestamp(*row["snapshotTime"])
        if not -5 <= time.time() - stamp.time <= 60:
            raise ValueError("Directory source checkpoint is stale")
        return row["generation"], row["revision"], stamp

    def page(self, generation, after, target):
        device = self.source.station
        if device:
            query = urlencode({"generation": generation, "after": after, "target": target})
            # A 410 needs a full snapshot after the HTTP hold-down. Let the kiosk
            # schedule it instead of immediately requesting a second head.
            page = station.request(device.token, device.rails_uri + "/api/welcomepi/directory/changes?" + query,
                                   custom_headers=device.custom_headers)
            rows = page["changes"]
            if (len(rows) != min(PAGE_SIZE, target - after) or
                    (page["generation"], page["target"], page["after"]) != (generation, target, after + len(rows))):
                raise ValueError("Invalid changes page")
            for row in rows:
                if isinstance(row["id"], dict):
                    row["id"] = ObjectId(row["id"]["$oid"])
        else:
            current, latest, _ = self.head()
            if current != generation:
                raise HistoryExpired()
            if not 0 <= after <= target <= latest:
                raise ValueError("Invalid directory range")
            rows = list(self.metadata("changes").find({
                "generation": generation, "revision": {"$gt": after, "$lte": target},
                "expiresAt": {"$gt": datetime.now(UTC)},
            }).sort("revision", 1).limit(PAGE_SIZE))
            if any(row["revision"] != n for n, row in enumerate(rows, after + 1)):
                raise HistoryExpired()
        if len(rows) != min(PAGE_SIZE, target - after):
            raise HistoryExpired()
        return rows

    def records(self, name, keys, stamp):
        query = {} if keys is None else {"_id": {"$in": keys}}
        pipeline = [{"$match": query}, {"$project": dict.fromkeys(FIELDS[name], 1)}]
        db = self.source.db
        with db.client.start_session(causal_consistency=False) as session:
            with db[name].aggregate(pipeline, session=session,
                                    readConcern={"level": "snapshot", "atClusterTime": stamp}) as cursor:
                yield from cursor

    def read(self, generation, revision, check):
        check()
        current, target, stamp = self.head()
        full = current != generation
        ids = {name: set() for name in FIELDS}
        if not full:
            if target < revision:
                raise ValueError("Directory revision moved backwards")
            try:
                while revision < target:
                    check()
                    rows = self.page(current, revision, target)
                    for row in rows:
                        ids[row["collection"]].add(row["id"])
                    revision += len(rows)
            except HistoryExpired:
                # Refresh the pinned head in case the generation also changed.
                check()
                current, target, stamp = self.head()
                full = True
        cache, changes = Directory() if full else None, []
        for name in FIELDS:
            keys = list(ids[name])
            chunks = [None] if full else (keys[i:i + PAGE_SIZE] for i in range(0, len(keys), PAGE_SIZE))
            for chunk in chunks:
                check()
                missing = set(chunk or ())
                for record in self.records(name, chunk, stamp):
                    check()
                    if full:
                        cache.update(name, "insert", record)
                    else:
                        missing.discard(record["_id"])
                        changes.append((name, "replace", record))
                changes.extend((name, "delete", {"_id": key}) for key in missing)
        return DirectoryRead(current, target, cache, changes, stamp.time)
