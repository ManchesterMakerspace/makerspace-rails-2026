from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

from PIL import Image

from welcomepi.app import Kiosk
from welcomepi.config import Settings
from welcomepi.floorplan import FloorPlan, capture_tick
from welcomepi.floorplan_render import draw_floorplan, layout
from welcomepi.floorplan_svg import DEFAULT_MAP, RoomMap
from welcomepi.inputs import start_mqtt
from welcomepi.mqtt_receipt import MessagePreview
from welcomepi.state import Screen, UTC


ENV = {"MLAB_URI": "test", "LEDGER_URI": "test", "MQTT_HOST": "test"}
NOW = datetime(2026, 12, 7, 18, tzinfo=UTC)
URL = b"https://cam.example.org/entry.jpg"


def receipt(topic, tick, retained=False):
    return MessagePreview(topic, "", NOW + timedelta(seconds=tick), tick, retained)


class EditableMap(unittest.TestCase):
    SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="10 10 200 100"
                  data-portrait-viewbox="10 10 100 200">
      <g id="rooms" fill="none">
        <polygon id="Lab" points="20,20 100,20 20,100" />
      </g>
      <g data-portrait-offset="-100 100">
        <g data-rooms="true" fill="none">
          <rect id="Forge" x="120" y="20" width="80" height="80" fill="purple" data-aliases="Kiln1 Kiln2" />
        </g>
        <text data-room="Forge" x="160" y="60">Hot shop</text>
        <path d="M120 35h80" stroke="blue" stroke-width="2" />
      </g>
    </svg>"""

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name, "Station map.svg")
        self.settings = Settings.load(dict(ENV, WELCOMEPI_FLOORPLAN_SVG_PATH=str(self.path)))

    def test_boot_snapshot_shared_by_mqtt_masks_labels_and_walls_until_restart(self):
        self.path.write_text(self.SVG)
        with patch("welcomepi.floorplan_svg.ET.parse", wraps=ET.parse) as read:
            plan = FloorPlan(self.settings, 0)
            read.assert_called_once_with(self.path)
            self.path.write_text(self.SVG.replace("Forge", "Studio").replace("Hot shop", "New room")
                                 .replace('width="80"', 'width="40"'))
            self.assertTrue(plan.sensor(receipt("floorplan/LAB/x", 10), b"red"))
            self.assertTrue(plan.sensor(receipt("floorplan/probe", 11), b'{"room":"Hot shop","value":100}'))
            self.assertEqual(plan.target("aiqueue/KiLn2/SoftMotion", ""), ("Forge", False))
            self.assertEqual(plan.artwork.landscape.rooms[1].label, "Hot shop")
            for size, pos in [((800, 400), (120, 20)), ((400, 800), (20, 120))]:
                base, _, zones, scale, _ = layout(plan.artwork, *size)
                self.assertAlmostEqual(zones["Forge"].mask.width - 1, 80 * scale, delta=1)
                frame = draw_floorplan(size, (0, 0, 0, 0), plan, True, 12)

                def pixel(x, y):
                    return frame.getpixel(((size[0] - base.width) // 2 + round((x - 10) * scale),
                                           (size[1] - base.height) // 2 + round((y - 10) * scale)))

                self.assertEqual(pixel(30, 30), (255, 0, 0))
                self.assertNotEqual(pixel(85, 85), (255, 0, 0))
                self.assertEqual(pixel(pos[0] + 20, pos[1] + 10), (0, 128, 0))
                self.assertEqual(pixel(pos[0] + 20, pos[1] + 15), (0, 0, 255))
            read.assert_called_once_with(self.path)

        restarted = FloorPlan(self.settings, 20)
        self.assertIsNone(restarted.artwork.match_room("Forge"))
        self.assertEqual(restarted.artwork.match_room("New room"), "Studio")
        _, _, zones, scale, _ = layout(restarted.artwork, 400, 800)
        self.assertAlmostEqual(zones["Studio"].mask.width - 1, 40 * scale, delta=1)

    def test_map_override_is_independent_of_workshop_strip_and_falls_back(self):
        self.assertEqual(Settings.load(ENV).room_map_path, DEFAULT_MAP)
        self.assertEqual(Settings.load(dict(ENV, WELCOMEPI_FLOORPLAN_SVG_PATH="")).room_map_path, DEFAULT_MAP)
        self.assertEqual(Settings.load(dict(ENV, WELCOMEPI_FLOORPLAN_SVG_PATH=self.path.name)).room_map_path,
                         DEFAULT_MAP.with_name(self.path.name))
        self.assertEqual(self.settings.floorplan_svg_path, Settings.load(ENV).floorplan_svg_path)
        for data in (None, "<svg", self.SVG.replace("20,100", "nan,100"),
                     self.SVG.replace("Kiln1", "LAB"), self.SVG.replace('width="80"', 'width="900"'),
                     self.SVG.replace('<g id="rooms"', '<g transform="translate(8 0)" id="rooms"')):
            if data:
                self.path.write_text(data)
            with self.assertLogs("welcomepi.occupancy.artwork", "ERROR"):
                self.assertEqual(RoomMap.load(self.path).match_room("Garage2"), "Garage")
        with patch("welcomepi.floorplan_svg.DEFAULT_MAP", self.path), \
                self.assertLogs("welcomepi.occupancy.artwork", "ERROR"):
            plan = FloorPlan(self.settings, 0)
        self.assertIsNone(plan.artwork)
        self.assertFalse(plan.sensor(receipt("floorplan/Lobby", 5), b"on"))


class RoomActivity(unittest.TestCase):
    def setUp(self):
        self.settings = Settings.load(dict(ENV, LOCATION_NAME="Lobby,garage",
                                           WELCOMEPI_FLOORPLAN_ON_IDLE="true", SNAPSHOT_TOPIC="aiqueue"))
        self.plan = FloorPlan(self.settings, 0)
        self.screen = Screen(0)

    def test_configuration_and_independent_timers(self):
        config = Settings.load(ENV)
        self.assertFalse(config.floorplan_on_idle or config.floorplan_idle_snapshots)
        self.assertEqual((config.floorplan_idle_minutes, config.floorplan_occupancy_minutes,
                          config.floorplan_snapshot_fade_minutes), (10, 5, 5))
        custom = dict(ENV, WELCOMEPI_FLOORPLAN_IDLE_SNAPSHOTS="yes")
        for key in ("WELCOMEPI_FLOORPLAN_IDLE_MINUTES", "WELCOMEPI_FLOORPLAN_OCCUPANCY_MINUTES",
                    "WELCOMEPI_FLOORPLAN_SNAPSHOT_FADE_MINUTES"):
            with self.assertRaisesRegex(ValueError, key):
                Settings.load({**ENV, key: "0"})
            custom[key] = "2"
        config = Settings.load(custom)
        self.assertTrue(config.floorplan_idle_snapshots)
        self.assertEqual((config.floorplan_idle_minutes, config.floorplan_occupancy_minutes,
                          config.floorplan_snapshot_fade_minutes), (2, 2, 2))
        plan = FloorPlan(config, 0)
        plan.tap(130)
        plan.tick(self.screen, 131)
        self.assertEqual(self.screen.page, "board")

    def test_numbered_targets_and_body_fallback(self):
        for name, room in [("woodSHOP2", "Woodshop"), ("Woodshop12", "Woodshop"),
                           ("northGarage2", "Garage"), ("3dPrinters", "3dPrinters"),
                           ("Machine2Shop", "MachineShop"), ("Front Door", "FrontDoorway"),
                           ("DStairs", "DStairs"), ("Backlot3", "Backlot3"),
                           ("Backlot12", None), ("Backlot4", None), ("unknown", None)]:
            self.assertEqual(self.plan.artwork.match_room(name), room)
        plan = self.plan
        plan.camera(receipt("aiqueue/unknown/motion", 2), b"http://Garage:secret@host/Laser2.jpg?room=Pool", False)
        plan.camera(receipt("aiqueue/Backlot1/motion", 3), b"http://host/Backlot3.jpg", False)
        self.assertEqual(set(plan.pending), {"Laser", "Backlot1"})
        self.assertFalse(plan.local)
        plan.sensor(receipt("floorplan/probe", 10), b'{"room":"Lobby","value":72}')
        self.assertEqual(plan.lamps["Lobby"].opacity, 72)
        self.assertTrue(plan.local)
        self.assertTrue(plan.sensor(receipt("floorplan/motion", 12), b"Woodshop2"))
        self.assertEqual(plan.lamps["Woodshop"].opacity, 100)
        self.assertTrue(plan.sensor(receipt("floorplan/motion", 13), b'{"room":"north Machine Shop"}'))
        self.assertEqual(plan.lamps["MachineShop"].opacity, 100)
        probe = receipt("floorplan/probe/motion", 13)
        self.assertTrue(plan.sensor(probe, b'{"room":"Kitchen","motion":true}'))
        self.assertEqual(plan.lamps["Kitchen"].opacity, 100)
        self.assertTrue(plan.sensor(probe, b'{"room":"Kitchen","motion":false}'))
        self.assertIsNone(plan.lamps["Kitchen"].color)
        self.assertFalse(plan.sensor(probe, b'{"room":"Kitchen","motion":"unknown"}'))
        plan.camera(receipt("aiqueue/unknown/snapshot", 14), b"https://host/photo?room=Garage2", False)
        self.assertIn("Garage", plan.pending)
        plan.camera(receipt("aiqueue/unknown/snapshot", 15), b"https://Pool:secret@host/photo?sign=Classroom", False)
        self.assertNotIn("Pool", plan.pending)
        self.assertNotIn("Classroom", plan.pending)

    def test_color_priority_and_decay_are_separate_from_occupancy(self):
        plan = self.plan
        plan.sensor(receipt("floorplan/Lobby/red", 480), b"red")
        plan.sensor(receipt("floorplan/Lobby/other", 500), b"90")
        plan.decay(540)
        lamp = plan.lamps["Lobby"]
        self.assertEqual((lamp.color, lamp.opacity), ("red", 90))
        plan.sensor(receipt("floorplan/Lobby/red", 545), b"off")
        self.assertEqual((lamp.color, lamp.opacity), ("green", 90))
        plan.tick(self.screen, 600)
        self.assertEqual(self.screen.page, "floorplan")
        for tick in (600, 660, 720):
            plan.decay(tick)
        self.assertIsNone(lamp.color)
        plan.sensor(receipt("floorplan/Pool/x", 799), b"on")
        plan.tick(self.screen, 799)
        self.assertEqual(self.screen.page, "floorplan")
        plan.tick(self.screen, 800)
        self.assertEqual(self.screen.page, "board")

    def test_live_camera_occupancy_and_active_card_precedence(self):
        self.screen.show_information("rates", "CC", 560)
        self.plan.camera(receipt("aiqueue/Garage2/SoftMotion", 600), URL, False)
        self.plan.tick(self.screen, 600)
        self.assertEqual(self.screen.page, "rates")
        self.screen.show("board", 605)
        self.plan.tick(self.screen, 605)
        self.assertEqual(self.screen.page, "floorplan")
        self.assertFalse(self.plan.photos_visible(self.screen))
        self.screen.show_information("floorplan", "DD", 610)
        self.assertTrue(self.plan.photos_visible(self.screen))
        for at in range(610, 1811, 240):
            self.plan.sensor(receipt("floorplan/Lobby/motion", at), b"on")
            self.screen.tick(at, NOW)
            self.plan.tick(self.screen, at)
            self.assertEqual(self.screen.page, "floorplan")
            self.assertEqual(self.screen.info_uid, "DD")
        self.screen.tick(16000, NOW)
        self.plan.sensor(receipt("floorplan/Lobby/motion", 16001), b"on")
        self.plan.tick(self.screen, 16001)
        self.assertEqual(self.screen.page, "sleep")

    def test_capture_time_and_retained_replay(self):
        message = receipt("aiqueue/Garage/motion", 600, True)
        self.assertIsNone(capture_tick(message, URL))
        self.plan.camera(message, URL, False)
        self.assertFalse(self.plan.pending)
        self.plan.camera(message, URL + b",2026-12-07 13:05:00 EST", False)
        self.assertFalse(self.plan.pending)
        self.plan.camera(message, URL + b" 2026-12-07 13:09:00 EST", False)
        self.assertEqual(self.plan.latest["Garage"].tick, 540)
        self.plan.sensor(receipt("floorplan/Lobby/motion", 600, True), b"on")
        self.plan.tick(self.screen, 600)
        self.assertEqual(self.screen.page, "board")
        self.plan.tick(self.screen, 840)
        self.assertFalse(self.plan.pending)

    def test_camera_occupancy_and_fade_expire_independently_from_capture(self):
        for occupancy, fade in [(5, 1), (1, 5)]:
            plan = FloorPlan(Settings.load(dict(ENV, LOCATION_NAME="Garage", WELCOMEPI_FLOORPLAN_ON_IDLE="yes",
                                                WELCOMEPI_FLOORPLAN_OCCUPANCY_MINUTES=str(occupancy),
                                                WELCOMEPI_FLOORPLAN_SNAPSHOT_FADE_MINUTES=str(fade))), 0)
            plan.camera(receipt("aiqueue/Garage2/SoftMotion", 600), URL + b",2026-12-07T18:08:00Z", False)
            plan.tick(self.screen, 600)
            self.assertEqual(self.screen.page, "floorplan" if occupancy == 5 else "board")
            self.assertEqual("Garage" in plan.pending, fade == 5)
            plan.tick(self.screen, 780)
            self.assertFalse(plan.pending)
            self.assertEqual(self.screen.page, "board")

    def test_open_idle_map_can_switch_to_visible_photos_and_closes_when_last_source_clears(self):
        config = Settings.load(dict(ENV, LOCATION_NAME="Garage", WELCOMEPI_FLOORPLAN_ON_IDLE="true",
                                    WELCOMEPI_FLOORPLAN_IDLE_MINUTES="1", WELCOMEPI_FLOORPLAN_IDLE_SNAPSHOTS="yes"))
        plan = FloorPlan(config, 0)
        plan.sensor(receipt("floorplan/Garage/motion", 40), b"1")
        plan.tick(self.screen, 60)
        self.assertEqual(self.screen.page, "floorplan")
        self.assertTrue(plan.photos_visible(self.screen))
        plan.sensor(receipt("floorplan/Garage/motion", 61), b"off")
        plan.tick(self.screen, 61)
        self.assertEqual(self.screen.page, "board")

    def shot(self, name, tick, color):
        message = receipt("aiqueue/" + name + "/SoftMotion", tick)
        self.plan.camera(message, URL, True)
        self.plan.complete(message.order, Image.new("RGB", (60, 40), color) if color else None, tick)
        return message

    def test_room_label_has_antialiased_outline_and_transparent_gaps(self):
        for size in [(1280, 720), (720, 1280)]:
            with self.subTest(size=size):
                _, ink, _, scale, _ = layout(self.plan.artwork, *size)
                # The Woodshop label sits in a clear area with no wall lines.
                label = ink.crop(tuple(round(unit * scale) for unit in (6, 24, 62, 38)))
                label = label.crop(label.getbbox())
                alpha = label.getchannel("A").histogram()
                self.assertGreater(alpha[0], label.width * label.height * .1)
                self.assertGreater(sum(alpha[1:255]), 0)
                colors = label.getcolors(label.width * label.height)
                self.assertIn((255, 255, 255, 255), {color for _, color in colors})

    def test_partial_overlap_opaque_fade_and_failure_clear(self):
        self.shot("Backlot2", 0, "blue")
        self.shot("Backlot1", 60, "red")
        for w, h in [(960, 540), (540, 960)]:
            base, _, _, scale, _ = layout(self.plan.artwork, w, h)
            left, top = 8 + (w - base.width) // 2, 10 + (h - base.height) // 2
            def pixel(x, y, photos=True):
                frame = draw_floorplan((w + 16, h + 20), (8, 10, 8, 10), self.plan, photos, 210)
                return frame.getpixel((left + round(scale*x), top + round(scale*y)))
            self.assertEqual(pixel(116, 20), (178, 178, 255))
            self.assertEqual(pixel(175, 20), (255, 127, 127))
            self.assertEqual(pixel(175, 20, False), (0, 128, 0))
            self.assertNotEqual(pixel(112, 80), (178, 178, 255))
        self.shot("Backlot1", 210, None)
        self.assertEqual(pixel(175, 20), (0, 128, 0))
        self.assertEqual(pixel(116, 20), (178, 178, 255))

    def test_stale_completion_and_delayed_camera_timestamp(self):
        older = self.shot("Garage2", 5, "red")
        self.shot("GarageAm", 6, None)
        self.plan.complete(older.order, Image.new("RGB", (1, 1), "red"), 7)
        self.plan.camera(receipt("aiqueue/Garage/motion", 9), URL + b",2026-12-07T18:00:03Z", False)
        self.assertIsNone(self.plan.layers["Garage"][1])
        self.assertFalse(self.plan.pending)
        self.shot("Garage", 10, "green")
        self.plan.complete(older.order, None, 11)
        self.assertIsNotNone(self.plan.layers["Garage"][1])
        self.plan.tick(self.screen, 310)
        self.assertFalse(self.plan.layers)

    def test_mqtt_downloads_share_qr_fetch_and_coalesce_busy_zones(self):
        k = Kiosk(self.settings, Mock(), Mock(), Mock(output=None), clock=lambda: 4, wall=lambda: NOW)
        self.addCleanup(k.close)
        k.refresh_feeds = Mock()
        with patch("welcomepi.inputs.mqtt.Client") as factory:
            factory.return_value.loop_start.return_value = 0
            client = start_mqtt(self.settings, k.emit, k.stats)

        def send(room, payload):
            msg = SimpleNamespace(topic=f"aiqueue/{room}/SoftMotion", payload=payload, retain=False)
            with patch("welcomepi.inputs.time.monotonic", return_value=4):
                client.on_message(client, None, msg)

        def drain():
            while not k.events.empty():
                k.handle(k.events.get_nowait())

        photo = Image.new("RGB", (900, 600), "blue")
        with patch("welcomepi.app.load_snapshot", side_effect=[(photo, "stamp"), (photo.copy(), "stamp"),
                                                               ValueError("bad image")]) as load:
            send("Garage2", URL)
            k.snapshot_work.submit(lambda: None).result(5)
            drain()
            self.assertEqual(k.pending_photo.image.size, (900, 600))
            self.assertEqual(k.floorplan.layers["Garage"][1].width, 640)
            send("Lobby", URL + b"?1")
            send("Lobby", URL + b"?2")
            drain()
            k.tick()
            k.map_work.submit(lambda: None).result(5)
            drain()
            self.assertEqual(load.call_args.args[0], URL + b"?2")
            self.assertIsNotNone(k.floorplan.layers["Lobby"][1])
            send("GarageAm", URL + b"?3")
            drain()
            k.tick()
            k.map_work.submit(lambda: None).result(5)
            drain()
            self.assertIsNone(k.floorplan.layers["Garage"][1])
            self.assertIs(k.pending_photo.image, photo)
            self.assertEqual(load.call_count, 3)
