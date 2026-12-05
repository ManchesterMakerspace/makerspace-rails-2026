from datetime import datetime
from io import BytesIO
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from welcomepi import portal
from welcomepi.data import RailsData
from welcomepi.state import UTC


class PortalCards(TestCase):
    now = datetime(2026, 11, 23, 3, tzinfo=UTC)

    def card(self, command, body):
        opener = Mock()
        opener.open.return_value = BytesIO(body)
        with patch.object(portal, "build_opener", return_value=opener):
            source = RailsData(Mock(side_effect=AssertionError("Unexpected database access")))
            rows = source.information(command, self.now)
        request, = opener.open.call_args.args
        self.assertEqual(request.get_header("Accept"), "application/json")
        self.assertEqual(request.get_header("Cache-control"), "no-cache")
        self.assertGreater(opener.open.call_args.kwargs["timeout"], 0)
        return rows, request.full_url

    def test_eventbrite_uses_full_public_feed_and_formats_known_unknown_and_zero_tickets(self):
        events = [{"name": name, "starts_at": start, "tickets_remaining": remaining}
                  for name, start, remaining in [
                      ("Open house", "2026-11-23T22:30:00.000Z", None),
                      ("Class", "2026-12-02T18:00:00-05:00", 1),
                      ("Tour", "2026-12-06T12:00:00Z", 0)]]
        events.append({"source": "Google", "name": "Studio", "starts_at": "2026-12-06T12:00:00Z", "tickets_remaining": None})
        rows, url = self.card("eventbrite", json.dumps(events).encode())
        self.assertEqual(url, "https://members.manchestermakerspace.org/eventbrite/events.json")
        self.assertEqual(rows, [
            ("Open house", "Mon Nov 23, 2026 · 5:30 PM EST · Ticket availability unknown"),
            ("Class", "Wed Dec 2, 2026 · 6:00 PM EST · 1 ticket remaining"),
            ("Tour", "Sun Dec 6, 2026 · 7:00 AM EST · Sold out"),
            ("Studio", "Sun Dec 6, 2026 · 7:00 AM EST")])

    def test_signup_rates_promotions_then_regular_prices_with_household_and_calendar_dates(self):
        options = [
            {"name": "Household", "amount": "100.00", "quantity": 1, "description": "Household plan",
             "householdSize": 3},
            {"name": "Prepay", "amount": "25.00", "quantity": 1, "planId": None},
            {"name": "Special", "amount": "85.00", "quantity": 2, "isPromotion": True,
             "promotionEndDate": "2026-12-01T00:00:00.000Z"},
            {"name": "Disabled", "amount": "10.00", "disabled": True},
            {"name": "Other", "description": "Prepaid with class or voucher", "amount": None},
            {"name": "Voucher"},
        ]
        rows, url = self.card("rates", json.dumps(options).encode())
        self.assertEqual(url, "https://members.manchestermakerspace.org/api/invoice_options/signup")
        self.assertEqual(rows, [
            ("Special", "$85.00 · Promotion ends Dec 1, 2026."),
            ("Prepay", "$25.00"),
            ("Household", "$100.00 · Household plan · Covers up to 3 adults at the same address.")])

    def test_empty_and_unavailable_are_distinct(self):
        for command in ("eventbrite", "rates"):
            self.assertEqual(self.card(command, b"[]")[0], [])
            for body in (b"not JSON", b'{"error":"unavailable"}', b" " * (portal.MAX_RESPONSE + 1)):
                with self.assertRaises(ValueError):
                    self.card(command, body)
        with self.assertRaises(ValueError):
            self.card("https://example.invalid/rates", b"[]")
