"""The kiosk's two public, read-only portal feeds."""
from datetime import datetime
from decimal import Decimal
import json
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import polling
from .state import local_datetime


MAX_RESPONSE = 2 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def feed(url):
    # The public event feed permits shared caches to keep a response for hours.
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "WelcomePi",
                                              "Cache-Control": "no-cache"})
    polling.check()
    with build_opener(NoRedirect()).open(request, timeout=5) as response:
        payload = response.read(MAX_RESPONSE + 1)
    if len(payload) > MAX_RESPONSE:
        raise ValueError("Portal response exceeds the kiosk size limit")
    rows = json.loads(payload)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Expected a list from the portal")
    return rows


def eventbrite(rails_uri):
    rows = []
    for event in feed(rails_uri + "/eventbrite/events.json"):
        start = datetime.fromisoformat(event["starts_at"].replace("Z", "+00:00"))
        if event.get("source") == "Google":
            rows.append((event.get("name") or "Untitled event", local_datetime(start)))
            continue
        tickets = event.get("tickets_remaining")
        if tickets is None:
            availability = "Ticket availability unknown"
        elif tickets == 0:
            availability = "Sold out"
        else:
            availability = f"{tickets} ticket{'s' if tickets != 1 else ''} remaining"
        rows.append((event.get("name") or "Untitled event", f"{local_datetime(start)} · {availability}"))
    return rows


def rates(rails_uri):
    options = [row for row in feed(rails_uri + "/api/invoice_options/signup")
               if not row.get("disabled") and row.get("amount") not in (None, "")]
    promotions = [row for row in options if row.get("isPromotion")]
    regular = sorted((row for row in options if not row.get("isPromotion")),
                     key=lambda row: Decimal(str(row["amount"])))
    rows = []
    for option in promotions + regular:
        price = f"${Decimal(str(option['amount'])):,.2f}"
        details = [price, option.get("description")]
        if option.get("householdSize"):
            details.append(f"Covers up to {option['householdSize']} adults at the same address.")
        if option.get("isPromotion") and option.get("promotionEndDate"):
            # The portal stores a calendar date at UTC midnight.
            date = datetime.fromisoformat(option["promotionEndDate"].replace("Z", "+00:00"))
            details.append(f"Promotion ends {date:%b} {date.day}, {date:%Y}.")
        rows.append((option["name"], " · ".join(filter(None, details))))
    return rows
