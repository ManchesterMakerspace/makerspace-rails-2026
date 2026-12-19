"""Eventbrite v3 organization orders. Purchase dates control gross sales."""
import re
from datetime import datetime

from .common import (
    EASTERN,
    Page,
    ProviderError,
    bounds,
    choose,
    credentials_for,
    iso_day,
    money,
    request_json,
    stamp,
)


def _pages(credentials, throttle, path, resource, **params):
    token = credentials["token"]
    url = "https://www.eventbriteapi.com/v3/" + path
    seen = set()
    while True:
        result = throttle.call("eventbrite", token, lambda: request_json(
            "eventbrite", "GET", url, params=params.copy(), headers={"Authorization": f"Bearer {token}"}))
        yield result[resource]
        pagination = result["pagination"]
        if pagination["has_more_items"] is False:
            break
        continuation = pagination.get("continuation")
        if continuation:
            if continuation in seen:
                raise ProviderError("eventbrite", "INVALID_PAGINATION")
            seen.add(continuation)
            params["continuation"] = continuation
        elif "continuation" not in params and pagination.get("page_number") == params.get("page", 1):
            params["page"] = pagination["page_number"] + 1
        else:
            raise ProviderError("eventbrite", "INVALID_PAGINATION")


def configure(environment, credentials, throttle):
    credentials = credentials_for(credentials, ("token", "Eventbrite private OAuth token"))
    rows = [row for page in _pages(credentials, throttle, "users/me/organizations/", "organizations")
            for row in page]
    if not rows:
        raise ProviderError("eventbrite", "NO_ACCOUNTS")
    index = choose("Eventbrite organization", [r["name"] for r in rows])
    return credentials, str(rows[index]["id"])


def validate(account, credentials, throttle):
    today = datetime.now(EASTERN).date()
    next(fetch(account, credentials, today, today, None, throttle))


def _amount(cost):
    if cost.get("major_value") is not None:
        return money(cost["major_value"])
    code = cost["currency"]
    exponent = 2
    if code in {"BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW", "PYG", "RWF",
                "UGX", "UYI", "VND", "VUV", "XAF", "XOF", "XPF"}:
        exponent = 0
    elif code in {"BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"}:
        exponent = 3
    elif code in {"CLF", "UYW"}:
        exponent = 4
    return money(cost["value"]).scaleb(-exponent)


def _order(row):
    costs = row["costs"]
    gross = _amount(costs["gross"])
    currency = costs["gross"]["currency"]
    day = iso_day(row["created"])
    status = {"placed": "posted", "completed": "posted", "refunded": "refunded",
              "cancelled": "voided", "canceled": "voided", "abandoned": "voided"}
    tx = {
        "_id": str(row["id"]), "providerId": str(row["id"]), "activityDate": day,
        "transactionDate": day, "amount": gross, "gross": gross, "currency": currency,
        "kind": "sale", "status": status.get(row["status"].lower(), "pending"),
        "description": "Eventbrite order", "providerStatus": row["status"],
        "payerName": row.get("name") or "", "payerEmail": row.get("email") or "",
    }
    if row.get("event_id"):
        tx["eventId"] = str(row["event_id"])
    if costs.get("eventbrite_fee") and costs.get("payment_fee"):
        fees = [costs["eventbrite_fee"], costs["payment_fee"]]
        if any(cost["currency"] != currency for cost in fees):
            raise ProviderError("eventbrite", "CURRENCY_MISMATCH")
        tx["fee"] = -sum(_amount(cost) for cost in fees)
        tx["net"] = gross + tx["fee"]
    return tx


def fetch(account, credentials, start, end, cursor, throttle):
    org = account["providerAccountId"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", org):
        raise ProviderError("eventbrite", "INVALID_ORGANIZATION")
    # changed_since is only a retrieval optimization. Never book an old purchase
    # as revenue on the date of a later edit or refund.
    params = {"changed_since": stamp(bounds(start, end)[0])} if start.year > 1998 else {}
    for rows in _pages(credentials, throttle, f"organizations/{org}/orders/", "orders", **params):
        page = Page()
        for row in rows:
            if row.get("organization_id") and str(row["organization_id"]) != org:
                raise ProviderError("eventbrite", "ACCOUNT_MISMATCH")
            if cursor == "incremental" or start.isoformat() <= iso_day(row["created"]) <= end.isoformat():
                page.transactions.append(_order(row))
        yield page
