from datetime import datetime
from io import BytesIO
import json
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from welcomepi import portal
from welcomepi.attendance import station_request
from welcomepi.config import Settings
from welcomepi.station import StationConnection
from welcomepi.data import RailsData
from welcomepi.state import UTC


class PortalCards(TestCase):
    now = datetime(2026, 11, 23, 3, tzinfo=UTC)

    def card(self, command, body, **settings):
        opener = Mock()
        opener.open.return_value = BytesIO(body)
        with patch.object(portal, "build_opener", return_value=opener):
            source = RailsData(Mock(side_effect=AssertionError("Unexpected database access")), **settings)
            rows = source.information(command, self.now)
        request, = opener.open.call_args.args
        self.assertEqual(request.get_header("Accept"), "application/json")
        self.assertEqual(request.get_header("Cache-control"), "no-cache")
        self.assertGreater(opener.open.call_args.kwargs["timeout"], 0)
        self.assertIsNone(request.get_header("Authorization"))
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

    def test_all_requests_use_the_configured_rails_uri(self):
        env = {"MLAB_URI": "mongodb://localhost/makerauth", "LEDGER_URI": "stub", "MQTT_HOST": "broker",
               "WELCOMEPI_RAILS_TOKEN": "station-token"}
        custom = "https://portal.example:8443/staging"
        for value, base in ((None, "https://members.manchestermakerspace.org"),
                            ("", "https://members.manchestermakerspace.org"), (custom + "/", custom)):
            with self.subTest(value=value), TemporaryDirectory() as folder:
                settings = Settings.load(env if value is None else {**env, "RAILS_URI": value})
                self.assertEqual(settings.mlab_uri, env["MLAB_URI"])
                for command, path in (("rates", "/api/invoice_options/signup"), ("eventbrite", "/eventbrite/events.json")):
                    self.assertEqual(self.card(command, b"[]", rails_uri=settings.rails_uri)[1], base + path)

                station = StationConnection(settings.reservation_token, folder, rails_uri=settings.rails_uri)
                snapshot = {"id": "station", "revision": 1, "scope": {"tools": {}, "shops": []}, "reservations": []}
                attendance = {"action": "check_in", "reservations": [{"resource": "Shop", "endAt": "2026-12-10T15:00:00Z"}],
                              "blocked": []}
                opener = Mock()
                opener.open.side_effect = [BytesIO(json.dumps(data).encode()) for data in (snapshot, [], [], attendance, attendance)]
                with patch("welcomepi.station.build_opener", return_value=opener), patch("welcomepi.attendance.build_opener", return_value=opener):
                    station.fetch(8)
                    station.display(8)
                    station.display(8, Mock(uid="1234"))
                    station_request(settings, "preview", "1234")
                    station_request(settings, "confirm", "1234", "confirmation")
                paths = ["station?hours=8", "reservations/display", "reservations/display", "reservations/preview", "reservations/confirm"]
                requests = [call.args[0] for call in opener.open.call_args_list]
                self.assertEqual([req.full_url for req in requests], [base + "/api/welcomepi/" + path for path in paths])
                for req in requests:
                    self.assertEqual(req.get_header("Authorization"), "Bearer station-token")

    def test_invalid_rails_base_urls_are_rejected_at_startup(self):
        env = {"MLAB_URI": "stub", "LEDGER_URI": "stub", "MQTT_HOST": "broker"}
        for uri in ("portal.example", "http://portal.example", "https://user:secret@portal.example",
                    "https://portal.example/?query=1", "https://portal.example/#fragment", "https://portal.example:bad"):
            with self.subTest(uri=uri), self.assertRaisesRegex(ValueError, "RAILS_URI"):
                Settings.load({**env, "RAILS_URI": uri})

    def test_palette_uses_public_endpoint_and_rejects_invalid_colors(self):
        with patch.object(portal, "read_json", return_value={"24": "#dca738"}) as get:
            palette = portal.shop_colors("https://example.test/staging")
            get.assert_called_once_with("https://example.test/staging/api/public/shop_colors")
            self.assertEqual((palette["1"], palette["24"]), ("#a4bdfc", "#dca738"))
        for invalid in ({}, {"1": "orange"}, {"secret": "#000000"}, []):
            with self.subTest(invalid=invalid), patch.object(portal, "read_json", return_value=invalid):
                with self.assertRaises(ValueError):
                    portal.shop_colors("https://example.test")

    def test_empty_and_unavailable_are_distinct(self):
        for command in ("eventbrite", "rates"):
            self.assertEqual(self.card(command, b"[]")[0], [])
            for body in (b"not JSON", b'{"error":"unavailable"}', b" " * (portal.MAX_RESPONSE + 1)):
                with self.assertRaises(ValueError):
                    self.card(command, body)
        with self.assertRaises(ValueError):
            self.card("https://example.invalid/rates", b"[]")
