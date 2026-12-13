"""PayPal's official Python Server SDK and Transaction Search API v1."""
import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import requests
from paypalserversdk.configuration import Environment
from paypalserversdk.http.auth.o_auth_2 import ClientCredentialsAuthCredentials
from paypalserversdk.paypal_serversdk_client import PaypalServersdkClient

from .common import (
    EASTERN,
    Page,
    ProviderError,
    api_error,
    bounds,
    credentials_for,
    iso_day,
    money,
    stamp,
)


class _Session(requests.Session):
    """Catch OAuth errors and Retry-After before the SDK can consume either."""

    def __init__(self, client_id, throttle):
        super().__init__()
        self.identity = client_id
        self.throttle = throttle

    def request(self, method, url, **kwargs):
        def send():
            response = super(_Session, self).request(method, url, allow_redirects=False, **kwargs)
            if response.status_code != 200:
                raise api_error("paypal", response.status_code, response.content, response.headers)
            return response
        return self.throttle.call("paypal", self.identity, send)


@contextmanager
def _client(environment, credentials, throttle):
    with _Session(credentials["clientId"], throttle) as session:
        sdk = PaypalServersdkClient(
            environment={"sandbox": Environment.SANDBOX, "production": Environment.PRODUCTION}[environment],
            client_credentials_auth_credentials=ClientCredentialsAuthCredentials(
                credentials["clientId"], credentials["secret"]),
            http_client_instance=session, max_retries=0, timeout=45,
        )
        yield sdk.transaction_search


def _balances(client):
    body = json.loads(client.search_balances({}).text, parse_float=Decimal)
    observed = datetime.fromisoformat(body.get("last_refresh_time") or body["as_of_time"])
    result = {}
    for row in body["balances"]:
        currency = row["currency"]
        point = {"observedAt": observed}
        for name, field in (("current", "total_balance"), ("available", "available_balance"),
                            ("withheld", "withheld_balance")):
            if row.get(field):
                if row[field]["currency_code"] != currency:
                    raise ProviderError("paypal", "CURRENCY_MISMATCH")
                point[name] = money(row[field]["value"])
        result[currency] = point
    return body["account_id"], result


def configure(environment, credentials, throttle):
    credentials = credentials_for(credentials, ("clientId", "PayPal client ID"),
                                  ("secret", "PayPal client secret"))
    with _client(environment, credentials, throttle) as client:
        account_id, _ = _balances(client)
    return credentials, account_id


def validate(account, credentials, throttle):
    today = datetime.now(EASTERN).date()
    next(fetch(account, credentials, today - timedelta(days=1), today, None, throttle))


def _limit():
    now = datetime.now(UTC)
    try:
        return now.replace(year=now.year - 3)
    except ValueError:  # Feb 29
        return now.replace(year=now.year - 3, day=28)


def earliest():
    return _limit().astimezone(EASTERN).date()


def _kind(code, amount):
    if code == "T1107":
        return "refund"
    if code.startswith("T01") or code in {"T1108", "T1109"}:
        return "fee"
    if code.startswith(("T02", "T03", "T04")):
        return "transfer"
    if code.startswith("T11"):
        return "reversal"
    return "sale" if amount >= 0 else "payment"


def _transaction(row):
    tx = row["transaction_info"]
    raw = tx["transaction_amount"]
    currency = raw["currency_code"]
    gross = money(raw["value"])
    fee_info = tx.get("fee_amount") or {}
    if fee_info.get("currency_code", currency) != currency:
        raise ProviderError("paypal", "CURRENCY_MISMATCH")
    fee = money(fee_info.get("value", "0"))
    event = tx["transaction_event_code"]
    instant = datetime.fromisoformat(tx["transaction_initiation_date"])
    day = iso_day(instant)
    # Transaction IDs repeat in PayPal reporting. Keep the native ID alongside
    # a stable event identity that survives later changes to fees or status.
    identity = [tx["transaction_id"], event, currency, instant.astimezone(UTC).isoformat(),
                tx.get("paypal_reference_id") or ""]
    payer = row.get("payer_info") or {}
    name = payer.get("payer_name") or {}
    full = name.get("full_name") or name.get("alternate_full_name") or " ".join(
        filter(None, (name.get("given_name"), name.get("surname"))))
    kind = _kind(event, gross)
    result = {
        "_id": json.dumps(identity, separators=(",", ":")), "providerId": tx["transaction_id"],
        "activityDate": day, "transactionDate": day, "currency": currency,
        "gross": gross, "fee": fee, "net": gross + fee, "amount": gross + fee,
        "kind": kind, "category": event, "description": f"PayPal {kind} ({event})",
        "status": {"S": "posted", "P": "pending", "V": "reversed", "D": "failed"}[tx["transaction_status"]],
        "payerName": full, "payerEmail": payer.get("email_address") or "",
    }
    if result["status"] == "posted":
        result["postedDate"] = day
    if tx.get("paypal_reference_id"):
        result["originalId"] = tx["paypal_reference_id"]
    if tx.get("bank_reference_id"):
        result["reference"] = tx["bank_reference_id"]
    for field, key in (("transaction_subject", "subject"), ("transaction_note", "memo"),
                       ("invoice_id", "invoiceId")):
        if isinstance(tx.get(field), str) and tx[field]:
            result[key] = tx[field]
    return result


def _pages(client, start, stop):
    page = 1
    while True:
        try:
            response = client.search_transactions({
                "start_date": stamp(start), "end_date": stamp(stop), "page": page, "page_size": 500,
                "fields": "transaction_info,payer_info", "balance_affecting_records_only": "Y",
            })
        except ProviderError as error:
            if error.code != "RESULTSET_TOO_LARGE" or page > 1 or stop - start < timedelta(seconds=2):
                raise
            split = start + timedelta(seconds=int((stop - start).total_seconds()) // 2)
            yield from _pages(client, start, split)
            yield from _pages(client, split, stop)
            return
        result = json.loads(response.text, parse_float=Decimal)
        if int(result.get("page", page)) != page:
            raise ProviderError("paypal", "INVALID_PAGINATION")
        output = Page()
        for row in result.get("transaction_details") or []:
            instant = datetime.fromisoformat(row["transaction_info"]["transaction_initiation_date"])
            if start <= instant < stop:
                output.transactions.append(_transaction(row))
        yield output
        if page >= int(result["total_pages"]):
            break
        page += 1


def fetch(account, credentials, start, end, cursor, throttle):
    lower, upper = bounds(start, end)
    lower = max(lower, _limit().replace(microsecond=0) + timedelta(seconds=1))
    upper = min(upper, datetime.now(UTC).replace(microsecond=0))
    if lower >= upper:
        raise ProviderError("paypal", "DATE_OUT_OF_RANGE")
    with _client(account["environment"], credentials, throttle) as client:
        account_id, balances = _balances(client)
        if account_id != account["providerAccountId"]:
            raise ProviderError("paypal", "ACCOUNT_MISMATCH")
        while lower < upper:
            # A 31-day calendar range may exceed 31 * 24 hours at DST fall-back.
            stop = min(lower + timedelta(days=31), upper)
            for page in _pages(client, lower, stop):
                page.balances, balances = balances, {}
                yield page
            lower = stop
