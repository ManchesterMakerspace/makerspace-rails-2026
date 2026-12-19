"""Read-only Braintree GraphQL payments, including refunds and settlement events."""
from datetime import datetime

from .common import (
    EASTERN,
    Page,
    ProviderError,
    api_error,
    bounds,
    choose,
    credentials_for,
    iso_day,
    money,
    request_json,
    stamp,
)

_ENDPOINTS = {"sandbox": "https://payments.sandbox.braintree-api.com/graphql",
              "production": "https://payments.braintree-api.com/graphql"}
_ACCOUNTS = """
query Accounts($after: String) {
  viewer { merchant { merchantAccounts(first: 50, after: $after) {
    edges { node { id currencyCode } }
    pageInfo { hasNextPage endCursor }
  } } }
}
"""
_PAYMENTS = """
query Payments($filter: PaymentSearchInput!, $after: String) {
  payments(input: $filter, first: 50, after: $after) {
    edges { node {
      __typename id legacyId merchantAccountId createdAt status
      amount { value currencyCode }
      statusHistory { status timestamp }
      ... on Transaction { customer { firstName lastName email } }
      ... on Refund { customer { firstName lastName email } refundedTransaction { id } }
      #DISBURSEMENT
    } }
    pageInfo { hasNextPage endCursor }
  }
}
"""
_DETAILS = "disbursementDetails { date amount { value currencyCode } fundsHeld }"
_WITH_DETAILS = _PAYMENTS.replace("#DISBURSEMENT",
                                  f"... on Transaction {{ {_DETAILS} }} ... on Refund {{ {_DETAILS} }}")


def _pages(environment, credentials, throttle, query, **variables):
    def request():
        nonlocal query
        body = request_json("braintree", "POST", _ENDPOINTS[environment],
                            auth=(credentials["publicKey"], credentials["privateKey"]),
                            headers={"Braintree-Version": "2025-01-01"},
                            json={"query": query, "variables": variables})
        if body.get("errors"):  # An HTTP 200 can also contain partial results.
            error = api_error("braintree", 200, body)
            if query == _WITH_DETAILS and not error.retryable and any(
                "disbursementDetails" in (item.get("path") or [])
                or "disbursementDetails" in (item.get("message") or "")
                for item in body["errors"]
            ):
                # Ineligible accounts can omit this field, return null, or lack
                # permission. Never ingest a partial response.
                query = _PAYMENTS
                return None
            raise error
        data = body["data"]
        return data["viewer"]["merchant"]["merchantAccounts"] if query == _ACCOUNTS else data["payments"]

    seen = set()
    while True:
        page = throttle.call("braintree", credentials["publicKey"], request)
        if page is None and query == _PAYMENTS:
            # Retry once without optional fields for this account.
            page = throttle.call("braintree", credentials["publicKey"], request)
        yield [edge["node"] for edge in page["edges"]]
        info = page["pageInfo"]
        if info["hasNextPage"] is False:
            break
        cursor = info["endCursor"]
        if not cursor or cursor in seen:
            raise ProviderError("braintree", "INVALID_PAGINATION")
        seen.add(cursor)
        variables["after"] = cursor


def accounts(environment, credentials, throttle):
    return [node for page in _pages(environment, credentials, throttle, _ACCOUNTS) for node in page]


def configure(environment, credentials, throttle):
    updated = credentials_for(credentials, ("publicKey", "Braintree public key"),
                              ("privateKey", "Braintree private key"))
    choices = accounts(environment, updated, throttle)
    if not choices:
        raise ProviderError("braintree", "NO_ACCOUNTS")
    number = choose("Merchant account", [f"{row['id']} ({row['currencyCode']})" for row in choices])
    return updated, choices[number]["id"]


def validate(account, credentials, throttle):
    selected = account["providerAccountId"]
    if not any(row["id"] == selected for row in accounts(account["environment"], credentials, throttle)):
        raise ProviderError("braintree", "ACCOUNT_NOT_FOUND")
    today = datetime.now(EASTERN).date()
    next(fetch(account, credentials, today, today, None, throttle))


def _payment(row):
    sale = row["__typename"] == "Transaction"
    if not sale and row["__typename"] != "Refund":
        raise ProviderError("braintree", "INVALID_PAYMENT_TYPE")
    amount = abs(money(row["amount"]["value"])) * (1 if sale else -1)
    created = iso_day(row["createdAt"])
    settled = next((iso_day(e["timestamp"]) for e in row["statusHistory"]
                    if e["status"] == "SETTLED"), None)
    if row["status"] == "SETTLED" and not settled:
        raise ProviderError("braintree", "MISSING_SETTLEMENT")
    status = {"SETTLED": "settled", "VOIDED": "voided", "SETTLEMENT_CONFIRMED": "parent",
              "FAILED": "failed", "GATEWAY_REJECTED": "failed", "PROCESSOR_DECLINED": "failed",
              "SETTLEMENT_DECLINED": "failed", "AUTHORIZATION_EXPIRED": "failed"}
    payer = row.get("customer") or {}
    tx = {
        "_id": row["id"], "providerId": row["id"], "legacyId": row["legacyId"],
        "transactionDate": created, "activityDate": settled or created,
        "amount": amount, "gross": amount, "currency": row["amount"]["currencyCode"],
        "kind": "sale" if sale else "refund", "status": status.get(row["status"], "pending"),
        "providerStatus": row["status"], "description": "Braintree sale" if sale else "Braintree refund",
        "payerName": " ".join(filter(None, (payer.get("firstName"), payer.get("lastName")))),
        "payerEmail": payer.get("email") or "",
    }
    if settled:
        tx["settledDate"] = settled
    if row.get("refundedTransaction"):
        tx["originalId"] = row["refundedTransaction"]["id"]
    details = row.get("disbursementDetails") or {}
    if details.get("date"):
        tx["disbursementDate"] = details["date"]
    if details.get("amount"):
        tx["disbursementAmount"] = abs(money(details["amount"]["value"])) * (1 if sale else -1)
        tx["disbursementCurrency"] = details["amount"]["currencyCode"]
    if details.get("fundsHeld") is not None:
        tx["fundsHeld"] = details["fundsHeld"]
    return tx


def fetch(account, credentials, start, end, cursor, throttle):
    lower, upper = bounds(start, end)
    window = {"greaterThanOrEqualTo": stamp(lower), "lessThanOrEqualTo": stamp(upper)}
    selected = account["providerAccountId"]
    # A sale created before this window may settle during it. Query both groups.
    # For settlements already returned by the first pass, emit only the creation pass.
    for by_settlement in (False, True):
        query = {"statusTransition": {"settledAt": window}} if by_settlement else {"createdAt": window}
        query["merchantAccountId"] = {"in": [selected]}
        for rows in _pages(account["environment"], credentials, throttle, _WITH_DETAILS, filter=query):
            page = Page()
            for row in rows:
                if row["merchantAccountId"] != selected:
                    raise ProviderError("braintree", "ACCOUNT_MISMATCH")
                tx = _payment(row)
                created_here = start.isoformat() <= tx["transactionDate"] <= end.isoformat()
                if by_settlement == created_here:
                    continue
                if start.isoformat() <= tx["activityDate"] <= end.isoformat():
                    page.transactions.append(tx)
            yield page
