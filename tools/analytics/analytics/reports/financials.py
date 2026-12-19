"""Account cash activity and processor sales are separate, non-additive views."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from analytics.money import decode

from .membership import DAY, midnight, utc

ZERO = Decimal(0)
CASH = {"plaid", "paypal"}
SALES = {"braintree", "eventbrite"}
# A scheduled capture starts at local midnight. Keep this small grace period
# explicit, and always print the actual time observed.
CAPTURE_DELAY = timedelta(minutes=5)


def _balance(point):
    for key in ("current", "available", "running"):
        if point.get(key) is not None and (key != "running" or point.get("anchored")):
            return point[key], key
    return None, None


def _position(store, account, cutoff, latest):
    balances = account.get("balances") or {}
    if latest:
        return balances, None
    saved = store.db.balance_snapshots.find_one(
        {"accountId": account["_id"], "capturedAt": {"$lte": cutoff}},
        sort=[("capturedAt", -1)],
    )
    previous = decode(saved["balances"]) if saved else {}
    # A recent balance may have arrived since the last snapshot. Never
    # misrepresent today's balance as the closing balance of an earlier period.
    for code, point in balances.items():
        observed = point.get("observedAt")
        previous_at = previous.get(code, {}).get("observedAt") or (saved or {}).get("capturedAt")
        if observed and utc(observed) <= cutoff and (not previous_at or utc(observed) > utc(previous_at)):
            previous[code] = point
    return previous, (saved or {}).get("capturedAt")


def _tally():
    return {
        "income": ZERO, "outgo": ZERO, "gross": ZERO, "refunds": ZERO,
        "fees": ZERO, "feesKnown": False, "count": 0, "excluded": 0,
        "transfers": 0, "matched": 0, "undatedRefund": False,
    }


def _book(totals, source, tx):
    totals["count"] += 1
    amount = tx["amount"]
    gross = tx.get("gross") if tx.get("gross") is not None else amount
    included = not (tx.get("isTransfer") or tx.get("excluded"))
    if (source in SALES or included) and (tx.get("fee") is not None or tx.get("kind") == "fee"):
        totals["fees"] += amount if tx.get("kind") == "fee" else tx["fee"]
        totals["feesKnown"] = True
    if tx.get("kind") == "refund":
        totals["refunds"] += abs(gross)
    if source in SALES and tx.get("kind") == "sale" and gross > 0:
        totals["gross"] += gross
        # Eventbrite preserves order gross, including later refunded orders,
        # but the order snapshot has no independently dated refund amount.
        if source == "eventbrite" and tx["status"] == "refunded":
            totals["undatedRefund"] = True
    if tx.get("reconciliationId"):
        totals["matched"] += 1
    if tx.get("isTransfer"):
        totals["transfers"] += 1
    elif tx.get("excluded"):
        totals["excluded"] += 1
    elif source in CASH:
        if amount < 0:
            totals["outgo"] -= amount
        else:
            totals["income"] += amount


def _activity(store, account, start, end):
    source = account["type"]
    posted = {"braintree": {"settled"}, "eventbrite": {"posted", "refunded"}}.get(source, {"posted"})
    result = {}
    for tx in store.rows(account, start, end):
        if tx.get("status") not in posted:
            continue
        code = tx["currency"]
        if code not in result:
            result[code] = _tally()
        _book(result[code], source, tx)
    return result


def _disbursements(store, account, name, start, end):
    # Settlement can precede the reporting window. Query the actual disbursement
    # date independently and never substitute settlement amounts or currencies.
    query = {
        "disbursementDate": {"$gte": start.isoformat(), "$lte": end.isoformat()},
        "disbursementAmount": {"$ne": None}, "disbursementCurrency": {"$ne": None},
        "status": "settled", "removed": {"$ne": True}, "fundsHeld": {"$ne": True},
    }
    fields = {"_id": 0, "disbursementDate": 1, "disbursementCurrency": 1, "disbursementAmount": 1}
    totals = {}
    for row in store.collection(account).find(query, fields):
        key = (row["disbursementDate"], row["disbursementCurrency"])
        totals[key] = totals.get(key, ZERO) + decode(row["disbursementAmount"])
    return [{"name": name, "day": day, "currency": code, "amount": amount}
            for (day, code), amount in sorted(totals.items())]


def _coverage(account, start, end):
    intervals = account.get("coverage")
    if intervals is None and account.get("coverageStart") and account.get("coverageEnd"):
        intervals = [(account["coverageStart"], account["coverageEnd"])]
    if not intervals:
        return "Unverified", []
    lower, upper = start.isoformat(), end.isoformat()
    # The importer merges contiguous intervals. Multiple overlaps indicate a gap.
    overlaps = [(max(lo, lower), min(hi, upper)) for lo, hi in intervals if lo <= upper and hi >= lower]
    if not overlaps:
        return "Unavailable", []
    return ("Covered" if (lower, upper) in overlaps else "Partial"), overlaps


def financials(store, start: date, end: date, *, latest=False, include_disbursements=False):
    """Use posted rows only. Missing data is distinct from a covered zero."""
    balances, flows, sales, rows, warnings = {}, {}, {}, [], []
    disbursements = []
    cutoff = midnight(end + DAY) + CAPTURE_DELAY
    for account in store.accounts():
        source = account["type"]
        name = account["name"]
        n = 1
        while name in balances:
            n += 1
            name = f"{account['name']} ({n})"
        coverage, intervals = _coverage(account, start, end)
        if account.get("lastFailure"):
            warnings.append(f"{name} · last synchronization failed")
        if coverage != "Covered":
            warnings.append(f"{name} · {coverage.lower()} transaction coverage")
        points, captured = _position(store, account, cutoff, latest)
        activity = _activity(store, account, start, end)
        if include_disbursements and source == "braintree":
            disbursements.extend(_disbursements(store, account, name, start, end))
        codes = sorted(set(points) | set(activity)) or [account.get("currency") or "USD"]
        balances[name] = {}
        for code in codes:
            point = points.get(code, {})
            balance, basis = _balance(point)
            observed = point.get("observedAt") or captured
            balances[name][code] = balance
            if source in CASH:
                if balance is None:
                    warnings.append(f"{name} · {code} balance unavailable")
                elif not observed or utc(observed) < cutoff - CAPTURE_DELAY - DAY:
                    warnings.append(f"{name} · {code} balance may be stale")
            totals = activity.get(code, _tally())
            known = coverage == "Covered" or totals["count"] > 0
            if source in CASH and known:
                flows.setdefault(name, {})[code] = {key: totals[key] for key in ("income", "outgo")}
            if source in SALES and known:
                tally = sales.setdefault(source, {}).setdefault(code, {"gross": ZERO, "refunds": ZERO})
                tally["gross"] += totals["gross"]
                if totals["undatedRefund"]:
                    tally["refunds"] = None
                elif tally["refunds"] is not None:
                    tally["refunds"] += totals["refunds"]
            rows.append({
                "account": account["_id"], "name": name, "source": source, "currency": code,
                "balance": balance, "basis": basis, "observed": observed, "coverage": coverage,
                "intervals": intervals,
                "synced": account.get("lastSuccessfulSync"), "known": known,
                **totals,
            })
    if not rows:
        warnings.append("No active financial accounts")
    return {"balances": balances, "flows": flows, "sales": sales, "warnings": warnings,
            "rows": rows, "disbursements": disbursements}


def summary(store, start: date, end: date) -> dict:
    """Slack reports the latest available balances alongside period activity."""
    result = financials(store, start, end, latest=True)
    return {key: result[key] for key in ("balances", "flows", "sales", "warnings")}
