from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D

import mongomock
import pytest

from analytics.money import encode
from analytics.reports import render, snapshot, summary
from analytics.reports.financials import financials
from analytics.reports.membership import activity, midnight

NOW = datetime(2024, 3, 31, 4, 0, 0, 800000, tzinfo=UTC)
START, END = date(2024, 3, 24), date(2024, 3, 30)


class Store:
    def __init__(self, client):
        self.membership = client.analytics_metrics_test
        self.db = client.analytics_reports_test
        self.links = []
        self.transactions = {}

    def add(self, source, name, **overrides):
        account = dict(_id=name, type=source, name=name, coverageStart="2024-01-01",
                       coverageEnd="2024-04-01", lastSuccessfulSync=NOW)
        account.update(overrides)
        self.links.append(account)
        self.transactions[name] = []
        return account

    def accounts(self):
        return self.links

    def collection(self, account):
        return self.db[account["_id"]]

    def rows(self, account, start, end):
        return (row for row in self.transactions[account["_id"]]
                if start.isoformat() <= row["activityDate"] <= end.isoformat())


@pytest.fixture
def store():
    return Store(mongomock.MongoClient(tz_aware=True))


def _dashboard(store):
    db = store.membership
    ms = int(NOW.timestamp()) * 1000
    then = NOW.replace(month=2, day=29)
    past = int(then.timestamp()) * 1000
    active = dict(status="activeMember", startDate=then, expirationTime=ms)
    db.members.insert_many([
        dict(active, _id="covered", subscription=True),
        dict(active, _id="pending", status="pending", subscription_id="id"),
        dict(active, _id="manual"),
        dict(active, _id="household", groupName="101"),
        dict(active, _id="earned"),
        dict(active, _id="recent", startDate=NOW + timedelta(hours=1), expirationTime=None),
        dict(active, _id="expired", expirationTime=ms - 1),
        dict(active, _id="revoked", status="revoked", expirationTime=past),
        dict(active, _id="earlier", status="inactive", expirationTime=past - 1),
        dict(active, _id="system", firstname="Landlord"),
        dict(active, _id="fob", lastname="Fob"),
        dict(active, _id="merged", merged_at=NOW),
    ])
    db.earned_memberships.insert_many([
        {"member_id": "earned", "status": "approved"}, {"member_id": "manual", "status": "suspended"},
    ])
    db.groups.insert_one({"groupName": "101", "subscription": True})
    due = dict(member_id="covered", due_date=NOW - timedelta(days=30), amount=51.50)
    db.invoices.insert_many([
        due, dict(due, settled_at=NOW), dict(due, transaction_id="settling"),
        dict(due, membership_paid_confirmed_at=NOW), dict(due, due_date=NOW), dict(due, member_id="system"),
        dict(due, member_id="expired"), dict(due, member_id="unknown"),
        dict(due, member_id="merged", due_date=NOW - timedelta(days=60), amount=5.005),
        dict(due, member_id="pending", due_date=NOW - timedelta(seconds=1), amount=12.50),
        {"refund_requested": NOW, "refunded": False, "amount": 10.10},
        {"refund_requested": NOW, "refunded": True, "amount": 50.00},
        {"refunded": False, "amount": 100},
    ])
    doc = snapshot(store, NOW)
    assert [doc[key] for key in ("totalMembers", "newMembers", "lostMembers", "subscribedMembers",
                                "pastDueInvoices", "refundsPending")] == [5, 7, 2, 2, 3, 1]
    assert doc["renewalsDue"] == 1
    assert doc["aging"]["30to59"] == {"count": 1, "amount": D("51.50")}
    assert doc["pastDueAmount"] == D("69.01")
    assert doc["refundRequestedInvoiceAmount"] == D("10.10")
    assert "manual" not in str(doc)
    return doc


def test_rails_summary_with_real_mongodb(mongo_client):
    _dashboard(Store(mongo_client))


def test_rails_summary(store):
    _dashboard(store)


def test_missing_invoice_value_preserves_dashboard_count(store):
    store.membership.invoices.insert_one({"refund_requested": NOW, "refunded": False})
    doc = snapshot(store, NOW)
    assert doc["refundsPending"] == 1 and doc["refundRequestedInvoiceAmount"] is None


def test_period_uses_eastern_dst_and_deduplicates_member_visits(store):
    day = date(2024, 3, 10)
    start = midnight(day)
    end = midnight(day + timedelta(days=1))
    assert end - start == timedelta(hours=23)
    db = store.membership
    db.cards.insert_many([dict(uid="a", member_id="one"), dict(uid="b", member_id="one"),
                          dict(uid="c", member_id="two"), dict(uid="d", member_id="three")])
    db.checkins.insert_many([
        dict(uid="a", timeOf=int(start.timestamp())), dict(uid="b", time=int(start.timestamp()) + 1),
        dict(uid="c", time=int(end.timestamp()) * 1000 - 1), dict(uid="d", timeOf=int(end.timestamp()) * 1000),
        dict(uid="d", timeOf=int(end.timestamp()), time=int(start.timestamp())),
    ])
    db.volunteer_tasks.insert_many([dict(status="completed", completed_at=when) for when in (start, end)])
    db.volunteer_credits.insert_many([dict(status=s, created_at=start) for s in ("approved", "pending")])
    db.members.insert_many([dict(startDate=when, expirationTime=int(when.timestamp()) * 1000) for when in (start, end)])
    assert activity(store, day, day) == dict(joins=1, expirations=1, visitors=2, tasks=1, credits=1)


def tx(value, status="posted", kind="sale", currency="USD", day=START, **extra):
    return dict(activityDate=day.isoformat(), amount=D(value), status=status, kind=kind, currency=currency, **extra)


def _finance(store):
    store.add("plaid", "Checking", balances={"USD": {"current": D("0"), "available": D(300), "observedAt": NOW}})
    store.add("paypal", "Wallet", balances={"USD": {"available": D("12"), "observedAt": NOW}})
    store.add("braintree", "Cards", balances={"USD": {"running": D(300), "anchored": False}})
    store.add("eventbrite", "Classes")
    store.transactions.update({
        "Checking": [tx("130"), tx("-15.90"), tx("2.50", "pending"), tx("99", day=END + timedelta(days=1)),
                     tx("300", isTransfer=True, reconciliationId="match"), tx("50", excluded=True)],
        "Wallet": [tx("25", currency="EUR"), tx("29.45", fee=D("-.55"), gross=D("30"))],
        "Cards": [tx("100", "settled", fee=D("-1.50"), gross=D("101.50"), excluded=True),
                  tx("10", "pending"), tx("-25.25", "settled", "refund"), tx("5", "settled", "payout")],
        "Classes": [tx("50"), tx("12.34", "refunded"), tx("10", "voided")],
    })


def test_slack_keeps_balances_and_flows_separate_from_sales(store):
    _finance(store)
    result = summary(store, START, END)
    assert result["flows"] == {
        "Checking": {"USD": {"income": D("130"), "outgo": D("15.90")}},
        "Wallet": {"EUR": {"income": D("25"), "outgo": D(0)}, "USD": {"income": D("29.45"), "outgo": D(0)}},
    }
    assert result["sales"] == {
        "braintree": {"USD": {"gross": D("101.50"), "refunds": D("25.25")}},
        "eventbrite": {"USD": {"gross": D("62.34"), "refunds": None}},
    }
    assert result["balances"]["Checking"] == {"USD": D(0)}
    assert result["balances"]["Wallet"]["USD"] == D(12)
    assert result["balances"]["Cards"]["USD"] is None
    rows = financials(store, START, END)["rows"]
    assert rows[0]["transfers"] == rows[0]["matched"] == rows[0]["excluded"] == 1
    assert next(r for r in rows if r["name"] == "Cards")["fees"] == D("-1.50")


def test_missing_coverage_and_unavailable_balances_do_not_imply_zero(store):
    store.add("plaid", "Checking", coverageStart="2024-04-01")
    store.add("braintree", "Unlinked", coverageEnd=None)
    result = summary(store, START, END)
    assert not result["flows"] and not result["sales"]
    assert result["warnings"] and result["balances"]["Checking"]["USD"] is None


def test_disbursements_use_separate_payout_dates_and_currencies(store, tmp_path):
    account = store.add("braintree", "Processor")
    record = dict(status="settled", activityDate="2024-03-18", disbursementDate="2024-03-24",
                  disbursementAmount=D("150.25"), disbursementCurrency="USD")
    store.collection(account).insert_many(encode([
        record, dict(record, disbursementAmount=D("-50.20")), dict(record, disbursementCurrency="CAD"),
        dict(record, fundsHeld=True), dict(record, disbursementDate="2024-03-31"),
        dict(record, removed=True), dict(record, disbursementAmount=None), dict(record, status="pending"),
    ]))
    path, = render(store, START, END, ("html",), tmp_path)
    html = path.read_text(encoding="utf-8")
    assert "Braintree disbursements" in html and "$100.05" in html and "CAD 150.25" in html
    assert summary(store, START, END)["sales"]["braintree"]["USD"]["gross"] == D(0)


def test_coverage_uses_historical_intervals_and_warns_on_failed_sync(store):
    store.add("paypal", "Wallet", lastFailure=NOW, coverage=[
        ["2024-02-01", "2024-02-29"], ["2024-03-24", "2024-03-26"], ["2024-03-28", "2024-03-31"]])
    result = financials(store, START, END)
    assert result["rows"][0]["coverage"] == "Partial"
    assert "Wallet · last synchronization failed" in result["warnings"]
    historical = financials(store, date(2024, 2, 1), date(2024, 2, 29))
    assert historical["rows"][0]["coverage"] == "Covered"
    assert historical["flows"]["Wallet"]["USD"] == {"income": D("0"), "outgo": D("0")}


def test_historical_html_never_uses_later_balances_or_members(store, tmp_path):
    account = store.add("plaid", "<script>alert('x')</script>",
                        balances={"USD": {"current": D("77777"), "observedAt": NOW + timedelta(days=3)}})
    store.db.balance_snapshots.insert_one(encode(dict(accountId=account["_id"], capturedAt=NOW,
                                                    balances={"USD": {"current": D("28.31")}})))
    store.db.membership_snapshots.insert_one({"capturedAt": NOW + timedelta(hours=1)})
    store.transactions[account["_id"]] = [tx("0.01", payer="sensitive@example.invalid")]
    path, = render(store, START, END, ("html",), tmp_path)
    html = path.read_text(encoding="utf-8")
    assert "$28.31" in html and "77,777" not in html
    assert "No membership snapshot" in html
    assert "&lt;script&gt;" in html and "<script>" not in html and "sensitive@example.invalid" not in html


def test_print_report_and_monthly_comparison(store, tmp_path):
    try:
        import weasyprint  # noqa: F401
    except OSError:
        pytest.skip("Install WeasyPrint native Pango libraries to render PDF reports")
    _finance(store)
    store.db.membership_snapshots.insert_one(encode(_dashboard(store)))
    start, end = date(2024, 3, 1), date(2024, 3, 31)
    html, pdf = render(store, start, end, ("html", "pdf"), tmp_path)
    text = html.read_text(encoding="utf-8")
    assert "Feb 01 – Feb 29, 2024" in text
    assert "New This Month" in text and "$69.01" in text and "$101.50" in text
    assert pdf.read_bytes().startswith(b"%PDF-")


@pytest.mark.parametrize("length,formats", [(0, ("html",)), (32, ("pdf",)), (1, ("json",)), (2, ())])
def test_reject_bad_period_or_format(store, tmp_path, length, formats):
    with pytest.raises(ValueError):
        render(store, START, START + timedelta(days=length-1), formats, tmp_path)
