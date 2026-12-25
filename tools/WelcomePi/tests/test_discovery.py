from dataclasses import replace
from datetime import datetime, timedelta
from io import BytesIO
import json
from pathlib import Path
from threading import Event
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs

import mongomock
from PIL import Image, ImageDraw

from deploy import release
from welcomepi.blueprint import Blueprint, layout, lines
from welcomepi.data import RailsData
from welcomepi.discovery import FULL, FLOORS, Tool, Place, bounds, catalog, choose, geometry, locate
from welcomepi.ledger import LedgerData
from welcomepi.portal import FALLBACK_COLORS
from welcomepi.state import Identity, UTC
from welcomepi.tool_card import Card, names, paginate
from welcomepi.tool_delivery import deliver, illustration
from welcomepi.tool_tour import make_card


ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 3, 9, 4, 1, tzinfo=UTC)
TOOL = Tool("wheel", "Pottery Wheel", "Ceramics", "#53bfa1", Place("1"))
CODE = Image.new("RGB", (140, 140), "white")
SECRET = "PRIVATE-LOCK-6518"


class Catalog(unittest.TestCase):
    def setUp(self):
        self.db = mongomock.MongoClient().rails
        self.db.shops.insert_many([
            dict(_id="x", name="Studio", floor_name="B", color_id="4", requestor_annotation="Use the bell"),
            dict(_id="y", name="Closed", disabled=True),
            dict(_id="z", name="Lab", out_of_service=True)])
        self.db.tools.insert_many([
            dict(_id="a", shop_id="x", name="Wheel", notes=SECRET, photos=[{"file": SECRET}],
                 prerequisite_ids=["b", "c", "d", "unknown"], location_id="shelf"),
            dict(_id="b", shop_id="z", name="Intro", open=True, out_of_service=True, requestor_annotation="Boots"),
            dict(_id="c", shop_id="y", name="Hidden shop tool"),
            dict(_id="d", shop_id="x", name="Hidden", disabled=True)])
        self.db.locations.insert_many([dict(_id="shelf", shop_id="x", parent_id="cabinet"),
                                       dict(_id="cabinet", shop_id="x", floor_name="2", name=SECRET,
                                            shape_points=[dict(x=10, y=12), dict(x=25, y=12), dict(x=10, y=42)])])

    def test_projection_and_rendering_never_read_notes_or_contact_details(self):
        actual = []
        find = self.db.tools.find

        def capture(query, projection):
            actual.extend(find(query, projection))
            self.assertNotIn("notes", projection)
            self.assertNotIn("photos", projection)
            return actual

        with patch.object(self.db.tools, "find", side_effect=capture), patch("logging.Logger._log") as log, \
                patch.object(ImageDraw.ImageDraw, "text", autospec=True) as draw:
            a, b = catalog(self.db, NOW, {"4": "#ffeedd"})
            Card(a, (CODE, True), (530, 690)).page(0, 90)
            self.assertNotIn(SECRET, repr((actual, a, b, draw.call_args_list, log.call_args_list)))
        self.assertEqual((a.prerequisites, a.annotation, a.color), (("Intro",), "Use the bell", "#ffeedd"))
        self.assertEqual((b.annotation, b.open, b.outage), ("Boots", True, "Tool and shop out of service"))
        self.assertEqual((a.place.floor, a.place.approximate, a.place.marker), ("2", True, (15, 22)))
        self.assertEqual(b.place.box, FULL)

    def test_tagged_managers_and_active_signed_assignments(self):
        for i in range(8):
            self.db.members.insert_one(dict(_id=i, firstname="Member", lastname=str(i),
                role=["admin", "board_member", "resource_manager"][i] if i < 3 else "member",
                resource_manager_shop_ids=["x"], email=SECRET,
                status="pending" if i == 3 else "expired" if i == 5 else "activeMember",
                member_contract_signed_date=NOW if i != 6 else None,
                expirationTime=int(NOW.timestamp() + (0 if i == 7 else 3600)) * 1000))
            self.db.checkout_approvers.insert_one(dict(member_id=i, shop_ids=["x"] if i in (0, 3) else [],
                                                       tool_ids=["a"] if i >= 3 else []))
        a, b = catalog(self.db, NOW, FALLBACK_COLORS)
        self.assertTrue(a.assigned)
        self.assertEqual(a.managers, (("Member", "0"), ("Member", "1"), ("Member", "2")))
        self.assertEqual(a.approvers, (("Member", "3"), ("Member", "4")))
        self.assertFalse(b.assigned)
        self.assertEqual((b.managers, b.approvers), ((), ()))
        self.assertNotIn(SECRET, repr(a))

    def test_weight_is_per_tool_without_replacement(self):
        a, b = catalog(self.db, NOW, FALLBACK_COLORS)
        a = replace(a, assigned=True)
        with patch("welcomepi.discovery.random.choices", return_value=[a]) as draw:
            self.assertIs(choose([a, b], set()), a)
            draw.assert_called_once_with([a, b], weights=[3, 1])
        self.assertEqual(choose([a, b], {"a"}), b)
        self.assertIsNone(choose([a, b], {"a", "b"}))


class MapAndCard(unittest.TestCase):
    def test_actual_package_contains_unchanged_rasterizable_rails_plans(self):
        paths = [ROOT / "pi0/check.py", ROOT / "requirements.txt", *(ROOT / "welcomepi").glob("*.py"),
                 *(ROOT / "welcomepi").glob("*.svg")]
        packed = release.pack({p.relative_to(ROOT).as_posix(): p.read_bytes() for p in paths})
        files = release.unpack(packed, release.digest(packed))
        self.assertEqual(files["welcomepi/floorplan.svg"], (ROOT / "welcomepi/floorplan.svg").read_bytes())
        for floor in FLOORS:
            name = f"floor-{floor}.svg"
            self.assertEqual(files["welcomepi/" + name].replace(b"\r\n", b"\n"),
                             (ROOT.parents[1] / "app/assets/images/shopFloorPlans" / name)
                             .read_bytes().replace(b"\r\n", b"\n"))
            self.assertTrue(lines(floor).getbbox())
            self.assertIs(lines(floor), lines(floor))

    def test_pin_polygon_edges_missing_cycles_and_floor_overrides(self):
        rows = {"cab": dict(x_pct=99, y_pct=1, floor_name="B"),
                "shelf": dict(parent_id="cab"), "drawer": dict(parent_id="shelf"),
                "other": dict(x_pct=5, y_pct=40), "cycle": dict(parent_id="cycle")}
        place = locate("1", rows, "drawer")
        self.assertEqual((place.marker, place.floor, place.approximate), ((99, 1), "B", True))
        self.assertEqual((place.shop_box, place.box), ((70, 0, 100, 30), (85, 0, 100, 15)))
        self.assertEqual(locate("1", rows, "cycle").status, "Shop location only")
        self.assertEqual(locate("2", {}, None).status, "Location unavailable")
        self.assertEqual(geometry(dict(x_pct=0, y_pct=100, shape_points=[{"x": 0, "y": 1}])), ((0, 100),))
        self.assertEqual(bounds(((20, 10), (60, 9), (19, 45)), 30), (14, 4, 65, 50))
        self.assertEqual(geometry(dict(x_pct=101, y_pct=0)), ())

    def test_zoom_and_color_match_in_both_orientations(self):
        place = Place("B", (((10, 10), (60, 10), (60, 60)),), ((35, 20),))
        blueprint = Blueprint(replace(TOOL, place=place))
        self.assertEqual(blueprint.camera(4), FULL)
        self.assertEqual(blueprint.camera(6), place.shop_box)
        self.assertEqual(blueprint.camera(7.5), place.box)
        self.assertNotEqual(blueprint.start.tobytes(), blueprint.lit.tobytes())
        for size in ((1280, 720), (720, 1280)):
            viewport, card, pos = layout(size)
            self.assertTrue(pos[0] >= viewport[0] or pos[1] >= viewport[1])
            image, (x, y) = blueprint.frame(viewport, place.box, explore=True)
            self.assertEqual(image.size, viewport)
            self.assertTrue(0 < x < viewport[0] and 0 < y < viewport[1])
        self.assertEqual(Blueprint(TOOL).located, 6)

    def test_contacts_shorten_progressively_then_paginate_without_losing_content(self):
        people = (("Alexandra", "Bennett"), ("Christopher", "Morgan"))
        self.assertEqual(names(people, 1), "Alexandra B.  •  Christopher M.")
        self.assertEqual(names(people, 2), "Alexandra  •  Christopher")
        tool = replace(TOOL, description="Throw pots.", managers=people, approvers=people)
        normal = paginate(tool, 500, 270, 17)
        self.assertIn("Alexandra Bennett", repr(normal.pages))
        self.assertIn("Christopher Morgan", repr(normal.pages))
        compact = paginate(tool, 250, 95, 17)
        self.assertNotIn("Morgan", repr(compact.pages))
        crowded = replace(tool, prerequisites=tuple(f"Course-{n}" for n in range(30)),
                          annotation="Bring a towel. " * 40, managers=people * 10, approvers=people * 15)
        rotating = paginate(crowded, 430, 190, 19)
        self.assertGreater(len(rotating.pages), 2)
        for page in rotating.pages:
            self.assertEqual(page[0][1], "Throw pots.")
        crowded = replace(crowded, description="Complete instructions. " * 80)
        card = Card(crowded, (CODE, True), (530, 690))
        result = " ".join(text for page in card.detail.pages for _, text in page)
        self.assertEqual(result.count("Complete instructions."), 80)
        self.assertEqual(result.count("Bring a towel."), 40)
        self.assertEqual(result.count("Alexandra"), 25)
        for course in crowded.prerequisites:
            self.assertIn(course, result)
        for i in range(len(card.detail.pages)):
            self.assertEqual(card.page(i, 80).size, card.size)


class Delivery(unittest.TestCase):
    def test_failed_photo_render_retains_the_public_qr(self):
        with patch("welcomepi.tool_card.ImageOps.contain", side_effect=ValueError), \
                patch("welcomepi.tool_tour.public_code", return_value=(CODE, True)) as fallback:
            media, _ = make_card(TOOL, "https://portal.example", (530, 690), (CODE, False))
            self.assertTrue(media[1])
            fallback.assert_called_once_with("https://portal.example", "wheel", ())

    def test_daily_gallery_only_and_rails_shortcode_qr(self):
        base = "https://portal.example"
        headers = (("X-Kiosk", "lobby"),)
        url = "/api/tool/wheel/public"
        path = url + "/photo/3bae1646-a219-4ba9-9c7b-04872928a666"
        raw = BytesIO()
        CODE.save(raw, "JPEG")
        with patch("welcomepi.tool_delivery.fetch", side_effect=[
                f'<img class="tool-photo" src="{path}">'.encode(), raw.getvalue()]) as fetch:
            self.assertFalse(illustration(base, "wheel", headers)[1])
            requests = [c.args[0] for c in fetch.call_args_list]
            self.assertEqual([r.full_url for r in requests], [base + url + ".html", base + path])
            for request in requests:
                self.assertEqual(request.get_header("X-kiosk"), "lobby")
                self.assertIn("WelcomePi/", request.get_header("User-agent"))
                self.assertIsNone(request.get_header("Authorization"))
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 8"><rect width="4" height="8"/></svg>'
        for page in (b"", b'<img class="tool-photo" src="https://other.example/file">',
                     f'<img class="tool-photo" src="{path}">'.encode()):
            with patch("welcomepi.tool_delivery.fetch", side_effect=lambda dest, *args:
                       svg if dest.full_url.endswith(".svg") else page) as fetch:
                image, code = illustration(base, "wheel", headers)
                self.assertTrue(code)
                self.assertEqual(image.size, (640, 640))
                self.assertEqual(fetch.call_args.args[0].full_url, base + url + ".svg")
                self.assertEqual(fetch.call_args.args[0].get_header("X-kiosk"), "lobby")
                self.assertTrue(all(c.args[0].full_url.startswith(base + url) for c in fetch.call_args_list))
        with patch("welcomepi.tool_delivery.fetch", side_effect=TimeoutError), \
                patch("welcomepi.tool_delivery.qrcode.make", return_value=CODE) as make:
            self.assertTrue(illustration(base, "wheel")[1])
            make.assert_called_once_with(base + url + ".html")

    def setUp(self):
        self.db = mongomock.MongoClient().rails
        self.rails = RailsData(lambda: self.db)
        self.member = Identity("m", "card", "AA", "A", "member", int(NOW.timestamp() + 60) * 1000)
        self.rails.identity = Mock(return_value=self.member)
        self.db.slack_users.insert_one({"member_id": "m", "slack_id": "UDEMO"})
        self.ledger = LedgerData(None, self.rails, set(), "mock-token")
        self.slot = {"file_id": "F123", "upload_url": "https://files.slack.com/upload/signed"}
        self.responses = [{"channel": {"id": "D123"}}, self.slot, {"files": [{"id": "F123"}]}]

    def send(self, tool=TOOL):
        return deliver(self.rails, self.ledger, "https://portal.example", self.member, tool, CODE, lambda: NOW, Event())

    def test_only_completed_attachment_counts_and_instructions_depend_on_active_checkout(self):
        def response(request):
            if request.full_url == self.slot["upload_url"]:
                self.assertNotIn("Authorization", request.headers)
                self.assertTrue(request.data.startswith(b"\x89PNG"))
                return b"OK"
            self.assertEqual(request.headers["Authorization"], "Bearer mock-token")
            if request.full_url.endswith("completeUploadExternal"):
                self.comment = parse_qs(request.data.decode())["initial_comment"][0]
                self.assertIn("channel_id=D123", request.data.decode())
            return json.dumps(dict(ok=True, **next(self.replies))).encode()
        with patch("welcomepi.tool_delivery.fetch", side_effect=response):
            for delta in (-1, 0, 1):
                self.replies = iter(self.responses)
                self.db.tool_checkouts.replace_one({}, dict(member_id="m", tool_id="wheel",
                    expires_on=NOW.replace(hour=0, minute=0) + timedelta(days=delta)), upsert=True)
                self.assertTrue(self.send())
                self.assertIn("Ceramics • Pottery Wheel", self.comment)
                self.assertEqual("/tools/wheel/request-checkout" in self.comment, delta < 0)
            self.db.tool_checkouts.update_one({}, {"$set": {"revoked_at": NOW}})
            self.replies = iter(self.responses)
            self.assertTrue(self.send(replace(TOOL, open=True)))
            self.assertNotIn("Request checkout", self.comment)

    def test_wrong_recipient_host_missing_receipt_and_reassignment_fail_closed(self):
        with patch("welcomepi.tool_delivery.slack") as api, patch("welcomepi.tool_delivery.fetch") as upload:
            api.side_effect = [{"channel": {"id": "COTHER"}}]
            self.assertFalse(self.send())
            api.side_effect = [self.responses[0], dict(self.slot, upload_url="https://files.slack.com.other/file")]
            self.assertFalse(self.send())
            upload.assert_not_called()
            api.side_effect = self.responses[:2] + [{"files": []}]
            self.assertFalse(self.send())
            self.rails.identity.side_effect = [self.member, None]
            api.side_effect = self.responses
            self.assertFalse(self.send())
            self.assertEqual(api.call_args.args[1], "files.getUploadURLExternal")
