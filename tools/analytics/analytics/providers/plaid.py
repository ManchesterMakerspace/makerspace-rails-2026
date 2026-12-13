"""Plaid Hosted Link and account-scoped Transactions Sync."""
import os
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from plaid import Plaid, PlaidEnvironment
from plaid.core.api_error import ApiError

from .common import Page, ProviderError, api_error, choose, credentials_for, money


@contextmanager
def _client(environment, credentials, throttle):
    with httpx.Client(timeout=45) as http:
        sdk = Plaid(environment={"sandbox": PlaidEnvironment.SANDBOX,
                                 "production": PlaidEnvironment.PRODUCTION}[environment],
                    client_id=credentials["clientId"], secret=credentials["secret"],
                    httpx_client=http, max_retries=0)

        def call(method, *, realtime=False, **kwargs):
            def send():
                try:
                    result = method(**kwargs)
                    return result.response.json(parse_float=Decimal)
                except ApiError as exc:
                    body = exc.body.dict() if hasattr(exc.body, "dict") else exc.body
                    raise api_error("plaid", exc.status_code, body, exc.headers) from None
                except httpx.TransportError:
                    raise ProviderError("plaid", "TRANSPORT_ERROR", retryable=True) from None
            return throttle.call("plaid", credentials["clientId"], send,
                                 balance_token=kwargs["access_token"] if realtime else None)
        yield sdk, call


def _link(sdk, call, profile, existing=None):
    # Update mode repairs the original Item without exchanging a second token
    # or invalidating its per-account history.
    options = ({"access_token": existing["accessToken"]} if existing else
               {"products": ["transactions"], "transactions": {"days_requested": 730}})
    result = call(sdk.link.with_raw_response.create_token, client_name="Makerspace Analytics",
                  language="en", country_codes=["US"], user={"client_user_id": profile["userId"]},
                  hosted_link={}, **options)
    url = result["hosted_link_url"]
    parsed = urlsplit(url)
    if not url.isprintable() or parsed.scheme != "https" or not (parsed.hostname or "").endswith(".plaid.com"):
        raise ProviderError("plaid", "INVALID_HOSTED_LINK")
    print("Open this private Plaid URL in your browser. Do not share it.\n" + url)
    while True:
        if input("Press Enter after completing Plaid Link, or q to cancel: ").lower() == "q":
            raise ProviderError("plaid", "LINK_CANCELLED")
        if existing:
            # Updated credentials are verified against the existing account
            # below. There is no public_token to exchange for this flow.
            return
        state = call(sdk.link.with_raw_response.get_token, link_token=result["link_token"])
        for session in reversed(state.get("link_sessions") or []):
            added = (session.get("results") or {}).get("item_add_results") or []
            linked = added[0] if added else session.get("on_success")
            if linked and linked.get("public_token"):
                institution = (linked.get("institution") or {}).get("name")
                return linked["public_token"], institution
        if state.get("expiration") and datetime.fromisoformat(state["expiration"]) < datetime.now(UTC):
            raise ProviderError("plaid", "LINK_EXPIRED")
        print("Plaid has not returned a completed session yet.")


def configure(environment, credentials, throttle):
    profile = credentials_for(credentials, ("clientId", "Plaid client ID"), ("secret", "Plaid secret"))
    profile.setdefault("userId", str(uuid4()))
    items = profile["items"] = [dict(row) for row in profile.get("items", [])]
    labels = [item["name"] for item in items] + ["Connect a bank using Hosted Link"]
    if environment == "sandbox":
        labels.append("Create a simulated Sandbox bank")
    update_start = len(labels)
    labels.extend(f"Renew authorization for {item['name']}" for item in items)
    with _client(environment, profile, throttle) as (sdk, call):
        choice = choose("Plaid connection", labels)
        if choice < len(items):
            item = items[choice]
        elif choice >= update_start:
            item = items[choice - update_start]
            _link(sdk, call, profile, existing=item)
        else:
            if choice == len(items):
                token, name = _link(sdk, call, profile)
            else:
                token = call(sdk.sandbox.with_raw_response.create_public_token,
                             institution_id="ins_109508", initial_products=["transactions"],
                             options={"transactions": {"days_requested": 730}})["public_token"]
                name = "Sandbox bank"
            result = call(sdk.item.with_raw_response.exchange_public_token, public_token=token)
            item = {"itemId": result["item_id"], "accessToken": result["access_token"],
                    "name": name or f"Bank {len(items) + 1}", "accountIds": []}
            items.append(item)
        rows = call(sdk.accounts.with_raw_response.get, access_token=item["accessToken"])["accounts"]
        rows = [row for row in rows if row["type"] == "depository"]
        if not rows:
            raise ProviderError("plaid", "NO_ACCOUNTS")
        index = choose("Bank account", [f"{row['name']} ({row.get('subtype')}, •••• {row.get('mask') or '?'})"
                                        for row in rows])
        selected = rows[index]["account_id"]
        item["accountIds"] = sorted(set(item["accountIds"]) | {selected})
    return profile, selected


def _token(account, credentials):
    matching = [row["accessToken"] for row in credentials["items"]
                if account["providerAccountId"] in row["accountIds"]]
    if len(matching) != 1:
        raise ProviderError("plaid", "ACCOUNT_NOT_FOUND")
    return matching[0]


def _currency(data):
    code = data.get("iso_currency_code") or data.get("unofficial_currency_code")
    if not code:
        raise ProviderError("plaid", "CURRENCY_UNAVAILABLE")
    return code


def _balance(sdk, call, token, selected):
    realtime = os.environ.get("PLAID_REALTIME_BALANCE", "false").lower() == "true"
    api = sdk.accounts.with_raw_response
    result = call(api.get_balance if realtime else api.get, realtime=realtime,
                  access_token=token, options={"account_ids": [selected]})
    rows = [row for row in result["accounts"] if row["account_id"] == selected]
    if len(rows) != 1:
        raise ProviderError("plaid", "ACCOUNT_NOT_FOUND")
    data = rows[0]["balances"]
    timestamp = data.get("last_updated_datetime")
    point = {"observedAt": datetime.fromisoformat(timestamp) if timestamp else datetime.now(UTC),
             "realtime": realtime}
    for key in ("current", "available"):
        if data.get(key) is not None:
            point[key] = money(data[key])
    return {_currency(data): point}


def validate(account, credentials, throttle):
    with _client(account["environment"], credentials, throttle) as (sdk, call):
        _balance(sdk, call, _token(account, credentials), account["providerAccountId"])


def _transaction(row):
    amount = -money(row["amount"])  # Positive Plaid bank amounts are debits.
    category = row.get("personal_finance_category") or {}
    primary = category.get("primary") or ""
    merchant = row.get("merchant_name") or ""
    counterparties = row.get("counterparties") or []
    counterpart = next((c["name"] for c in counterparties if c.get("name")), "")
    kind = "income" if amount >= 0 else "payment"
    if primary in {"TRANSFER_IN", "TRANSFER_OUT"}:
        kind = "transfer"
    elif primary == "BANK_FEES":
        kind = "fee"
    tx = {
        "_id": row["transaction_id"], "providerId": row["transaction_id"],
        "activityDate": row["date"], "transactionDate": row.get("authorized_date") or row["date"],
        "amount": amount, "currency": _currency(row), "kind": kind,
        "status": "pending" if row["pending"] else "posted", "merchant": merchant,
        "payee": merchant or counterpart or row.get("name") or "",
        "category": category.get("detailed") or primary, "description": row.get("name") or merchant,
    }
    if not row["pending"]:
        tx["postedDate"] = row["date"]
    if (row.get("payment_meta") or {}).get("reference_number"):
        tx["reference"] = row["payment_meta"]["reference_number"]
    return tx


def _changes(sdk, call, token, selected, cursor, start, end):
    # Stage the whole update before exposing any page. A mutation invalidates
    # the entire pagination sequence, including pages previously retrieved.
    pages = []
    current = cursor or ""
    seen = {current}
    while True:
        result = call(sdk.transactions.with_raw_response.sync, access_token=token,
                      options={"account_id": selected}, cursor=current, count=500)
        page = Page()
        for group in ("added", "modified", "removed"):
            for row in result[group]:
                if row["account_id"] != selected:
                    raise ProviderError("plaid", "ACCOUNT_MISMATCH")
                if group == "removed":
                    page.removed.append(row["transaction_id"])
                elif cursor or start.isoformat() <= row["date"] <= end.isoformat():
                    # A correction can predate the usual incremental overlap.
                    page.transactions.append(_transaction(row))
        pages.append(page)
        current = result["next_cursor"]
        if result["has_more"] is False:
            if not current or result.get("transactions_update_status") in ("NOT_READY", "INITIAL_UPDATE_COMPLETE"):
                raise ProviderError("plaid", "HISTORY_NOT_READY", retryable=True)
            page.cursor = current
            return pages
        if not current or current in seen:
            raise ProviderError("plaid", "INVALID_PAGINATION")
        seen.add(current)


def fetch(account, credentials, start, end, cursor, throttle):
    token = _token(account, credentials)
    selected = account["providerAccountId"]
    with _client(account["environment"], credentials, throttle) as (sdk, call):
        for attempt in range(3):
            try:
                pages = _changes(sdk, call, token, selected, cursor, start, end)
                break
            except ProviderError as error:
                if error.code != "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION":
                    raise
                if attempt == 2:
                    raise ProviderError("plaid", "PAGINATION_CHANGED", retryable=True) from None
        pages[-1].balances = _balance(sdk, call, token, selected)
        yield from pages
