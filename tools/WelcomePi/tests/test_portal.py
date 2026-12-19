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
        self.assertTrue(request.get_header("User-agent").startswith("Mozilla/5.0 (compatible; WelcomePi/"))
        for name, value in settings.get("custom_headers", ()):
            self.assertEqual(request.get_header(name.capitalize()), value)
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
               "WELCOMEPI_RAILS_TOKEN": "station-token",
               "WELCOMEPI_RAILS_HTTP_HEADERS": "X-Site: Manchester, X-Kiosk: entrance:two"}
        custom = "https://portal.example:8443/staging"
        for value, base in ((None, "https://members.manchestermakerspace.org"),
                            ("", "https://members.manchestermakerspace.org"), (custom + "/", custom)):
            with self.subTest(value=value), TemporaryDirectory() as folder:
                settings = Settings.load(env if value is None else {**env, "RAILS_URI": value})
                self.assertEqual(settings.mlab_uri, env["MLAB_URI"])
                for command, path in (("rates", "/api/invoice_options/signup"), ("eventbrite", "/eventbrite/events.json")):
                    _, url = self.card(command, b"[]", rails_uri=settings.rails_uri,
                                       custom_headers=settings.rails_http_headers)
                    self.assertEqual(url, base + path)

                station = StationConnection(settings.reservation_token, folder, rails_uri=settings.rails_uri,
                                            custom_headers=settings.rails_http_headers)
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
                    self.assertEqual(req.get_header("User-agent"), portal.USER_AGENT)
                    self.assertEqual(req.get_header("X-site"), "Manchester")
                    self.assertEqual(req.get_header("X-kiosk"), "entrance:two")

    def test_custom_headers_are_private_per_configuration_and_can_include_commas_and_colons(self):
        env = {"MLAB_URI": "stub", "LEDGER_URI": "stub", "MQTT_HOST": "broker"}
        self.assertEqual(Settings.load(env).rails_http_headers, ())
        self.assertEqual(Settings.load({**env, "WELCOMEPI_RAILS_HTTP_HEADERS": "  "}).rails_http_headers, ())
        headers = '["X-Station-Key: private:key,part2", "user-agent: WelcomePi/Test"]'
        settings = Settings.load({**env, "WELCOMEPI_RAILS_HTTP_HEADERS": headers})
        self.assertNotIn("private:key", repr(settings))
        req = portal.rails_request(settings.rails_uri, settings.rails_http_headers)
        self.assertEqual(req.get_header("X-station-key"), "private:key,part2")
        self.assertEqual(req.get_header("User-agent"), "WelcomePi/Test")
        self.assertIsNone(portal.rails_request(settings.rails_uri).get_header("X-station-key"))

    def test_invalid_header_configuration_never_echoes_secrets(self):
        env = {"MLAB_URI": "stub", "LEDGER_URI": "stub", "MQTT_HOST": "broker"}
        for invalid in ("no-pair", ":secret", "X-H:", "Bad Key:secret", "X-Test:secret\r\nOther:1",
                        '["X-Test:secret", 1]', "x-a:secret,X-A:other", "AUTHORIZATION:secret",
                        "Host:secret", "Content-Length:123", "Transfer-Encoding:chunked"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "WELCOMEPI_RAILS_HTTP_HEADERS") as err:
                Settings.load({**env, "WELCOMEPI_RAILS_HTTP_HEADERS": invalid})
            self.assertNotIn("secret", str(err.exception))

    def test_invalid_rails_base_urls_are_rejected_at_startup(self):
        env = {"MLAB_URI": "stub", "LEDGER_URI": "stub", "MQTT_HOST": "broker"}
        for uri in ("portal.example", "http://portal.example", "https://user:secret@portal.example",
                    "https://portal.example/?query=1", "https://portal.example/#fragment", "https://portal.example:bad"):
            with self.subTest(uri=uri), self.assertRaisesRegex(ValueError, "RAILS_URI"):
                Settings.load({**env, "RAILS_URI": uri})

    def test_palette_uses_public_endpoint_and_rejects_invalid_colors(self):
        with patch.object(portal, "read_json", return_value={"24": "#dca738"}) as get:
            headers = (("X-Check", "palette"),)
            palette = portal.shop_colors("https://example.test/staging", headers)
            get.assert_called_once_with("https://example.test/staging/api/public/shop_colors", headers)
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
