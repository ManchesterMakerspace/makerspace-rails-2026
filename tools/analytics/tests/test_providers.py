"""Read-only contract tests. Exercise the real SDKs at mocked HTTP boundaries."""
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from email.utils import format_datetime
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import mongomock
import pytest
import requests

from analytics.providers import (
    ProviderError,
    Throttle,
    braintree,
    common,
    configure,
    earliest,
    fetch,
    paypal,
    validate,
)


def account(kind, identifier="acct"):
    return {"environment": "production" if kind == "eventbrite" else "sandbox",
            "type": kind, "providerAccountId": identifier}


@pytest.fixture
def throttle(monkeypatch):
    clock = SimpleNamespace(now=1800000000.0)
    monkeypatch.setattr(common, "time", SimpleNamespace(
        time=lambda: clock.now, sleep=lambda seconds: setattr(clock, "now", clock.now + seconds)))
    return Throttle(mongomock.MongoClient().analytics.cooldowns)


@pytest.fixture
def request_queue(monkeypatch):
    calls = []
    responses = []

    def send(self, request, **kwargs):
        calls.append(request)
        status, data, headers = responses.pop(0)
        result = requests.Response()
        result._content = json.dumps(data).encode()
        result.status_code = status
        result.headers.update(headers)
        result.request = request
        result.url = request.url
        return result

    monkeypatch.setattr(requests.Session, "send", send)

    def queue(data, status=200, **headers):
        responses.append((status, data, headers))
    return queue, calls


@pytest.mark.parametrize("as_date", [False, True])
def test_throttle_global_cooldown_restart_and_redaction(as_date, throttle, caplog):
    start = common.time.time()
    times = []

    def limited():
        times.append(common.time.time())
        delay = format_datetime(datetime.fromtimestamp(times[-1] + 30, UTC), usegmt=True) if as_date else "30"
        raise common.api_error("paypal", 429, {"name": "RATE_LIMIT_EXCEEDED", "error": "client secret",
                                              "message": "member@example.test", "secret": "sensitive"},
                               {"RETRY-AFTER": delay})

    with pytest.raises(ProviderError) as exc:
        throttle.call("paypal", "private_client", limited)
    assert exc.value.retryable
    assert times == [start, start + 30, start + 60, start + 90]
    # A restart still honors the last retry deadline, including the final 429.
    assert Throttle(throttle.collection).call("paypal", "private_client", common.time.time) == start + 120
    public = str(exc.value.payload) + caplog.text + str(throttle.collection.find_one())
    assert "RATE_LIMIT_EXCEEDED" in public
    assert all(value not in public for value in ("private_client", "sensitive", "member@", "client secret"))


def test_permanent_errors_do_not_retry(throttle, request_queue):
    queue, calls = request_queue
    queue({"error": "INVALID_AUTH", "request": {"token": "must-not-leak"}}, 403)
    with pytest.raises(ProviderError) as exc:
        validate(account("eventbrite"), {"token": "must-not-leak"}, throttle)
    assert len(calls) == 1 and not exc.value.retryable
    assert exc.value.payload["code"] == "INVALID_AUTH"
    assert "must-not-leak" not in repr(exc.value.payload)


def test_long_paypal_cooldown_defers_before_oauth_after_restart(throttle, request_queue):
    queue, calls = request_queue
    queue({"error": "RATE_LIMIT_EXCEEDED"}, 429, **{"Retry-After": "7200"})
    for instance in [throttle, Throttle(throttle.collection)]:
        with pytest.raises(ProviderError, match="RATE_LIMIT_DEFERRED") as exc:
            validate(account("paypal"), PAYPAL, instance)
        assert exc.value.retryable
    assert len(calls) == 1 and calls[0].url.endswith("/oauth2/token")
    assert throttle.collection.find_one()["next"] >= common.time.time() + 7200


def connection(nodes=(), cursor=None):
    return {"edges": [{"node": row} for row in nodes],
            "pageInfo": {"endCursor": cursor, "hasNextPage": bool(cursor)}}


BT = {"publicKey": "fake", "privateKey": "fake"}


def test_braintree_paginated_sales_refunds_and_prior_creation(throttle, request_queue):
    queue, calls = request_queue
    queue({"data": {"viewer": {"merchant": {"merchantAccounts": connection(
        [{"id": "acct", "currencyCode": "USD"}])}}}})
    assert braintree.accounts("sandbox", BT, throttle) == [{"id": "acct", "currencyCode": "USD"}]
    sale = {
        "__typename": "Transaction", "id": "GraphQLId", "legacyId": "legacy1",
        "merchantAccountId": "acct", "createdAt": "2024-11-02T18:00:00Z", "status": "SETTLED",
        "amount": {"currencyCode": "USD", "value": "10.01"},
        "statusHistory": [{"status": "SETTLED", "timestamp": "2024-11-04T04:59:59Z"}],
        "customer": {"firstName": "Sample", "lastName": "Person", "email": "sample@example.test"},
        "disbursementDetails": {"date": "2024-11-05", "amount": {"value": "10.01", "currencyCode": "USD"},
                                "fundsHeld": False},
    }
    refund = dict(sale, id="RefundId", legacyId="legacy2", __typename="Refund",
                  createdAt="2024-11-03T08:00:00Z", refundedTransaction={"id": "GraphQLId"})
    queue({"data": {"payments": connection([refund], "next")}})
    queue({"data": {"payments": connection([dict(refund, id="void", status="VOIDED", statusHistory=[])])}})
    queue({"data": {"payments": connection([sale, refund])}})
    tx = [row for page in fetch(account("braintree"), BT, date(2024, 11, 3), date(2024, 11, 3),
                                None, throttle) for row in page.transactions]
    assert [row["status"] for row in tx] == ["settled", "voided", "settled"]
    assert tx[0]["kind"] == "refund" and tx[0]["amount"] == Decimal("-10.01")
    assert tx[2]["_id"] == "GraphQLId" and tx[2]["legacyId"] == "legacy1"
    assert tx[2]["payerEmail"] == "sample@example.test" and tx[2]["settledDate"] == "2024-11-03"
    assert tx[2]["disbursementDate"] == "2024-11-05"
    assert tx[2]["disbursementAmount"] == Decimal("10.01")
    assert tx[0]["disbursementAmount"] == Decimal("-10.01")
    assert json.loads(calls[2].body)["variables"]["after"] == "next"
    assert json.loads(calls[-1].body)["variables"]["filter"]["statusTransition"]["settledAt"] == {
        "greaterThanOrEqualTo": "2024-11-03T04:00:00Z", "lessThanOrEqualTo": "2024-11-04T05:00:00Z"}


def test_braintree_does_not_accept_partial_graphql_data(throttle, request_queue):
    queue, calls = request_queue
    queue({"errors": [{"message": "payer@example.test", "extensions": {"errorClass": "AUTHORIZATION"}}],
           "data": {"payments": connection()}})
    with pytest.raises(ProviderError, match="AUTHORIZATION") as exc:
        next(fetch(account("braintree"), BT, date(2024, 1, 1), date(2024, 1, 2), None, throttle))
    assert "payer@" not in repr(exc.value.payload)
    assert len(calls) == 1


def test_braintree_retries_ineligible_disbursement_details_without_optional_fields(throttle, request_queue):
    queue, calls = request_queue
    queue({"errors": [{"path": ["payments", "edges", 0, "node", "disbursementDetails"]}]})
    queue({"data": {"payments": connection()}})
    first = next(fetch(account("braintree"), BT, date(2024, 1, 1), date(2024, 1, 2), None, throttle))
    assert first.transactions == []
    assert "disbursementDetails" in json.loads(calls[0].body)["query"]
    assert "disbursementDetails" not in json.loads(calls[1].body)["query"]


def test_eventbrite_order_gross_continuation_and_sandbox_guard(throttle, request_queue):
    queue, calls = request_queue
    purchase = {"id": "42", "status": "refunded", "created": "2025-03-02T04:59:59Z",
                "costs": {"gross": {"value": 1123, "currency": "USD"}}}
    queue({"orders": [purchase], "pagination": {"has_more_items": True, "continuation": "next"}})
    queue({"orders": [dict(purchase, id="43", created="2025-02-10T00:00:00Z")],
           "pagination": {"has_more_items": False}})
    day = date(2025, 3, 1)
    pages = list(fetch(account("eventbrite"), {"token": "test"}, day, day, None, throttle))
    assert pages[0].transactions[0]["gross"] == Decimal("11.23")
    assert pages[0].transactions[0]["status"] == "refunded"
    assert not pages[1].transactions
    assert "continuation=next" in calls[-1].url
    queue({"orders": [dict(purchase, id="43", created="2025-02-10T00:00:00Z")],
           "pagination": {"has_more_items": False}})
    old = next(fetch(account("eventbrite"), {"token": "test"}, day, day, "incremental", throttle))
    assert old.transactions[0]["activityDate"] == "2025-02-09"
    with pytest.raises(ProviderError, match="NO_SANDBOX"):
        configure("eventbrite", "sandbox", {}, throttle)
    assert len(calls) == 3


PAYPAL = {"clientId": "test", "secret": "test"}


def test_paypal_sdk_auth_backoff_balances_pages_and_distinct_events(throttle, request_queue, monkeypatch):
    monkeypatch.setattr(paypal, "_limit", lambda: datetime(2024, 1, 1, tzinfo=UTC))
    queue, calls = request_queue
    queue({"error": "RATE_LIMIT_EXCEEDED"}, 429, **{"Retry-After": "12"})
    queue({"access_token": "test", "expires_in": 3600, "token_type": "Bearer"})
    queue({"account_id": "acct", "as_of_time": "2025-11-04T01:00:00Z", "balances": [
        {"currency": "USD", "total_balance": {"currency_code": "USD", "value": "25.22"},
         "available_balance": {"currency_code": "USD", "value": "24.00"}}]})
    info = {"transaction_id": "native", "transaction_event_code": "T0000",
            "transaction_initiation_date": "2025-11-04T01:00:00Z", "transaction_status": "S",
            "transaction_amount": {"currency_code": "USD", "value": "10.01"},
            "fee_amount": {"currency_code": "USD", "value": "-0.34"}}
    queue({"page": 1, "total_pages": 2, "transaction_details": [
        {"transaction_info": info, "payer_info": {"payer_name": {"full_name": "Test Member"}}}]})
    queue({"page": 2, "total_pages": 2, "transaction_details": [
        {"transaction_info": dict(info, transaction_event_code="T1107")}]})
    day = date(2025, 11, 3)
    before = common.time.time()
    pages = list(fetch(account("paypal"), PAYPAL, day, day, None, throttle))
    assert pages[0].balances["USD"]["current"] == Decimal("25.22")
    assert pages[0].balances["USD"]["available"] == Decimal("24.00")
    sale, refund = [p.transactions[0] for p in pages]
    assert sale["_id"] != refund["_id"] and sale["providerId"] == refund["providerId"] == "native"
    assert sale["payerName"] == "Test Member" and sale["amount"] == Decimal("9.67")
    assert refund["kind"] == "refund"
    assert common.time.time() >= before + 12
    assert all(urlsplit(req.url).hostname == "api-m.sandbox.paypal.com" for req in calls)
    params = parse_qs(urlsplit(calls[-1].url).query)
    assert params["page"] == ["2"] and params["balance_affecting_records_only"] == ["Y"]
    assert params["start_date"] == ["2025-11-03T05:00:00Z"]


def test_paypal_history_boundary():
    assert earliest(account("paypal"), {}, None) == paypal._limit().astimezone(common.EASTERN).date()
