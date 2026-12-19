"""Block Kit views. Keep credentials, raw provider objects and cursors out of Slack."""
from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal

from analytics.config import EASTERN, now

KINDS = ("plaid", "paypal", "braintree", "eventbrite")
MENU = {"search": "Search Transactions", "report": "Generate Report",
        "export": "Export Transactions", "add": "Add Account", "status": "Account Status"}


def plain(value, limit=3000):
    return {"type": "plain_text", "text": str(value)[:limit] or "—", "emoji": False}


def section(value):
    return {"type": "section", "text": plain(value)}


def button(key, label, value="go"):
    return {"type": "button", "text": plain(label, 75), "action_id": key, "value": value}


def actions(*items):
    return {"type": "actions", "elements": list(items)}


def modal(key, title, blocks, token="", submit=None):
    view = {"type": "modal", "callback_id": key, "title": plain(title, 24),
            "private_metadata": token, "blocks": blocks, "close": plain("Close")}
    if key in ("search", "searching", "results", "detail"):
        view["notify_on_close"] = True
    if submit:
        view["submit"] = plain(submit, 24)
    return view


def menu(token):
    return modal("menu", "Makerspace Analytics", [
        section("Search saved activity or request files by private message."),
        actions(*(button(key, label) for key, label in list(MENU.items())[:3])),
        actions(*(button(key, label) for key, label in list(MENU.items())[3:])),
    ], token)


def notice(text):
    return modal("notice", "Makerspace Analytics", [section(text)])


def option(value, label):
    return {"text": plain(label, 75), "value": str(value)}


def field(key, label, element, optional=False):
    return {"type": "input", "block_id": key, "label": plain(label),
            "element": {"action_id": key, **element}, "optional": optional}


def select(key, label, options, selected=None):
    items = [option(k, v) for k, v in options.items()]
    initial = next((i for i in items if selected == i["value"]), items[0])
    return field(key, label, {"type": "static_select", "options": items, "initial_option": initial})


def form(key, token, values=None, account=None):
    values = values or {}
    blocks = []

    def textfield(name, label, required=False, limit=200):
        element = {"type": "plain_text_input", "max_length": limit}
        if values.get(name):
            element["initial_value"] = values[name]
        blocks.append(field(name, label, element, not required))

    if key == "add":
        blocks.extend([
            section("Create a pending account. Never enter credentials, tokens or account numbers here."),
            select("kind", "Type", dict(zip(KINDS, ("Plaid", "PayPal", "Braintree", "Eventbrite"), strict=True))),
        ])
        textfield("name", "Display name", True, 60)
        textfield("notes", "Notes (no secrets)", limit=500)
        return modal(key, MENU[key], blocks, token, "Add account")

    if key != "report":
        picker = {"type": "external_select", "min_query_length": 0,
                  "placeholder": plain("Select one active account")}
        if account:
            picker["initial_option"] = option(account["_id"], account["name"])
        blocks.append(field("account", "Account", picker))
    if key == "search":
        textfield("id", "Exact transaction ID")
        textfield("text", "Text in any searchable field")
        textfield("payee", "Payee / Payer")
    if key == "report":
        blocks.append(select("format", "Report files", {"html": "HTML", "pdf": "PDF", "both": "Both"}))
        blocks.append(section("Choose 1–31 calendar days, inclusive. Times are Eastern."))
    else:
        periods = {"all": "All available history", "custom": "Custom dates"}
        if key == "search":
            periods = {"auto": "Last 31 days, or all dates for an exact ID", **periods}
        blocks.append(select("period", "Period", periods, values.get("period")))
        blocks.append(section("Entering both dates overrides the menu. Includes both days, Eastern time."))
    today = now().astimezone(EASTERN).date()
    for name, label, default in [("start", "Start date", today - timedelta(days=6)), ("end", "End date", today)]:
        element = {"type": "datepicker"}
        if key == "report":
            element["initial_date"] = default.isoformat()
        elif values.get(name):
            element["initial_date"] = values[name]
        blocks.append(field(name, label, element, key != "report"))
    if key == "search":
        blocks.append(section("Signed USD bounds include both endpoints. Use negatives for outgo and positives for income."))
        for name, label in (("min", "Minimum USD"), ("max", "Maximum USD")):
            element = {"type": "number_input", "is_decimal_allowed": True}
            if values.get(name):
                element["initial_value"] = values[name]
            blocks.append(field(name, label, element, True))
    return modal(key, MENU[key], blocks, token, {"report": "Generate", "export": "Export", "search": "Search"}[key])


def parse(key, fields):
    """Validate on both sides of the private socket. Return block-specific inline errors."""
    values = {k: v.strip() for k, v in fields.items() if isinstance(v, str) and v.strip()}
    errors = {}
    if key == "add":
        if values.get("kind") not in KINDS:
            errors["kind"] = "Choose an account type."
        if not 1 <= len(values.get("name", "")) <= 60:
            errors["name"] = "Enter a display name up to 60 characters."
        if len(values.get("notes", "")) > 500:
            errors["notes"] = "Use at most 500 characters."
        for name in ("name", "notes"):
            if re.search(r"(?i)xox\w-|xapp-|(?:password|secret|api[_ -]?key|token)\s*[:=]|"
                         r"access-(?:production|sandbox)-|\b\d{8,}\b|://", values.get(name, "")):
                errors[name] = "Do not include credentials, links or account numbers."
        return values, errors
    if key not in {"report", "export", "search"}:
        raise ValueError("Unsupported form")
    if key != "report" and not values.get("account"):
        errors["account"] = "Select an account."
    if key == "report" and values.get("format") not in {"html", "pdf", "both"}:
        errors["format"] = "Select a format."
    dates = {}
    if key == "report" or values.get("period") == "custom" or values.get("start") or values.get("end"):
        for name in ("start", "end"):
            try:
                dates[name] = date.fromisoformat(values.get(name, ""))
            except ValueError:
                errors[name] = "Select a valid date."
        if len(dates) == 2:
            days = (dates["end"] - dates["start"]).days + 1
            if days < 1:
                errors["end"] = "The end date cannot be before the start."
            elif key == "report" and days > 31:
                errors["end"] = "Reports cover up to 31 days."
        if key != "report":
            values["period"] = "custom"
    elif values.get("period") == "all":
        values["all"] = True
    elif key == "export" or values.get("period") != "auto":
        errors["period"] = "Select a period."
    if key == "search":
        for name in ("min", "max"):
            if name in values and not re.fullmatch(r"[+-]?(?:\d{1,30}(?:\.\d{0,2})?|\.\d{1,2})", values[name]):
                errors[name] = "Use a signed dollar amount with at most two decimal places."
        if not errors and "min" in values and "max" in values and Decimal(values["min"]) > Decimal(values["max"]):
            errors["max"] = "The maximum cannot be less than the minimum."
    return values, errors


def filters(values):
    result = {k: values[k] for k in ("id", "payee", "text", "start", "end", "min", "max", "all") if k in values}
    if not (result.get("all") or result.get("id") or result.get("start")):
        today = now().astimezone(EASTERN).date()
        result.update(start=(today - timedelta(days=30)).isoformat(), end=today.isoformat())
    return result


def results(token, name, page, rows, more, query):
    period = f"{query['start']} through {query['end']}" if query.get("start") else "All available history"
    blocks = [section(f"{name} · Page {page} · Newest first\n{period}")]
    for i, row in enumerate(rows):
        label = row.get("payee") or row.get("merchant") or row.get("description") or row.get("kind") or "—"
        description = (f"{row['activityDate']} · {row['amount']:+,.2f} {row['currency']} · "
                       f"{row.get('status', '')}\n{str(label)[:150]}")
        blocks.append({**section(description), "accessory": button("detail", "Details", str(i))})
    if not rows:
        blocks.append(section("No matching transactions in saved activity."))
    controls = []
    if page > 1:
        controls.append(button("prev", "Previous"))
    if more:
        controls.append(button("next", "Next"))
    controls.append(button("edit", "Edit search"))
    if rows:
        controls.append(button("download", "Export all matches"))
    blocks.append(actions(*controls))
    return modal("results", "Transactions", blocks, token)


def detail(token, row):
    keys = ("providerId", "legacyId", "_id", "activityDate", "transactionDate", "postedDate", "settledDate",
            "status", "kind", "amount", "currency", "gross", "fee", "net", "runningBalance",
            "description", "category", "merchant", "payee", "payerName", "payerEmail", "isTransfer",
            "subject", "memo", "invoiceId", "matchedAccount", "matchMethod", "reconciliationId", "excluded")
    labels = {"providerId": "Transaction ID", "_id": "Stored ID", "legacyId": "Legacy ID", "isTransfer": "Transfer"}
    lines = []
    for key in keys:
        if row.get(key) is not None and row[key] != "":
            name = labels.get(key) or re.sub(r"([A-Z])", r" \1", key).capitalize()
            lines.append(f"{name}   {str(row[key])[:300]}")
    blocks = [section("\n".join(lines[i:i+6])) for i in range(0, len(lines), 6)]
    return modal("detail", "Transaction details", [*blocks, actions(button("back", "Back to results"))], token)
