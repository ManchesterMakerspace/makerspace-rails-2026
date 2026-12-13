"""Offline acceptance tests. Slack Web API, Socket Mode and Atlas are local fakes."""
import json
import socketserver
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, Mock

import mongomock
import pytest
import requests

from analytics.slack import Slack, listener, publishing, rpc, views
from analytics.slack.web import SlackError, Web, retry_after

SUNDAY = date(2026, 12, 6)
WEEK = timedelta(days=7)
SATURDAY = SUNDAY + timedelta(days=6)
ACCOUNT = {"_id": "account", "name": "Operating", "status": "active", "type": "plaid"}
ROW = {"providerId": "test", "activityDate": "2026-12-01", "currency": "USD",
       "status": "posted", "amount": Decimal("-1.20"), "payee": "<!here>"}


@pytest.fixture
def bot(monkeypatch):
    for key, value in {"SLACK_ENABLED": "true", "SLACK_TEAM_ID": "T1", "SLACK_CHANNEL_ID": "C1",
                       "SLACK_ERROR_CHANNEL_ID": "C2", "SLACK_BOT_TOKEN": "test-bot"}.items():
        monkeypatch.setenv(key, value)
        monkeypatch.delenv(key + "_FILE", raising=False)
    store = Mock(db=mongomock.MongoClient().analytics)
    store.authorized.return_value = True
    store.get.return_value = ACCOUNT
    store.accounts.return_value = [ACCOUNT]
    store.add_account.return_value = "test-account"
    bot = Slack(store)
    bot.api = Mock()
    bot.api.call.return_value = {"ts": "100.23", "channel": "C1", "view": {"id": "V1"}}
    yield bot
    bot.menu_pool.shutdown()
    bot.pool.shutdown()


def fake_summary(store, start, end):
    return {"balances": {"Operating": {"USD": 1000}, "PayPal": {"USD": None}},
            "sales": {"braintree": {"USD": {"gross": 50, "refunds": 4}},
                      "eventbrite": {"USD": {"gross": 75, "refunds": None}}},
            "flows": {"Operating": {"USD": {"income": 850, "outgo": end.day}},
                      "PayPal": {"USD": {"income": 120, "outgo": 15}}},
            "warnings": []}


def test_rollover_edits_only_footer_and_creates_new_receipt_first(bot, monkeypatch):
    monkeypatch.setattr(publishing, "summary", fake_summary)
    monkeypatch.setattr(publishing, "now", lambda: datetime(2026, 12, 13, 13, tzinfo=timezone.utc))
    bot.weekly(SUNDAY, SATURDAY)
    bot.weekly(SUNDAY, SATURDAY)
    bot.api.call.assert_called_once()
    old = bot.store.db.slack_messages.find_one()
    first = old["text"]
    assert "$1,000.00" in first and "PayPal · unavailable" in first
    assert "Braintree settled gross · $50.00 · refunds $4.00" in first
    assert "Eventbrite gross sales · $75.00" in first
    assert first.endswith("This week so far · Operating +$850.00 / −$13.00 · PayPal +$120.00 / −$15.00")
    bot.nightly(SUNDAY + WEEK, SATURDAY + WEEK)
    updated = bot.api.call.call_args.kwargs
    assert updated["ts"] == "100.23" and updated["text"] == first.replace("−$13.00", "−$19.00")
    bot.api.call.return_value = {"channel": "C1", "ts": "200.34"}
    bot.weekly(SUNDAY + WEEK, SATURDAY + WEEK)
    assert [call.args[0] for call in bot.api.call.call_args_list] == [
        "chat.postMessage", "chat.update", "chat.postMessage", "chat.update"]
    assert bot.api.call.call_args.kwargs["text"] == old["base"]
    assert bot.store.db.slack_messages.find_one({"running": True})["ts"] == "200.34"


def test_failed_cleanup_retries_without_duplicate_post(bot, monkeypatch):
    monkeypatch.setattr(publishing, "summary", fake_summary)
    bot.weekly(SUNDAY, SATURDAY)
    bot.api.call.side_effect = [{"channel": "C1", "ts": "101.23"}, SlackError("error"), {}]
    with pytest.raises(SlackError):
        bot.weekly(SUNDAY + WEEK, SATURDAY + WEEK)
    bot.weekly(SUNDAY + WEEK, SATURDAY + WEEK)
    assert [c.args[0] for c in bot.api.call.call_args_list][-2:] == ["chat.update", "chat.update"]


@pytest.mark.parametrize("verified", ["1234.55", "absent"])
def test_timeout_never_blindly_reposts(bot, monkeypatch, verified):
    monkeypatch.setattr(publishing, "summary", fake_summary)
    bot.api.call.side_effect = SlackError("connection_error", ambiguous=True)
    with pytest.raises(SlackError):
        bot.weekly(SUNDAY, SATURDAY)
    with pytest.raises(RuntimeError):
        bot.weekly(SUNDAY, SATURDAY)
    bot.api.call.assert_called_once()
    bot.api.call.side_effect = None
    bot.recover(SUNDAY, verified)
    bot.weekly(SUNDAY, SATURDAY)
    assert bot.api.call.call_count == (2 if verified == "absent" else 1)


def test_alert_is_redacted_and_suppressed(bot):
    payload = {"status": 401, "error": "invalid_auth", "email": "a@example.org",
               "response": {"issue": "INVALID_AUTH", "email": "a@example.org", "name": "Private"},
               "password": "private", "nested": {"key": "danger"}}
    bot.alert("API xoxb-private", payload)
    bot.alert("API xoxb-private", payload)
    bot.api.call.assert_called_once()
    kwargs = bot.api.call.call_args.kwargs
    assert kwargs["channel"] == "C2" and kwargs["_alert"] is False
    assert "invalid_auth" in kwargs["text"] and "INVALID_AUTH" in kwargs["text"]
    assert all(word not in kwargs["text"] for word in ("private", "danger", "example.org"))


def response(status=200, headers=None, **fields):
    return Mock(status_code=status, headers=headers or {}, json=Mock(return_value=fields))


def test_web_retry_honors_delay_without_repeating_ambiguous_post():
    post = Mock(side_effect=[response(429, {"Retry-After": "64"}), response(ok=True, ts="1.2"),
                             requests.Timeout("never log xoxb-secret")])
    sleep = Mock()
    api = Web("secret", post=post, sleep=sleep, clock=lambda: 0)
    assert api.call("chat.postMessage")["ts"] == "1.2"
    sleep.assert_called_once_with(64)
    with pytest.raises(SlackError) as failure:
        api.call("chat.postMessage")
    assert failure.value.ambiguous and post.call_count == 3
    assert retry_after("invalid") == 0


def test_upload_only_signed_url_and_single_finalize(tmp_path):
    path = tmp_path / "report.pdf"
    path.write_bytes(b"test")
    post = Mock(side_effect=[response(ok=True, upload_url="https://files.slack.com/upload/v1/token", file_id="F1"),
                             response(), response(ok=True)])
    check = Mock()
    Web("secret", post=post).upload("D1", path, check)
    first, upload, finish = post.call_args_list
    assert "json" not in first.kwargs
    request = requests.Request("POST", first.args[0], data=first.kwargs["data"]).prepare()
    assert request.headers["Content-Type"] == "application/x-www-form-urlencoded"
    assert request.body == "filename=report.pdf&length=4"
    assert "headers" not in upload.kwargs and upload.kwargs["allow_redirects"] is False
    assert finish.kwargs["json"]["channel_id"] == "D1" and check.call_count == 3


def test_rate_limited_backend_survives_restart_and_does_not_resend(bot):
    calls = Mock(return_value=response(429, {"Retry-After": "1200"}))
    for _ in range(2):
        api = Web("secret", team="T1", cooldowns=bot.store.db.cooldowns, post=calls)
        with pytest.raises(SlackError, match="rate_limit_deferred"):
            api.call("chat.postMessage", channel="C1", text="sample")
    calls.assert_called_once()
    assert bot.store.db.cooldowns.find_one({"_id": "slack:T1:chat.postMessage"})


def test_search_filters_use_signed_amounts_and_unlimited_dates():
    fields, errors = views.parse("search", {"account": "x", "id": "AA", "min": "-9.42", "max": "0",
                                          "period": "custom", "start": "2025-01-01", "end": "2026-01-01"})
    assert not errors and views.filters(fields)["max"] == "0" and "all" not in fields
    assert "max" in views.parse("search", {**fields, "max": "-10.01"})[1]
    assert "min" in views.parse("search", {**fields, "min": "NaN"})[1]
    assert "end" in views.parse("report", {**fields, "format": "pdf"})[1]
    assert "end" not in views.parse("report", {**fields, "format": "pdf", "end": "2025-01-31"})[1]
    assert views.parse("export", {"account": "x", "period": "all"})[0]["all"]
    assert "notes" in views.parse("add", {"kind": "plaid", "name": "safe", "notes": "secret=invalid"})[1]


def interaction(bot, previous=None, op="open", action="", fields=None, value=None, user="U1"):
    req = dict(team="T1", user=user, op=op, trigger="trigger", action=action, fields=fields, value=value)
    if previous:
        req.update(view="V1", token=previous["private_metadata"], hash="revision")
    bot._handle(req)
    return bot.api.call.call_args.kwargs["view"]


def test_modal_search_paging_detail_edit_and_actor_binding(bot):
    bot.store.search.side_effect = [([ROW], "more"), ([ROW], None), ([ROW], None), ([ROW], "more")]
    menu = interaction(bot)
    denied = interaction(bot, menu, "action", "search", user="U2")
    assert denied["callback_id"] == "notice"
    form = interaction(bot, menu, "action", "search")
    result = interaction(bot, form, "submit", "search", {"account": "account", "id": "test", "period": "auto"})
    bot.store.search.assert_called_with("account", {"id": "test"}, None, cancelled=ANY)
    assert result["callback_id"] == "results"
    assert result["blocks"][1]["text"]["type"] == "plain_text"
    second = interaction(bot, result, "action", "next")
    bot.store.search.assert_called_with("account", {"id": "test"}, "more", cancelled=ANY)
    assert bot.api.call.call_args.kwargs["hash"] == "revision"
    detail = interaction(bot, second, "action", "detail", value="0")
    assert detail["callback_id"] == "detail"
    back = interaction(bot, detail, "action", "back")
    prev = interaction(bot, back, "action", "prev")
    edit = interaction(bot, prev, "action", "edit")
    assert edit["blocks"][1]["element"]["initial_value"] == "test"


def test_pending_account_replay_and_expired_context(bot):
    form = interaction(bot, interaction(bot), "action", "add")
    fields = {"kind": "paypal", "name": "PayPal", "notes": "testing"}
    receipt = interaction(bot, form, "submit", "add", fields)
    assert "accounts configure test-account" in str(receipt)
    interaction(bot, form, "submit", "add", fields)
    bot.store.add_account.assert_called_once_with("paypal", "PayPal", "testing", "U1")
    menu = interaction(bot)
    bot._contexts[menu["private_metadata"]]["expires"] = 0
    assert interaction(bot, menu, "action", "status")["callback_id"] == "notice"


def test_recheck_role_before_delivery(bot):
    bot.store.authorized.side_effect = [True, False]
    bot.store.export.return_value = [Path("one.csv")]
    bot.api.call.return_value = {"channel": {"id": "D1"}}
    bot.api.upload.side_effect = lambda dm, file, check: check()
    with pytest.raises(PermissionError):
        bot._files({"team": "T1", "user": "U1"}, {"account": "account", "all": True})
    assert bot.store.export.call_args.args[1] == {"all": True}
    assert not bot.store.export.call_args.args[2].exists()


def test_workspace_denied_and_listener_cannot_suggest_before_auth(bot, monkeypatch):
    with pytest.raises(PermissionError):
        bot.dispatch({"team": "T2", "user": "U1", "op": "open"})
    directory, client = Mock(), Mock()
    handler = listener.Listener(directory, "/not-a-socket")
    monkeypatch.setattr(rpc, "request", lambda *a, **kw: {"ok": False})
    req = SimpleNamespace(type="interactive", envelope_id="E1", payload={
        "type": "block_suggestion", "action_id": "account", "view": {"id": "V1", "private_metadata": "x"},
        "team": {"id": "T1"}, "user": {"id": "U1"}})
    handler(client, req)
    assert client.send_socket_mode_response.call_args.args[0].payload == {"options": []}
    directory.find.assert_not_called()


def test_socket_framing_and_manifest():
    assert rpc._receive(BytesIO(rpc._packet({"op": "test"})), 128) == {"op": "test"}
    for invalid in (b"{}", b"[]\n", b"{}" * 100):
        with pytest.raises(ValueError):
            rpc._receive(BytesIO(invalid), 32)
    manifest = json.loads((Path(__file__).parents[1] / "slack-manifest.json").read_text())
    assert manifest["settings"]["socket_mode_enabled"]
    assert manifest["features"]["slash_commands"][0]["command"] == "/analytics"
    assert set(manifest["oauth_config"]["scopes"]["bot"]) == {"commands", "files:write", "chat:write", "im:write"}


@pytest.mark.skipif(not hasattr(socketserver, "ThreadingUnixStreamServer"), reason="Linux Compose socket")
def test_real_private_socket(tmp_path):
    path = tmp_path / "server.sock"
    server = rpc.serve(path, lambda req: {"ok": req["op"] == "test"})
    try:
        assert rpc.request(path, {"op": "test"}) == {"ok": True}
    finally:
        server.shutdown()
        server.server_close()
