"""Single-account search. The exact same iterator powers the modal and Tableau."""
import csv
import io
import os
import re
import unicodedata
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from .config import EASTERN, now
from .money import decode, encode

FIELDS = (
    "accountId", "accountName", "provider", "_id", "providerId", "legacyId",
    "activityDate", "transactionDate", "postedDate", "settledDate", "currency",
    "amount", "gross", "fee", "net", "runningBalance", "kind", "status",
    "category", "description", "merchant", "payee", "payerName", "payerEmail",
    "isTransfer", "matchedAccount", "reconciliationId", "matchMethod", "excluded",
    "disbursementDate", "disbursementCurrency", "disbursementAmount", "disbursementMatchDate",
)
PAGE = 10


def fold(value):
    return unicodedata.normalize("NFKC", value).casefold()


def texts(value):
    if isinstance(value, str):
        yield fold(value)
    elif isinstance(value, dict):
        for item in value.values():
            yield from texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from texts(item)


def predicates(filters, cursor=None, today=None, *, legacy=False):
    today = today or now().astimezone(EASTERN).date()
    parts = [{"removed": {"$ne": True}}]
    identifier = (filters.get("id") or "").strip()
    if identifier:
        keys = ("_id", "providerId", "legacyId") if legacy else ("_id", "providerId")
        parts.append({"$or": [{key: identifier} for key in keys]})
    start, end = filters.get("start"), filters.get("end")
    if start or end:
        if not start or not end or date.fromisoformat(start) > date.fromisoformat(end):
            raise ValueError("Supply both dates in chronological order")
        parts.append({"activityDate": {"$gte": date.fromisoformat(start).isoformat(),
                                       "$lte": date.fromisoformat(end).isoformat()}})
    elif not identifier and not filters.get("all"):
        parts.append({"activityDate": {"$gte": (today - timedelta(days=30)).isoformat(),
                                       "$lte": today.isoformat()}})
    amounts = {}
    for key, op in (("min", "$gte"), ("max", "$lte")):
        if filters.get(key) not in ("", None):
            raw = str(filters[key]).strip()
            if not re.fullmatch(r"[+-]?(?:\d{1,30}(?:\.\d{0,2})?|\.\d{1,2})", raw):
                raise ValueError("Use a dollar amount with at most two decimal places")
            amounts[op] = Decimal(raw)
    if amounts:
        if len(amounts) == 2 and amounts["$gte"] > amounts["$lte"]:
            raise ValueError("Minimum exceeds maximum")
        parts.append({"currency": "USD", "amount": encode(amounts)})
    if cursor:
        day, row_id = cursor
        parts.append({"$or": [{"activityDate": {"$lt": day}},
                              {"activityDate": day, "_id": {"$lt": row_id}}]})
    return {"$and": parts}


def matches(row, filters):
    payee = fold((filters.get("payee") or "").strip())
    text = fold((filters.get("text") or "").strip())
    if payee and not any(payee in fold(row.get(key) or "")
                         for key in ("payee", "merchant", "payerName", "payerEmail")):
        return False
    return not text or any(text in value for value in texts(row))


def iterate(store, account, filters, cursor=None, *, cancelled=None):
    query = predicates(filters, cursor, legacy=account["type"] == "braintree")
    rows = store.collection(account).find(query).sort([("activityDate", -1), ("_id", -1)])
    with rows.batch_size(150) as docs:
        for doc in docs:
            if cancelled and cancelled():
                return
            row = decode(doc)
            if "contact" in row:
                row.update(store.vault.open(row.pop("contact")))
            if matches(row, filters):
                yield row


def page(store, account, filters, cursor, *, cancelled=None):
    results = []
    for row in iterate(store, account, filters, cursor, cancelled=cancelled):
        if len(results) == PAGE:
            last = results[-1]
            return results, (last["activityDate"], last["_id"])
        results.append(row)
    return results, None


def cell(value):
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, str) and (value.lstrip().startswith(("=", "+", "-", "@"))
                                   or value.startswith(("\t", "\r", "\n"))):
        return "'" + value
    return value


def export(store, account, filters, folder, *, limit=25 * 1024 * 1024, actor="cli"):
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    prefix = f"transactions-{account['_id']}-{uuid4().hex[:8]}"
    paths = []
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")

    def serialize(values):
        buffer.seek(0)
        buffer.truncate()
        writer.writerow(values)
        return buffer.getvalue().encode("utf-8")

    header = serialize(["transactionId" if field == "_id" else field for field in FIELDS])

    def part():
        path = folder / f"{prefix}-{len(paths) + 1:04d}.csv"
        output = os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")
        paths.append(path)
        output.write(header)
        return output

    output = part()
    count = 0
    try:
        for row in iterate(store, account, filters):
            row.update(accountId=account["_id"], accountName=account["name"], provider=account["type"])
            line = serialize(cell(row.get(field)) for field in FIELDS)
            if output.tell() > len(header) and output.tell() + len(line) > limit:
                output.close()
                output = part()
            output.write(line)
            count += 1
        output.close()
        store.db.jobs.insert_one({"job": "export", "accountId": account["_id"], "rows": count, "requestedBy": actor,
                                  "createdAt": now(), "start": filters.get("start"), "end": filters.get("end")})
        return paths
    except BaseException:
        output.close()
        for path in paths:
            path.unlink(missing_ok=True)
        raise
