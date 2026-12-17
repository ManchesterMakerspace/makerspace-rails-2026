import csv
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from bson import Decimal128, ObjectId
from mongomock import MongoClient

from analytics import search, sync
from analytics.config import now, safe_text
from analytics.money import encode
from analytics.providers import Page, ProviderError
from analytics.reconcile import decide, reconcile
from analytics.scheduler import due
from analytics.store import Store
from analytics.vault import Vault, keygen


def test_predicates():
    today = date(2026, 12, 12)
    assert search.predicates({}, today=today)["$and"][-1]["activityDate"] == {
        "$gte": "2026-11-12", "$lte": "2026-12-12"}
    assert "activityDate" not in str(search.predicates({"id": "abc"}))
    assert search.predicates({"min": "0"})["$and"][-1]["amount"] == {"$gte": Decimal128("0")}
    for bad in ({"min": "NaN"}, {"max": "-0.123"}, {"min": "1", "max": "-1"},
                {"end": "2026-01-31"}, {"start": "2026-01-03", "end": "2026-01-02"}):
        with pytest.raises(ValueError):
            search.predicates(bad)
    assert search.matches({"extra": [{"label": "Straße"}]}, {"text": "STRASSE"})
    assert not search.matches({"note": "refund"}, {"text": ".*"})
    with pytest.raises(TypeError):
        encode({"amount": 0.1})


def test_membership(monkeypatch):
    monkeypatch.setenv("SLACK_TEAM_ID", "T1")
    client = MongoClient()
    store = Store(client, client.rails, None)
    who = ObjectId()
    member = {"_id": who, "role": "board_member", "status": "activeMember"}
    client.rails.members.insert_one(member)
    client.rails.slack_users.insert_one({"slack_id": "U", "member_id": who})
    assert store.authorized("T1", "U")
    assert not store.authorized("T2", "U")
    for changes, expected in [({"role": "admin"}, True), ({"role": "member"}, False),
                              ({"role": "resource_manager"}, False), ({"status": "suspended"}, False),
                              ({"status": "revoked"}, False), ({"merged_at": now()}, False)]:
        client.rails.members.replace_one({"_id": who}, {**member, **changes})
        assert store.authorized("T1", "U") == expected
    client.rails.members.replace_one({"_id": who}, member)
    client.rails.slack_users.insert_one({"slack_id": "U2", "member_id": who})
    assert not store.authorized("T1", "U")
    client.rails.slack_users.update_many({}, {"$set": {"invalidated_at": now()}})
    assert not store.authorized("T1", "U")


def test_schedule_and_cover():
    assert list(due(date(2026, 11, 1), 6)) == [
        ("weekly", date(2026, 10, 25), date(2026, 10, 31)),
        ("monthly", date(2026, 10, 1), date(2026, 10, 31))]
    assert list(due(date(2026, 3, 9), 22))[-1] == ("nightly", date(2026, 3, 8), date(2026, 3, 9))
    start = date(2026, 7, 1)
    spans = sync.coverage([], start, start)
    spans = sync.coverage(spans, start + timedelta(days=2), start + timedelta(days=4))
    assert len(spans) == 2
    assert sync.coverage(spans, start + timedelta(days=1), start + timedelta(days=1)) == [
        ["2026-07-01", "2026-07-05"]]
    assert "secret" not in safe_text("mongodb+srv://user:secret@atlas.net")
    assert "test@" not in safe_text("test@example.org")


@pytest.fixture(scope="module")
def store(mongo_client, tmp_path_factory):
    path = tmp_path_factory.mktemp("keys") / "master"
    keygen(path)
    store = Store(mongo_client, mongo_client.test_membership, Vault(mongo_client, path))
    store.initialize()
    store.initialize()
    return store


def account(store, name, kind="plaid"):
    uid = store.add_account(kind, name, "private notes", "user")
    store.activate(store.get(uid), name, "external-" + name, {"fake": "test-key"})
    return store.get(uid)


def tx(uid, value="-125.50", **kwargs):
    return {"_id": uid, "providerId": uid, "currency": "USD", "status": "posted",
            "kind": "payment", "activityDate": "2022-01-05", "amount": Decimal(value), **kwargs}


def test_encrypted_search_and_tableau_export(store, tmp_path):
    acct = account(store, "Operating")
    uid = acct["_id"]
    assert store.load_profile("Operating", "plaid")["fake"] == "test-key"
    assert "private notes" not in str(store.db.account_directory.find_one({"_id": uid}))
    rows = [tx(f"tx-{i:02d}", payerName="Sample Payer", payerEmail="case@example.org",
               payee="Electric Utility", description="=formula()") for i in range(12)]
    rows.extend([tx("eur", currency="EUR"), tx("hidden"), tx("pending", status="pending")])
    for _ in range(2):
        store.ingest(acct, Page(rows, ["hidden"]))
    raw = store.collection(acct).find_one({"_id": "tx-00"})
    assert raw["amount"] == Decimal128("-125.50")
    assert "payerName" not in raw and raw["contact"].subtype == 6
    assert store.search(uid, {}) == ([], None)
    filters = {"min": "-125.50", "max": "-125.50", "payee": "lectri",
               "text": "CASE@", "start": "2022-01-05", "end": "2022-01-05"}
    page, cursor = store.search(uid, filters)
    assert len(page) == 10 and cursor
    rest, last = store.search(uid, filters, cursor)
    assert len(rest) == 2 and not last and rest[-1]["_id"] == "tx-00"
    assert store.search(uid, {"id": "tx-00"})[0] == rest[-1:]
    assert not store.search(uid, {"id": "TX-00"})[0]
    assert not store.search(uid, {"id": "tx-00", "start": "2025-01-01", "end": "2025-02-02"})[0]
    assert not store.search(uid, {"id": "hidden"})[0]
    assert not store.search(uid, {"id": "eur", "max": 0})[0]
    paths = search.export(store, acct, filters, tmp_path, limit=800)
    assert len(paths) > 1
    exported = []
    for path in paths:
        with path.open(encoding="utf8", newline="") as stream:
            exported.extend(csv.DictReader(stream))
    assert len(exported) == 12
    assert exported[0]["amount"] == "-125.50"
    assert exported[0]["description"] == "'=formula()"
    assert exported[0]["payerEmail"] == "case@example.org"
    store.ingest(acct, Page([tx("tx-00")]))
    assert "contact" not in store.collection(acct).find_one({"_id": "tx-00"})


def test_transfer_graph_and_corrections(store):
    a, b = account(store, "Checking"), account(store, "Wallet", "paypal")
    store.ingest(a, Page([tx("a", "-11"), tx("processor", "123", description="Braintree deposit")]))
    store.ingest(b, Page([tx("b", "11", activityDate="2022-01-08")]))
    reconcile(store)
    def lookup():
        return store.collection(a).find_one({"_id": "a"})
    rid = lookup()["reconciliationId"]
    assert lookup()["isTransfer"]
    assert store.collection(a).find_one({"_id": "processor"})["excluded"]
    store.ingest(b, Page([tx("tie", "11")]))
    reconcile(store)
    assert "isTransfer" not in lookup()
    decide(store, rid, "confirm")
    assert lookup()["matchMethod"] == "manual"
    decide(store, rid, "undo")
    assert "isTransfer" not in lookup()
    decide(store, rid, "reject")
    assert lookup()["reconciliationId"] != rid
    store.ingest(b, Page([], ["tie"]))
    reconcile(store)
    assert "isTransfer" not in lookup()


def test_processor_payout_grouping(store):
    processor, bank = account(store, "Card", "braintree"), account(store, "Settlement")
    rows = [tx(str(i), "9.50", status="settled", disbursementAmount=Decimal("9.50"),
               disbursementCurrency="USD", disbursementDate="2022-01-03") for i in range(2)]
    store.ingest(processor, Page(rows))
    store.ingest(bank, Page([tx("batch", "19.00", kind="transfer")]))
    reconcile(store)
    row = store.collection(bank).find_one({"_id": "batch"})
    assert row["matchMethod"] == "disbursement" and row["matchedAccount"] == "Card"
    assert row["excluded"]


def test_plaids_independent_cursors(store, monkeypatch):
    from contextlib import nullcontext
    monkeypatch.setattr(sync, "writer", nullcontext)
    banks = [account(store, "Bank" + i) for i in ("1", "2")]
    for bank in banks:
        store.activate(bank, "linked", bank["providerAccountId"], {"fake": "shared"})

    def fetch(bank, credentials, start, end, cursor, throttle):
        assert credentials == {"fake": "shared"}
        yield Page([tx("provider-key")], cursor=bank["name"] + "-new")
        if bank["name"] == "Bank2":
            raise ProviderError("plaid", "TRANSPORT_ERROR")

    monkeypatch.setattr(sync.providers, "fetch", fetch)
    for bank in banks:
        sync.sync(store, account_id=bank["_id"])
    assert store.get(banks[0]["_id"])["cursor"] == "Bank1-new"
    assert "cursor" not in store.get(banks[1]["_id"])
    assert store.get(banks[1]["_id"])["lastFailure"]
    assert all(store.collection(b).count_documents({"_id": "provider-key"}) == 1 for b in banks)


def test_backfill_resume_and_balance(store, monkeypatch):
    from contextlib import nullcontext
    monkeypatch.setattr(sync, "writer", nullcontext)
    a = account(store, "test-backfill", "paypal")
    start = date(2026, 1, 1)
    calls = []

    def fake(account, credentials, start, end, cursor, throttle):
        calls.append(start)
        if len(calls) == 2:
            raise ProviderError("paypal", "TIMEOUT")
        yield Page([tx(str(start), "15", activityDate=str(start))],
                   balances={"USD": {"current": Decimal("40.00"),
                                     "observedAt": datetime(2026, 2, 2, 15, tzinfo=UTC)}}, cursor="ignored")

    monkeypatch.setattr(sync.providers, "fetch", fake)
    monkeypatch.setattr(sync.providers, "earliest", lambda *args: date(2010, 1, 1))
    with pytest.raises(ProviderError):
        sync.backfill(store, a["_id"], start, date(2026, 2, 2))
    job = store.db.jobs.find_one({"accountId": a["_id"]})
    assert job["next"] == "2026-02-01" and job["status"] == "interrupted"
    assert "runningBalance" not in store.collection(a).find_one({"_id": str(start)})
    sync.backfill(store, resume=job["_id"])
    assert calls[1:] == [date(2026, 2, 1)] * 2
    assert "cursor" not in store.get(a["_id"])
    assert store.collection(a).find_one({"_id": str(start)})["runningBalance"] == Decimal128("25.00")
