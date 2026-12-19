"""Exercise the Socket Mode ingress through the real role, search and export boundaries."""
import csv
from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import mongomock
import pytest
from bson import ObjectId
from slack_sdk.models.views import View

from analytics.money import encode
from analytics.slack import Slack, listener, rpc, views
from analytics.store import Store


@pytest.fixture
def app(monkeypatch):
    for name, value in {"SLACK_TEAM_ID": "T1", "SLACK_BOT_TOKEN": "fake-token", "SLACK_ENABLED": "true",
                        "SLACK_CHANNEL_ID": "C1", "ANALYTICS_ENV": "sandbox"}.items():
        monkeypatch.setenv(name, value)
        monkeypatch.delenv(name + "_FILE", raising=False)
    db = mongomock.MongoClient().portal
    uid = ObjectId()
    db.members.insert_one({"_id": uid, "role": "board_member", "status": "activeMember"})
    db.slack_users.insert_one({"slack_id": "U1", "member_id": uid})
    store = Store(mongomock.MongoClient(), db, Mock())
    account = store.add_account("plaid", "Operating", "", "cli")
    store.db.accounts.update_one({"_id": account}, {"$set": {"status": "active"}})
    store.add_account("paypal", "Pending", "", "cli")
    store.collection(store.get(account)).insert_many([
        encode({"_id": f"row-{index}", "providerId": f"vendor-{index}", "activityDate": "2020-12-01",
                "status": "posted", "amount": Decimal("-13.85"), "currency": "USD", "payee": "Workshop"})
        for index in range(12)
    ])
    worker = Slack(store)
    worker.menu_pool.submit = worker.pool.submit = lambda f, *args: f(*args)
    worker.api = Mock()
    current, ack, uploads = {}, [], []

    def call(method, **kwargs):
        if method == "conversations.open":
            assert kwargs["users"] == "U1"
            return {"channel": {"id": "D1"}}
        assert method in ("views.open", "views.update")
        current.clear()
        current.update(View(**kwargs["view"]).to_dict(), id="V1")
        return {"view": current}

    def upload(dm, path, check):
        check()
        assert dm == "D1"
        uploads.append((path.name, path.read_bytes()))

    worker.api.call.side_effect = call
    worker.api.upload.side_effect = upload

    def dispatch(path, data, **kw):
        assert path == "socket"
        try:
            return worker.dispatch(data)
        except PermissionError:
            return {"ok": False}

    monkeypatch.setattr(rpc, "request", dispatch)
    handler = listener.Listener(store.db.accounts, "socket")
    socket = Mock()
    socket.send_socket_mode_response.side_effect = lambda r: ack.append(r.payload)

    def send(kind="slash_commands", action="", fields=None):
        if kind == "slash_commands":
            body = {"command": "/analytics", "user_id": "U1", "team_id": "T1", "trigger_id": "test"}
            envelope = kind
        else:
            view = dict(current)
            if fields is not None:
                view["state"] = {"values": {name: {name: val} for name, val in fields.items()}}
            body = {"team": {"id": "T1"}, "user": {"id": "U1"}, "type": kind, "view": view,
                    "actions": [{"action_id": action}], "action_id": action}
            envelope = "interactive"
        n = len(ack)
        handler(socket, SimpleNamespace(type=envelope, envelope_id="E1", payload=body))
        assert len(ack) == n + 1
        return ack[-1]

    yield SimpleNamespace(send=send, worker=worker, current=current, uploads=uploads,
                          account=account, db=db, store=store)
    worker.menu_pool.shutdown()
    worker.pool.shutdown()


def test_authorized_flow_csv_includes_later_pages_and_audit(app):
    assert app.send() is None
    assert app.current["callback_id"] == "menu"
    app.send("block_actions", "search")
    choices = app.send("block_suggestion", "account")["options"]
    assert [choice["value"] for choice in choices] == [app.account]
    result = app.send("view_submission", fields={
        "account": {"selected_option": choices[0]}, "period": {"selected_option": {"value": "custom"}},
        "start": {"selected_date": "2019-01-01"}, "end": {"selected_date": "2020-12-31"},
        "text": {"value": "WORKSHOP"},
    })
    assert result["response_action"] == "update"
    assert app.current["callback_id"] == "results"
    assert len(app.current["blocks"]) == 12
    app.send("block_actions", "download")
    assert len(app.uploads) == 1
    rows = list(csv.DictReader(app.uploads[0][1].decode("utf-8").splitlines()))
    assert len(rows) == 12 and rows[0]["amount"] == "-13.85"
    audit = app.store.db.jobs.find_one({"job": "export", "requestedBy": "U1"})
    assert audit["start"] == "2019-01-01" and audit["rows"] == 12


@pytest.mark.parametrize("role", ["member", "resource_manager"])
def test_revoke_during_modal_prevents_directory_read_or_account_creation(app, role):
    app.send()
    app.send("block_actions", "add")
    app.db.members.update_one({}, {"$set": {"role": role}})
    rejected = app.send("view_submission", fields={
        "kind": {"selected_option": {"value": "paypal"}}, "name": {"value": "Other"},
    })
    assert rejected["view"]["callback_id"] == "notice"
    assert len(app.store.accounts(True)) == 2
    assert app.send()["response_type"] == "ephemeral"


def test_report_formats_and_limits(app, monkeypatch):
    from analytics import reports

    def render(store, start, end, formats, folder):
        assert (start, end) == (date(2024, 2, 1), date(2024, 2, 29))
        assert formats == ("html", "pdf")
        files = [folder / ("report." + name) for name in formats]
        for file in files:
            file.write_bytes(b"example")
        return files

    monkeypatch.setattr(reports, "render", render)
    app.send()
    app.send("block_actions", "report")
    fields = {"format": {"selected_option": {"value": "both"}}, "start": {"selected_date": "2024-02-01"},
              "end": {"selected_date": "2024-03-03"}}
    assert "end" in app.send("view_submission", fields=fields)["errors"]
    fields["end"] = {"selected_date": "2024-02-29"}
    app.send("view_submission", fields=fields)
    assert [entry[0] for entry in app.uploads] == ["report.html", "report.pdf"]


def test_default_dates_use_eastern_time_and_preserve_zero_bounds(monkeypatch):
    monkeypatch.setattr(views, "now", lambda: datetime(2026, 3, 9, 2, tzinfo=timezone.utc))
    fields = listener._fields({"state": {"values": {"min": {"min": {"value": 0}}}}})
    assert views.filters(fields) == {"min": "0", "start": "2026-02-06", "end": "2026-03-08"}
    assert views.filters({"id": "legacy"}) == {"id": "legacy"}


def test_closing_loading_modal_stops_scan_and_prevents_late_view_update(app):
    app.send()
    app.send("block_actions", "search")
    account = app.store.get(app.account)
    app.store.collection(account).update_many({}, {"$set": {"contact": b"sample"}})
    ingress = listener.Listener(Mock(), "socket")

    def close_during_scan(contact):
        ingress(Mock(), SimpleNamespace(type="interactive", envelope_id="E2", payload={
            "type": "view_closed", "view": {"id": "V1"}, "team": {"id": "T1"}, "user": {"id": "U1"},
        }))
        return {}

    app.store.vault.open.side_effect = close_during_scan
    previous = app.worker.api.call.call_count
    loading = app.send("view_submission", fields={
        "account": {"selected_option": {"value": app.account}},
        "period": {"selected_option": {"value": "all"}},
        "text": {"value": "will not match"},
    })
    assert loading["view"]["notify_on_close"] is True
    assert app.worker.api.call.call_count == previous
    assert app.store.vault.open.call_count == 1
    assert not app.worker._contexts
