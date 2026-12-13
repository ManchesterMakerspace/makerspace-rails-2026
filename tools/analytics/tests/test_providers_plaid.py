"""Exercise the installed plaid-python SDK, replacing only its HTTP transport."""
import json
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import httpx
import mongomock
import pytest

from analytics.providers import (
    ProviderError,
    Throttle,
    common,
    configure,
    fetch,
    validate,
)

ACCOUNT = {"type": "plaid", "environment": "sandbox", "providerAccountId": "CaseSensitive"}
PROFILE = {"clientId": "id", "secret": "redact", "items": [
    {"itemId": "item", "accessToken": "private", "name": "Sample", "accountIds": ["CaseSensitive"]}]}
DAY = date(2025, 8, 1)
BALANCE = {
    "accounts": [{"account_id": "CaseSensitive", "type": "depository", "subtype": "checking",
                  "name": "Test account", "mask": "2222",
                  "balances": {"iso_currency_code": "USD", "current": 87.39, "available": None}}],
    "item": {"item_id": "item"}, "request_id": "test",
}
ENTRY = {"account_id": "CaseSensitive", "transaction_id": "T1", "date": DAY.isoformat(),
         "merchant_name": "Test Store", "pending": False, "amount": 12.61, "iso_currency_code": "USD"}


def changes(cursor, more=False, **data):
    return dict({"transactions_update_status": "HISTORICAL_UPDATE_COMPLETE", "accounts": [],
                 "next_cursor": cursor, "has_more": more, "added": [], "modified": [], "removed": [],
                 "request_id": "test"}, **data)


@pytest.fixture
def mock(monkeypatch):
    calls = []
    responses = []
    clock = SimpleNamespace(now=1800000000.0)
    monkeypatch.setattr(common, "time", SimpleNamespace(
        time=lambda: clock.now, sleep=lambda seconds: setattr(clock, "now", clock.now + seconds)))
    monkeypatch.delenv("PLAID_REALTIME_BALANCE", raising=False)
    client = httpx.Client

    def respond(req):
        assert req.url.host == "sandbox.plaid.com"
        calls.append((req.url.path, json.loads(req.content), clock.now))
        response = responses.pop(0)
        return response if isinstance(response, httpx.Response) else httpx.Response(200, json=response)

    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(respond), **kw))
    return SimpleNamespace(throttle=Throttle(mongomock.MongoClient().analytics.cooldowns),
                           responses=responses, calls=calls)


def test_plaid_mutation_replays_whole_sequence_then_checkpoints_once(mock):
    mock.responses.extend([
        changes("discard-after-mutation", True, added=[dict(ENTRY, transaction_id="obsolete")]),
        httpx.Response(400, json={"error_code": "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION",
                                  "error_type": "INVALID_REQUEST", "error_message": "private"}),
        changes("page1", True, added=[ENTRY]),
        changes("page2", modified=[dict(ENTRY, transaction_id="t1", amount=-3.2, date="2024-12-31")],
                removed=[{"account_id": "CaseSensitive", "transaction_id": "old-pending"}]),
        BALANCE,
    ])
    pages = list(fetch(ACCOUNT, PROFILE, DAY, DAY, "stored", mock.throttle))
    assert [req[1]["cursor"] for req in mock.calls[:-1]] == ["stored", "discard-after-mutation", "stored", "page1"]
    assert mock.calls[0][1]["options"] == {"account_id": "CaseSensitive"}
    assert pages[0].cursor is None and pages[1].cursor == "page2"
    assert pages[0].transactions[0]["amount"] == Decimal("-12.61")
    assert pages[0].transactions[0]["payee"] == "Test Store"
    assert pages[1].transactions[0]["amount"] == Decimal("3.2")
    assert pages[1].removed == ["old-pending"]
    assert pages[1].balances["USD"]["current"] == Decimal("87.39")
    assert "available" not in pages[1].balances["USD"]


def test_plaid_429_and_pending_history(mock, caplog):
    mock.responses.extend([
        httpx.Response(429, headers={"Retry-After": "19"}, json={"error_code": "RATE_LIMIT_EXCEEDED",
                      "error_message": "private personal@example.test", "error_type": "RATE_LIMIT_ERROR"}),
        changes("", transactions_update_status="NOT_READY"),
    ])
    with pytest.raises(ProviderError, match="HISTORY_NOT_READY") as exc:
        list(fetch(ACCOUNT, PROFILE, DAY, DAY, None, mock.throttle))
    assert exc.value.retryable
    assert mock.calls[1][2] - mock.calls[0][2] >= 19
    assert "private" not in caplog.text and "personal@" not in caplog.text


def test_plaid_realtime_balance_budget(mock, monkeypatch):
    monkeypatch.setenv("PLAID_REALTIME_BALANCE", "true")
    mock.responses.extend([BALANCE] * 6)
    for _ in range(6):
        validate(ACCOUNT, PROFILE, mock.throttle)
    assert all(path == "/accounts/balance/get" for path, _, _ in mock.calls)
    assert mock.calls[-1][2] - mock.calls[0][2] >= 60
    assert "private" not in str(list(mock.throttle.collection.find()))


def test_hosted_link_and_reuse_same_item(mock, monkeypatch, caplog):
    mock.responses.extend([
        {"hosted_link_url": "https://secure.plaid.com/hl/example", "link_token": "local"},
        {"link_sessions": [{"results": {"item_add_results": [
            {"public_token": "private", "institution": {"name": "Test"}}]}}]},
        {"item_id": "item", "access_token": "new-access"},
        BALANCE, BALANCE,
    ])
    answers = iter(["1", "", "1", "1", "1"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    data, selected = configure("plaid", "sandbox", {"clientId": "id", "secret": "fake"}, mock.throttle)
    assert selected == "CaseSensitive"
    assert mock.calls[0][1]["hosted_link"] == {}
    assert mock.calls[0][1]["transactions"]["days_requested"] == 730
    data2, selected2 = configure("plaid", "sandbox", data, mock.throttle)
    assert selected == selected2 and data == data2
    assert len(mock.calls) == 5
    assert "new-access" not in caplog.text and "private" not in caplog.text


def test_sandbox_item_creation_and_wrong_account_refused(mock, monkeypatch):
    answers = iter(["2", "1"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    mock.responses.extend([
        {"public_token": "local"}, {"item_id": "item", "access_token": "sample"}, BALANCE,
        changes("finished", added=[dict(ENTRY, account_id="other")]),
    ])
    data, _ = configure("plaid", "sandbox", {"clientId": "id", "secret": "fake"}, mock.throttle)
    assert mock.calls[0][0] == "/sandbox/public_token/create"
    with pytest.raises(ProviderError, match="ACCOUNT_MISMATCH"):
        list(fetch(ACCOUNT, data, DAY, DAY, None, mock.throttle))


def test_renew_authorization_preserves_item_and_omits_new_products(mock, monkeypatch):
    answers = iter(["4", "", "1"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    mock.responses.extend([{"hosted_link_url": "https://secure.plaid.com/hl/renew"}, BALANCE])
    data, selected = configure("plaid", "sandbox", PROFILE, mock.throttle)
    assert data["items"] == PROFILE["items"] and selected == "CaseSensitive"
    assert mock.calls[0][1]["access_token"] == "private"
    assert "products" not in mock.calls[0][1]
    assert [call[0] for call in mock.calls] == ["/link/token/create", "/accounts/get"]
