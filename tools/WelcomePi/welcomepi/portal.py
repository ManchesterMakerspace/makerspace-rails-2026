"""WelcomePi's Rails request headers and public, read-only portal feeds."""
from datetime import datetime
from decimal import Decimal
import json
import re
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import polling
from .state import local_datetime


MAX_RESPONSE = 2 * 1024 * 1024
# The portal can reject urllib's default client signature before Rails sees the request.
USER_AGENT = ("Mozilla/5.0 (compatible; WelcomePi/1.0; Linux; "
              "+https://github.com/ManchesterMakerspace/makerspace-rails-2026/tree/master/tools/WelcomePi)")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def rails_request(url, custom_headers=(), *, data=None, headers=None):
    request = Request(url, data=data, headers={"User-Agent": USER_AGENT, **(headers or {})})
    for key, value in custom_headers:
        request.add_header(key, value)
    return request


def read_json(url, custom_headers=()):
    # The public event feed permits shared caches to keep a response for hours.
    request = rails_request(url, custom_headers, headers={"Accept": "application/json", "Cache-Control": "no-cache"})
    polling.check()
    with build_opener(NoRedirect()).open(request, timeout=5) as response:
        payload = response.read(MAX_RESPONSE + 1)
    if len(payload) > MAX_RESPONSE:
        raise ValueError("Portal response exceeds the kiosk size limit")
    return json.loads(payload)


def feed(url, custom_headers=()):
    rows = read_json(url, custom_headers)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Expected a list from the portal")
    return rows


# Same offline colors as Service::GoogleWorkspace::FALLBACK_CALENDAR_COLORS.
FALLBACK_COLORS = dict(zip(map(str, range(1, 12)), (
    "#a4bdfc", "#7ae7bf", "#dbadff", "#ff887c", "#fbd75b", "#ffb878",
    "#46d6db", "#e1e1e1", "#5484ed", "#51b749", "#dc2127")))


def shop_colors(rails_uri, custom_headers=()):
    palette = read_json(rails_uri + "/api/public/shop_colors", custom_headers)
    if not isinstance(palette, dict) or not palette or not all(
            re.fullmatch(r"[0-9]+", key) and isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value)
            for key, value in palette.items()):
        raise ValueError("Invalid shop color palette")
    return {**FALLBACK_COLORS, **palette}


def eventbrite(rails_uri, custom_headers=()):
    rows = []
    for event in feed(rails_uri + "/eventbrite/events.json", custom_headers):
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


def rates(rails_uri, custom_headers=()):
    options = [row for row in feed(rails_uri + "/api/invoice_options/signup", custom_headers)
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
