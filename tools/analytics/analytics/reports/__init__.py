"""Analytics dashboard snapshots, Slack summaries and self-contained report files."""
from __future__ import annotations

from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from analytics.config import EASTERN, environment, now
from analytics.money import decode

from .financials import CAPTURE_DELAY, CASH, SALES, financials, summary
from .membership import DAY, activity, midnight, snapshot, utc

__all__ = ["render", "snapshot", "summary"]


def _reading(store, day):
    cutoff = midnight(day + DAY) + CAPTURE_DELAY
    doc = store.db.membership_snapshots.find_one(
        {"capturedAt": {"$lte": cutoff}}, sort=[("capturedAt", -1)])
    return decode(doc) if doc else None


def _money(value, currency="USD"):
    if value is None:
        return "—"
    unit = "$" if currency == "USD" else currency + " "
    return f"{'−' if value < 0 else ''}{unit}{abs(value):,.2f}"


def _stamp(value):
    return utc(value).astimezone(EASTERN).strftime("%b %d, %Y · %H:%M %Z") if value else "Unavailable"


def _period(start, end):
    if start == end:
        return end.strftime("%B %d, %Y")
    prefix = start.strftime("%b %d" if start.year == end.year else "%b %d, %Y")
    return f"{prefix} – {end:%b %d, %Y}"


def _report(store, start, end):
    before = start - DAY
    full_month = start.day == 1 and (end + DAY).day == 1
    compare = before.replace(day=1) if full_month else before - (end - start)
    closing, opening = _reading(store, end), _reading(store, before)
    fresh = closing and utc(closing["capturedAt"]) >= midnight(end)
    movement = None
    if fresh and opening and utc(opening["capturedAt"]) >= midnight(before):
        movement = closing["totalMembers"] - opening["totalMembers"]

    current = financials(store, start, end, include_disbursements=True)
    previous = financials(store, compare, before)
    previous_by_account = {(r["account"], r["currency"]): r for r in previous["rows"]}
    for row in current["rows"]:
        prior = previous_by_account.get((row["account"], row["currency"]))
        if not prior or prior["coverage"] != "Covered":
            row["prior"] = None
        elif row["source"] in CASH:
            row["prior"] = prior["income"] - prior["outgo"]
        else:
            row["prior"] = prior["gross"]

    template = Environment(
        loader=FileSystemLoader(Path(__file__).parent),
        autoescape=True, undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True,
    )
    template.filters.update(money=_money, stamp=_stamp)
    return template.get_template("report.html").render(
        title=_period(start, end), prior=_period(compare, before), created=now(),
        sandbox=environment() == "sandbox", member=closing, fresh=fresh, movement=movement,
        activity=activity(store, start, end), finance=current, cash=CASH, processors=SALES,
        labels={"plaid": "Bank", "paypal": "PayPal", "braintree": "Braintree", "eventbrite": "Eventbrite"},
    )


def _save(path, data):
    # Repeated runs atomically replace a prior complete file, including on shared volumes.
    temp = NamedTemporaryFile(dir=path.parent, delete=False)
    pending = Path(temp.name)
    try:
        with temp:
            temp.write(data)
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def render(store, start: date, end: date, formats: tuple[str, ...], folder: Path) -> list[Path]:
    """Generate the requested files with inclusive Eastern dates and no network resources."""
    if not 0 <= (end - start).days < 31:
        raise ValueError("Reports require between 1 and 31 days")
    if not formats or set(formats) - {"pdf", "html"}:
        raise ValueError("Expected html or pdf")
    html = _report(store, start, end)
    folder = Path(folder)
    folder.mkdir(exist_ok=True, parents=True, mode=0o700)
    paths = []
    for fmt in dict.fromkeys(formats):
        path = folder / f"makerspace-{start}-{end}.{fmt}"
        if fmt == "html":
            data = html.encode("utf-8")
        else:
            from weasyprint import HTML

            data = HTML(string=html).write_pdf()
        _save(path, data)
        paths.append(path)
    return paths
