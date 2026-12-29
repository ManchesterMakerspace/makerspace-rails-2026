from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

from PIL import Image, ImageChops, ImageColor

from welcomepi import shop_strip
from welcomepi.app import Kiosk
from welcomepi import __main__ as entry
from welcomepi.config import Settings
from welcomepi.display import Output, TRANSPOSE
from welcomepi.inputs import start_mqtt, subscriptions
from welcomepi.mqtt_receipt import MessagePreview
from welcomepi.occupancy import Artwork, DEFAULT_SVG, LABEL, SVG, Occupancy, appearance
from welcomepi.render import DARK, LIGHT, lamp_strip
from welcomepi.state import INFORMATION_TITLES, Screen, UTC
from welcomepi.web_board import FULL_HD, encode_board


NOW = datetime(2026, 12, 3, 15, tzinfo=UTC)
ENV = {"MLAB_URI": "test", "LEDGER_URI": "test", "MQTT_HOST": "test"}


def floorplan(topic, payload, tick):
    message = MessagePreview.from_payload(topic, payload, NOW + timedelta(seconds=tick), tick)
    return "floorplan", message, payload, False


def write_lobby_variant(path, label):
    tree = ET.parse(DEFAULT_SVG)
    lobby, = (group for group in tree.iter(SVG + "g") if group.get(LABEL, "").partition("|")[0] == "lobby")
    lobby.set(LABEL, label)
    tree.write(path, encoding="utf-8")


class FilterAndPayload(unittest.TestCase):
    def test_sighup_requests_reload_and_keeps_service_running(self):
        handlers = {}
        def run(_settings, _display, stop, revision):
            self.assertEqual(revision(), 0)
            handlers[entry.signal.SIGHUP](None, None)
            self.assertEqual(revision(), 1)
            self.assertFalse(stop.is_set())
            handlers[entry.signal.SIGTERM](None, None)
            self.assertTrue(stop.is_set())
        with patch.object(entry.signal, "SIGHUP", 1, create=True), \
                patch.object(entry.signal, "signal", side_effect=handlers.__setitem__), \
                patch.object(entry.Settings, "load", return_value=Settings.load(ENV)), \
                patch.object(entry, "Display"), patch.object(entry, "kiosk_logging"), patch.object(entry, "run", run):
            entry.main()

    def test_artwork_paths_and_missing_override_at_startup(self):
        for value in ({}, {"FLOORPLAN_SVG_PATH": ""}):
            self.assertEqual(Settings.load(dict(ENV, **value)).floorplan_svg_path, DEFAULT_SVG)
        with TemporaryDirectory() as folder:
            default = Path(folder, DEFAULT_SVG.name)
            alternate = default.with_name("North Wing.svg")
            write_lobby_variant(alternate, "north|library")
            with patch("welcomepi.config.DEFAULT_SVG", default):
                cfg = Settings.load(dict(ENV, FLOORPLAN_SVG_PATH=alternate.name))
            self.assertEqual(cfg.floorplan_svg_path, alternate)
            self.assertEqual(Settings.load(dict(ENV, FLOORPLAN_SVG_PATH=str(alternate))).floorplan_svg_path, alternate)
            self.assertIn("north", [tile.names[0] for tile in Artwork.load(cfg.floorplan_svg_path).tiles])
            alternate.unlink()
            with self.assertLogs("welcomepi.occupancy.artwork", "ERROR") as errors:
                kiosk = Kiosk(cfg, Mock(), Mock(), Mock(output=None))
            self.addCleanup(kiosk.close)
            self.assertIn(str(alternate), errors.output[0])
            self.assertIn(str(DEFAULT_SVG), errors.output[0])
            self.assertIn("lobby", kiosk.occupancy.lamps)

    def test_missing_override_and_default_keep_kiosk_and_receipt_stats_available(self):
        with TemporaryDirectory() as folder:
            cfg = Settings.load(dict(ENV, FLOORPLAN_SVG_PATH=str(Path(folder, "missing.svg"))))
            with patch("welcomepi.occupancy.DEFAULT_SVG", Path(folder, DEFAULT_SVG.name)), \
                    self.assertLogs("welcomepi", "WARNING"):
                kiosk = Kiosk(cfg, Mock(), Mock(), Mock(output=None))
            self.addCleanup(kiosk.close)
            with self.assertLogs("welcomepi.occupancy", "WARNING") as log:
                kiosk.handle(floorplan("floorplan/wood", b"30", 1))
            self.assertIn("no workshop artwork loaded", log.output[0])
            self.assertIsNone(kiosk.lamps)
            html = kiosk.stats.stats_html()
            self.assertIn(b"Last floorplan message received</th><td>2026-12-03 10:00:01 EST", html)
            self.assertIn(b'floorplan/wood</th><td>2026-12-03 10:00:01 EST</td><td>30</td>', html)

    def test_payloads(self):
        for payload, expected in [(b" 0 ", (None, 0)), (b"OFF", (None, 0)), (b"Snow", (None, 0)),
                                  (b" on\n", ("green", 100)), (b"1", ("green", 1)), (b"78.5", ("green", 78.5)),
                                  (b"100", ("green", 100)), (b"RoyalBlue", ("royalblue", 100)),
                                  (b"-1", None), (b"101", None), (b"nan", None), (b"inf", None),
                                  (b"#999", None), (b"\xff", None), (b"no motion", None)]:
            with self.subTest(payload=payload):
                self.assertEqual(appearance(payload), expected)

    def test_location_activity_matches_configured_literals_and_integer_payloads(self):
        topic = "/sensors/WoOdShop3/motion"
        for value in ({}, {"LOCATION_NAME": " , | "}, {"LOCATION_NAME": "metal"}):
            self.assertFalse(Settings.load(dict(ENV, **value)).is_location_activity(topic, b"1"))
        for names in ("wood", "metal, WOOD | front", "front | wood, lobby"):
            cfg = Settings.load(dict(ENV, LOCATION_NAME=names))
            for payload in (b"1", b" 055\n", b"100"):
                self.assertTrue(cfg.is_location_activity(topic, payload))
            for payload in (b"", b"0", b"101", b"-1", b"1.0", b"1e1", b"on", b"red", b"\xff", b"9" * 5000):
                self.assertFalse(cfg.is_location_activity(topic, payload))

    def test_subtrees_retained_receipts_overlapping_routes_and_optional_grants(self):
        cfg = Settings.load(dict(ENV, FLOORPLAN_TOPICS="floorplan, /floorplan/#, lab/+/motion, cards"))
        self.assertEqual(cfg.floorplan_topics, ("floorplan/#", "/floorplan/#", "lab/+/motion/#",
                                               "/lab/+/motion/#", "cards/#", "/cards/#"))
        emit = Mock()
        with patch("welcomepi.inputs.mqtt.Client") as factory, patch("welcomepi.inputs.Timer"):
            client = factory.return_value
            client.subscribe.return_value = (0, 7)
            client.loop_start.return_value = 0
            start_mqtt(cfg, emit)
            client.on_connect(client, None, None, 0)
            topics = subscriptions(cfg)
            client.subscribe.assert_called_once_with(topics)
            with self.assertLogs("welcomepi.inputs", "ERROR"):
                client.on_subscribe(client, None, 7, [128 if f == "/floorplan/#" else 2 for f, _ in topics])
            emit.assert_called_once_with("subscribed", ("/floorplan/#",))
            for topic in ("floorplan", "/floorplan/woodshop3/mmwave", "lab/a/motion/wood"):
                emit.reset_mock()
                client.on_message(client, None, SimpleNamespace(topic=topic, retain=True, payload=b"ON"))
                kind, message, payload, location_activity = emit.call_args.args
                self.assertEqual((kind, message.topic, payload, location_activity), ("floorplan", topic, b"ON", False))
            emit.reset_mock()
            client.on_message(client, None, SimpleNamespace(topic="floorplan2/wood", retain=False, payload=b"on"))
            emit.assert_not_called()
            client.on_message(client, None, SimpleNamespace(topic="cards/insert", retain=True, payload=b"on"))
            self.assertEqual([c.args[0] for c in emit.call_args_list], ["floorplan", "resync"])
        with self.assertRaises(ValueError):
            Settings.load(dict(ENV, FLOORPLAN_TOPICS="broken/#/x"))
        with self.assertRaises(ValueError):
            Settings.load(dict(ENV, FLOORPLAN_DECAY_INTERVAL_SECONDS="0"))

    def test_empty_deliveries_skip_receipts_parsing_and_dispatch(self):
        cfg = Settings.load(dict(ENV, FLOORPLAN_TOPICS="floorplan,cards"))
        emit, stats = Mock(), Mock()
        with patch("welcomepi.inputs.mqtt.Client") as factory:
            factory.return_value.loop_start.return_value = 0
            client = start_mqtt(cfg, emit, stats)
        with self.assertNoLogs("welcomepi", "WARNING"):
            for topic in ("floorplan/wood", "cards/insert", "members/update", "checkins/insert", "activity/checkins/door"):
                for retained in (False, True):
                    client.on_message(client, None, SimpleNamespace(topic=topic, retain=retained, payload=b""))
        emit.assert_not_called()
        self.assertEqual(stats.mock_calls, [])


class CustomStrip(unittest.TestCase):
    def test_catalog_matches_the_bundled_files_and_all_identifiers(self):
        shops = shop_strip.SHOPS
        self.assertEqual(len(shops), 16)
        self.assertEqual({s.name for s in shops}, {p.stem for p in shop_strip.TILE_DIR.glob("*.svg")})
        default = Artwork.load(DEFAULT_SVG)
        self.assertEqual([s.sensors for s in shops[:13]], [t.names for t in default.tiles])
        self.assertAlmostEqual(default.ratio, shop_strip.STANDARD_RATIO)
        for shop in shops:
            with self.subTest(shop=shop.name):
                source = ET.parse(shop_strip.TILE_DIR / (shop.name + ".svg"))
                self.assertEqual(source.findtext(SVG + "title"), f"{shop.name} ({shop.code})")
                self.assertEqual(source.find(SVG + "g/" + SVG + "g").get(LABEL), "|".join(shop.sensors))
                for identifier in (shop.name, shop.code, *shop.sensors):
                    self.assertEqual(shop_strip.select_shops(identifier.swapcase()), [shop])
        with self.assertNoLogs("welcomepi.occupancy.artwork", "WARNING"):
            root = shop_strip.compose(shops)
            ids = [node.get("id") for node in root.iter() if node.get("id")]
            self.assertEqual(len(ids), len(set(ids)))
            art = Artwork.load(DEFAULT_SVG, ",".join(s.code for s in shops))
        self.assertEqual([t.names for t in art.tiles], [s.sensors for s in shops])
        self.assertEqual(art.size[0], 1920)

    def test_configured_order_aliases_and_fallback(self):
        cfg = Settings.load(dict(ENV, FLOORPLAN_TILES=" La, wood ,MT,W,Paintt, Laser, ,garage "))
        with self.assertLogs("welcomepi.occupancy.artwork", "WARNING") as warnings:
            art = Artwork.load("unused.svg", cfg.floorplan_tiles)
        self.assertEqual([t.names[0] for t in art.tiles], ["laser", "wood", "metal", "garage"])
        self.assertEqual(len(warnings.output), 3)
        self.assertIn("Paintt", " ".join(warnings.output))
        with TemporaryDirectory() as folder:
            path = Path(folder, "custom.svg")
            write_lobby_variant(path, "north|library")
            state = Occupancy()
            state.install(Artwork.load(path, "Li,W"))
            with self.assertLogs("welcomepi.occupancy.message", "WARNING"):
                for key in ("north", "W"):
                    self.assertFalse(state.receive(*floorplan("floorplan/" + key, b"on", 0)[1:]))
            self.assertTrue(state.receive(*floorplan("floorplan/kitchen", b"on", 1)[1:]))
            for value in ("", " , ", "../Laser,wrong"):
                with self.subTest(value=value):
                    old = Artwork.load(path, value)
                    self.assertIn("north", [t.names[0] for t in old.tiles])
                    self.assertFalse(old.custom)
                    state.install(old)
                    self.assertTrue(state.receive(*floorplan("floorplan/north", b"on", 2)[1:]))

    def test_display_selection_does_not_filter_history_stats_or_change_sensor_priority(self):
        cfg = Settings.load(dict(ENV, FLOORPLAN_TILES="wood,La"))
        k = Kiosk(cfg, Mock(), Mock(), Mock(output=None))
        self.addCleanup(k.close)
        before = k.lamps
        k.strip_dirty = False
        with self.assertNoLogs("welcomepi.occupancy.message", "WARNING"):
            k.handle(floorplan("floorplan/WELD/WOOD", b"60", 1))
            k.handle(floorplan("floorplan/leather", b"on", 2))
        self.assertEqual(k.lamps, before)
        self.assertFalse(k.strip_dirty)
        self.assertEqual(len(k.occupancy.rows()), 16)
        self.assertEqual(dict(k.occupancy.activity(2))["metal"][-1], 60)
        self.assertIn(b"textile</th><td>green</td><td>100%</td>", k.stats.stats_html())
        self.assertNotIn(b"floorplan/leather", k.stats.stats_html().split(b"<h2>Recent Unparsed messages</h2>")[1])
        k.handle(floorplan("floorplan/laser", b"purple", 3))
        self.assertEqual(k.lamps[1], ((None, 0), ("purple", 100)))
        k.handle(floorplan("floorplan/wood", b"42", 4))
        self.assertEqual(k.lamps[1], (("green", 42), ("purple", 100)))

    def test_short_list_size_insets_and_lan(self):
        state = Occupancy()
        standard = Artwork.load(DEFAULT_SVG)
        for selection in ("W", "Laser,wood,Mt"):
            state.install(Artwork.load(DEFAULT_SVG, selection))
            snapshot = state.snapshot()
            self.assertLessEqual(snapshot[0].size[1], 192)
            for size in ((1280, 720), (720, 1280), (800, 480)):
                insets = (10, 5, 20, 15)
                band, (x, y) = lamp_strip(size, Screen(0), 0, False, insets, snapshot)
                width = size[0] - 30
                self.assertEqual(x, 10 + (width - band.width) // 2)
                self.assertEqual(y, size[1] - 15 - band.height)
                self.assertEqual(band.height, round(width / standard.ratio) * 3 // 2)
                png, _ = encode_board(NOW, {}, 0, 0, insets, 0, None, 1, snapshot, size=size)
                with Image.open(BytesIO(png)) as image:
                    self.assertEqual(image.crop((x, y, x + band.width, y + band.height)).tobytes(),
                                     band.tobytes())

    def test_local_reminder_leaves_the_cached_strip_clean_for_the_lan_board(self):
        cfg = Settings.load(dict(ENV, FLOORPLAN_TILES="wood,La"))
        display = Mock(lost_signal=False)
        display.probe.return_value = False
        display.output.size = (800, 480)
        k = Kiosk(cfg, Mock(), Mock(), display, clock=lambda: 0)
        self.addCleanup(k.close)
        k.paint(0, NOW)
        k.handle(floorplan("floorplan/laser", b"on", 1))
        band, xy = lamp_strip(display.output.size, k.screen, k.variant, k.dimmed, cfg.insets, k.lamps)
        before = band.tobytes()
        k.visible_reminder = Image.new("RGB", (10, 10), "purple"), xy
        k.paint(1, NOW)
        display.output.present_strip.assert_called_once()
        shown, position = display.output.present_strip.call_args.args
        self.assertEqual(position, xy)
        self.assertEqual(shown.getpixel((0, 0)), (128, 0, 128))
        self.assertEqual(band.tobytes(), before)

    def test_missing_or_broken_art_keeps_a_live_slot_and_recovers_on_reload(self):
        source = shop_strip.TILE_DIR
        cfg = Settings.load(dict(ENV, FLOORPLAN_TILES="Li,La,Mt"))
        with TemporaryDirectory() as folder, patch.object(shop_strip, "TILE_DIR", Path(folder)):
            for name in ("Lobby.svg", "Metalshop.svg"):
                Path(folder, name).write_bytes((source / name).read_bytes())
            laser = Path(folder, "Laser.svg")
            with self.assertLogs("welcomepi.occupancy.artwork", "WARNING") as warnings:
                k = Kiosk(cfg, Mock(), Mock(), Mock(output=None))
            self.addCleanup(k.close)
            self.assertIn("Laser.svg", warnings.output[0])
            k.handle(floorplan("floorplan/laser", b"on", 1))
            art, colors = k.lamps
            self.assertEqual([t.names[0] for t in art.tiles], ["lobby", "laser", "metal"])
            self.assertEqual(colors, ((None, 0), ("green", 100), (None, 0)))
            slot = art.tiles[1]
            drawn = slot.draw("white", "black", *colors[1])
            self.assertIn((0, 128, 0), {rgb for _, rgb in drawn.getcolors(drawn.width * drawn.height)})
            self.assertIsNotNone(slot.ink.crop((40, 50, 150, 150)).getbbox())

            def reload():
                future = k.work.submit(Artwork.load, cfg.floorplan_svg_path, cfg.floorplan_tiles)
                k.jobs["floorplan_art", ()] = future
                future.exception(timeout=10)
                k.result("floorplan_art", (), future)

            real = (source / "Laser.svg").read_bytes()
            for data in (b"broken", (source / "Lobby.svg").read_bytes(),
                         real.replace(b'<rect ', b'<rect visibility="hidden" ')):
                laser.write_bytes(data)
                previous = k.lamps[0]
                with self.assertLogs("welcomepi.occupancy.artwork", "WARNING"):
                    reload()
                self.assertIsNot(previous, k.lamps[0])
                self.assertEqual(slot.ink.tobytes(), k.lamps[0].tiles[1].ink.tobytes())
            laser.write_bytes(real)
            with self.assertNoLogs("welcomepi.occupancy.artwork", "WARNING"):
                reload()
            self.assertNotEqual(slot.ink.tobytes(), k.lamps[0].tiles[1].ink.tobytes())
            self.assertEqual(k.lamps[1], colors)
            self.assertEqual(dict(k.occupancy.activity(1))["laser"][-1], 100)
            previous = k.lamps
            with patch("welcomepi.occupancy.raster", side_effect=OSError("render failed")), \
                    self.assertLogs("welcomepi", "WARNING"):
                reload()
            self.assertIs(k.lamps, previous)

    def test_all_missing_files_are_still_recognized_shops(self):
        with TemporaryDirectory() as folder, patch.object(shop_strip, "TILE_DIR", Path(folder)), \
                self.assertLogs("welcomepi.occupancy.artwork", "WARNING") as warnings:
            art = Artwork.load(DEFAULT_SVG, "front,Es,W")
        self.assertEqual(len(warnings.output), 3)
        self.assertEqual([tile.names[0] for tile in art.tiles], ["front", "electronics", "wood"])


class WorkshopStrip(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.art = Artwork.load(DEFAULT_SVG)

    def setUp(self):
        self.state = Occupancy()
        self.state.install(self.art)

    def receive(self, topic, payload, tick):
        _, message, payload, _ = floorplan(topic, payload, tick)
        return self.state.receive(message, payload)

    def test_activity_peaks_zero_and_missing_survive_only_the_twelve_buckets(self):
        self.receive("floorplan/wood/a", b"70", 1)
        self.receive("floorplan/wood/b", b"20", 2)
        self.state.decay(120)
        self.receive("floorplan/wood/a", b"off", 605)
        preview = MessagePreview.from_payload("floorplan/wood/a", b"red", NOW, 610, retained=True)
        self.state.receive(preview, b"red")
        self.assertEqual(dict(self.state.activity(610))["wood"][-2:], bytes([70, 0]))
        self.receive("floorplan/wood/b", b"invalid", 1300)
        self.assertEqual(dict(self.state.activity(1300))["wood"][-3:], bytes([70, 0, 255]))
        self.assertEqual(dict(self.state.activity(9000))["wood"], bytes([255]) * 12)

    def test_sensor_green_backgrounds_and_snow_reset(self):
        topic = "/floorplan/woodshop3/mmwave"
        wood = next(tile for tile in self.art.tiles if tile.names[0] == "wood")
        # Sample a fully exposed part of the wood shop's background in the SVG.
        y, x = divmod(wood.plate.tobytes().index(255), wood.plate.width)
        background_pixel = (wood.x + x, y)

        def render():
            return self.art.draw(self.art.size, LIGHT.paper, LIGHT.ink, self.state.snapshot()[1])

        monochrome = render()
        lamp = self.state.lamps["wood"]
        for payload, rgb in (
            (b"lightgreen", (144, 238, 144)),
            (b"lime", (0, 255, 0)),
            (b"lawngreen", (124, 252, 0)),
            (b"forestgreen", (34, 139, 34)),
            (b"darkgreen", (0, 100, 0)),
        ):
            with self.subTest(payload=payload):
                self.assertTrue(self.receive(topic, payload, 0))
                self.assertEqual((lamp.color, lamp.opacity), (payload.decode("ascii"), 100))
                self.assertEqual(render().getpixel(background_pixel), rgb)

                self.assertTrue(self.receive(topic, b"snow", 0))
                self.assertEqual((lamp.color, lamp.opacity), (None, 0))
                self.assertIsNone(ImageChops.difference(render(), monochrome).getbbox())

    def test_alias_precedence_and_decay(self):
        s = self.state
        self.assertEqual(len(s.rows()), 13)
        self.assertTrue(self.receive("floorplan/WELD/WOOD", b"purple", 0))
        self.assertIsNone(s.lamps["wood"].latest)
        with self.assertLogs("welcomepi.occupancy", "WARNING"):
            self.assertFalse(self.receive("floorplan/unknown", b"on", 1))
        self.assertFalse(s.decay(59.9))
        self.assertTrue(s.decay(60))
        with self.assertLogs("welcomepi.occupancy", "WARNING"):
            self.assertFalse(self.receive("/floorplan/METAL2", b"invalid", 61))
        for at, expected in [(120, 40), (180, 10), (240, 0)]:
            self.assertTrue(s.decay(at))
            self.assertEqual(s.lamps["metal"].opacity, expected)
        self.assertFalse(s.decay(360))
        self.assertEqual((s.lamps["metal"].color, s.lamps["metal"].latest.when), (None, NOW + timedelta(seconds=61)))

    def test_real_tile_ink_plate_and_adjacent_tiles(self):
        art = self.art
        for palette in (LIGHT, DARK):
            self.receive("/floorplan/Woodshop3/mmwave", b"off", 0)
            quiet = art.draw(art.size, palette.paper, palette.ink, self.state.snapshot()[1])
            self.receive("/floorplan/Woodshop3/mmwave", b"50", 1)
            active = art.draw(art.size, palette.paper, palette.ink, self.state.snapshot()[1])
            wood = next(t for t in art.tiles if t.names == ("wood",))
            left, _, right, _ = ImageChops.difference(quiet, active).getbbox()
            self.assertGreaterEqual(left, wood.x)
            self.assertLessEqual(right, wood.x + wood.ink.width)
            colors = {rgb for _, rgb in active.getcolors(active.width * active.height)}
            self.assertIn((255, 0, 0), colors)
            self.assertIn((0, 0, 255), colors)
            self.assertIn(tuple(round((a + b)/2) for a, b in zip(ImageColor.getrgb(palette.paper),
                                                                  (0, 128, 0))), colors)
            self.assertIn(ImageColor.getrgb(palette.ink), {rgb for _, rgb in quiet.getcolors(quiet.width * quiet.height)})

    def test_topics_decay_independently_and_are_forgotten_at_zero(self):
        lamp = self.state.lamps["wood"]
        first, second = "floorplan/Wood", "/floorplan/Wood"
        self.receive(first, b"95", 0)
        self.receive(second, b"80", 59)
        self.assertEqual(lamp.opacity, 95)
        with self.assertLogs("welcomepi.occupancy", "WARNING"):
            self.receive(first, b"bad reading", 60)
        self.state.decay(60)
        self.assertEqual((lamp.opacity, lamp.readings[first].opacity), (80, 65))
        self.receive(second, b"0", 61)
        self.assertEqual(lamp.opacity, 65)
        self.assertNotIn(second, lamp.readings)
        for tick in (120, 180, 240):
            self.state.decay(tick)
        self.assertFalse(lamp.readings)
        self.assertEqual((lamp.color, lamp.opacity, lamp.latest.topic), (None, 0, second))
        self.receive(first, b"on", 241)
        self.assertEqual((lamp.color, lamp.opacity), ("green", 100))

    def test_red_priority_uses_maximum_opacity_and_latest_valid_tiebreaker(self):
        lamp = self.state.lamps["wood"]
        self.receive("wood/a", b"red", 0)
        self.receive("wood/b", b"maroon", 0)
        self.assertEqual(lamp.color, "maroon")
        self.receive("wood/a", b"crimson", 0)
        self.receive("wood/b", b"snow", 1)
        self.state.decay(60)
        self.receive("wood/c", b"90", 119)
        self.state.decay(120)
        self.assertEqual((lamp.color, lamp.opacity), ("crimson", 90))
        self.state.install(self.art)
        self.assertEqual(self.state.lamps["wood"].latest.topic, "wood/c")
        self.receive("wood/d", b"blue", 179)
        self.receive("wood/e", b"purple", 179)
        for tick in (180, 240):
            self.state.decay(tick)
        self.assertNotIn("wood/a", lamp.readings)
        self.assertEqual((lamp.color, lamp.opacity), ("purple", 70))

    def test_placement_visibility_and_lan_image(self):
        snap = self.state.snapshot()
        screen = Screen(0)
        for page in (*INFORMATION_TITLES, "board"):
            if page == "tool":
                continue
            screen.page = page
            for variant in (0, 1):
                band, (x, y) = lamp_strip((800, 480), screen, variant, False, (5, 10, 15, 20), snap)
                self.assertEqual((x, band.width), (5, 780))
                self.assertEqual(y, 10 if variant and page != "impact" else 460 - band.height)
        for page in ("welcome", "agenda", "details", "sleep", "tool"):
            screen.page = page
            self.assertIsNone(lamp_strip(FULL_HD, screen, 0, False, (0, 0, 0, 0), snap))
        screen.page = "board"
        band, (x, y) = lamp_strip((1600, 270), screen, 0, False, (19, 7, 31, 23), snap)
        self.assertLess(band.width, 1550)
        self.assertEqual((x, y), (19 + (1550 - band.width) // 2, 270 - 23 - band.height))
        self.assertAlmostEqual(band.width / self.art.ratio, band.height, delta=1)
        self.receive("weld", b"purple", 0)
        snap = self.state.snapshot()
        png, _ = encode_board(NOW, {}, 0, 0, (0, 0, 0, 0), 0, None, 1, snap)
        band, (x, y) = lamp_strip(FULL_HD, screen, 0, False, (0, 0, 0, 0), snap)
        with Image.open(BytesIO(png)) as image:
            self.assertEqual(image.crop((x, y, x + band.width, y + band.height)).tobytes(), band.tobytes())

    def test_kiosk_private_visit_stats_interval_and_reload(self):
        with TemporaryDirectory() as folder:
            path = Path(folder, "lamps.svg")
            path.write_bytes(DEFAULT_SVG.read_bytes())
            cfg = Settings.load(dict(ENV, FLOORPLAN_SVG_PATH=str(path), FLOORPLAN_DECAY_INTERVAL_SECONDS="15"))
            display = Mock(lost_signal=False)
            display.probe.return_value = False
            display.output.size = (800, 480)
            at = 0
            k = Kiosk(cfg, Mock(), Mock(), display, clock=lambda: at, wall=lambda: NOW + timedelta(seconds=at))
            self.addCleanup(k.close)
            k.submit = Mock()
            k.web_board.update = Mock()
            k.tick()
            path.write_text("invalid")  # Normal receipts, ticks and renders use the in-memory artwork.
            k.handle(floorplan("/floorplan/library", b"on", at))
            k.tick()
            display.output.present_strip.assert_called_once()
            k.screen.greet_record("Tester", at)
            k.tick()
            paints = display.output.present.call_count
            for at in (15, 30, 45, 60, 75):
                k.tick()
            self.assertEqual(k.occupancy.lamps["lobby"].opacity, 40)
            self.assertEqual(display.output.present.call_count, paints)
            display.output.present_strip.assert_called_once()
            self.assertIn(b"lobby</th><td>green</td><td>40%</td><td>2026-12-03 10:00:00 EST", k.stats.stats_html())
            # Exercise the completion path used by SIGHUP, including a bad edit.
            def reload():
                future = k.work.submit(Artwork.load, path)
                k.jobs["floorplan_art", ()] = future
                future.exception(timeout=10)
                k.result("floorplan_art", (), future)
            previous = k.lamps
            with self.assertLogs("welcomepi.app", "WARNING"):
                reload()
            self.assertIs(k.lamps, previous)
            path.unlink()
            with self.assertLogs("welcomepi.occupancy.artwork", "ERROR"):
                reload()
            self.assertIsNot(k.lamps, previous)
            self.assertEqual(k.occupancy.lamps["lobby"].opacity, 40)
            write_lobby_variant(path, "Lobby|books")
            reload()
            self.assertEqual(k.occupancy.lamps["lobby"].opacity, 40)
            k.handle(floorplan("/floorplan/books", b"red", at))
            k.tick()
            self.assertEqual(display.output.present.call_count, paints)
            k.screen.show("board", at)
            k.tick()
            self.assertEqual(display.output.present.call_count, paints + 1)
            self.assertIn(b"Lobby</th><td>red</td><td>100%", k.stats.stats_html())
            frame, = display.output.present.call_args.args
            band, (x, y) = lamp_strip(frame.size, k.screen, k.variant, False, cfg.insets, k.lamps)
            self.assertEqual(frame.crop((x, y, x + band.width, y + band.height)).tobytes(), band.tobytes())

            # A burst already in the queue and a scan are handled before the next flip.
            for value in range(1, 31):
                k.emit(*floorplan("/floorplan/wood", str(value).encode(), at))
            k.emit("scan", "A1", True, at, "test reader")
            k.emit(*floorplan("/floorplan/wood", b"100", at))
            k.handle_ready(k.events.get_nowait())
            self.assertEqual(k.occupancy.lamps["wood"].opacity, 30)
            self.assertEqual(k.last_local_scan, at)
            self.assertEqual(k.events.qsize(), 1)


class OutputUpdates(unittest.TestCase):
    def test_alternating_buffers_preserve_every_pixel_outside_rotated_patch(self):
        for angle in (0, 90, 180, 270):
            output = Output.__new__(Output)
            output.size, output.angle = (7, 5), angle
            width, height = (5, 7) if angle in (90, 270) else output.size
            stride = width * 4 + 4
            output.maps = [bytearray(stride * height) for _ in range(2)]
            output.frames = [Mock(), Mock()]
            for fb in output.frames:
                fb.stride.return_value = stride
            output.back = 0
            def flip():
                output.back = 1 - output.back
            output.flip = flip
            for bg in ("red", "blue"):
                frame = Image.new("RGB", output.size, bg)
                output.present(frame)
                for color, pos in (("orange", (2, 1)), ("pink", (2, 1)), ("purple", (0, 3)), ("white", (1, 2))):
                    patch_image = Image.new("RGB", (3, 1), color)
                    output.present_strip(patch_image, pos)
                    frame.paste(patch_image, pos)
                    rotated = frame.transpose(TRANSPOSE[angle]) if angle else frame
                    self.assertEqual(output.maps[1-output.back], rotated.tobytes("raw", "BGRX", stride, 1))
