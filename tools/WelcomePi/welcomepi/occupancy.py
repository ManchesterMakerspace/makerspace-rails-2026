"""Workshop artwork and receipt state. MQTT and the web worker never mutate the same snapshot."""
from dataclasses import dataclass, field
from functools import lru_cache
from io import BytesIO
import math
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

from PIL import Image, ImageChops, ImageColor, ImageOps

from .logs import FLOORPLAN_ART_LOG, FLOORPLAN_MESSAGE_LOG
from .mqtt_receipt import MessagePreview
from .shop_strip import LABEL, SHOPS, SVG, compose, height_limit, placeholder, plate_for, select_shops


DEFAULT_SVG = Path(__file__).with_name("shop_indicators_strip_named.svg")


def raster(root, width, height):
    result = subprocess.run(["rsvg-convert", "--width", str(width), "--height", str(height)],
                            input=ET.tostring(root), capture_output=True, check=True, timeout=30)
    with Image.open(BytesIO(result.stdout)) as image:
        return image.convert("RGBA")


@dataclass(frozen=True, eq=False)
class Tile:
    names: tuple
    x: int
    black: Image.Image
    plate: Image.Image
    ink: Image.Image

    @lru_cache(maxsize=64)
    def draw(self, paper, ink, color, opacity):
        if color is None:
            return ImageOps.colorize(self.ink, paper, ink)
        # Add the plate contribution to the artwork rendered on black.
        image = Image.new("RGB", self.black.size, paper)
        image.paste(self.black, mask=self.black.getchannel("A"))
        base, target = ImageColor.getrgb(paper), ImageColor.getrgb(color)
        tint = tuple(round(a + (b - a) * opacity / 100) for a, b in zip(base, target))
        return ImageChops.add(image, ImageOps.colorize(self.plate, "black", tint))


@dataclass(frozen=True, eq=False)
class Artwork:
    size: tuple
    ratio: float
    tiles: tuple
    custom: bool = False

    @classmethod
    def load(cls, path, floorplan_tiles=""):
        selection = select_shops(floorplan_tiles)
        if selection:
            return cls.from_svg(compose(selection), selection)
        path = Path(path)
        try:
            data = path.read_bytes()
        except (FileNotFoundError, NotADirectoryError):
            if path == DEFAULT_SVG:
                FLOORPLAN_ART_LOG.error("Default floorplan SVG missing: %s", path)
                raise
            FLOORPLAN_ART_LOG.error("Floorplan SVG missing: %s. Falling back to %s", path, DEFAULT_SVG)
            data = DEFAULT_SVG.read_bytes()
        return cls.from_svg(ET.fromstring(data))

    @classmethod
    def from_svg(cls, root, selection=(), retry=True):
        _, _, width, height = map(float, root.attrib.get("viewBox", "").replace(",", " ").split())
        if not (width >= height > 0 and math.isfinite(width / height)):
            raise ValueError("Expected a horizontal SVG viewBox")
        ratio = width / height
        # Bound both mask buffers before rasterizing a short strip on a Pi Zero.
        pixels = min(1920, round(height_limit(1920) * ratio)) if selection else 1920
        size = (pixels, max(1, round(pixels / ratio)))
        main = root.find(SVG + "g")
        shops = []
        keys = set()
        for group in main.findall(SVG + "g") if main is not None else ():
            names = tuple(name.strip() for name in group.get(LABEL, "").split("|") if name.strip())
            if not names:
                continue
            if names[0].casefold() in keys:
                raise ValueError("Duplicate main workshop name")
            keys.add(names[0].casefold())
            shops.append((names, plate_for(group, names[0])))
        if not shops or len(shops) > 65535:
            raise ValueError("Expected labeled workshop tiles")

        # Two renders preserve all SVG paint order, inline styles and antialiasing.
        # Changing only the plate's red channel from 0 to 255 measures precisely
        # how much background shows through each pixel of the finished artwork.
        backgrounds = [(plate, plate.get("style", "")) for _, plate in shops]
        for plate, style in backgrounds:
            plate.set("style", style + ";fill:#000000")
        black = raster(root, *size)
        for index, (plate, style) in enumerate(backgrounds, 1):
            plate.set("style", style + f";fill:#ff{index:04x}")
        marked = raster(root, *size)
        for plate, style in backgrounds:
            plate.set("style", style)
        coverage = ImageChops.subtract(marked.convert("RGBa").getchannel("R"),
                                       black.convert("RGBa").getchannel("R"))
        ink = ImageChops.subtract(black.getchannel("A"), coverage)
        solid = coverage.point(lambda x: 255 if x == 255 else 0)
        green, blue = marked.getchannel("G"), marked.getchannel("B")
        spans = []
        missing = []
        for index, (names, _) in enumerate(shops, 1):
            tagged = ImageChops.multiply(green.point(lambda v: 255 if v == index >> 8 else 0),
                                         blue.point(lambda v: 255 if v == index % 256 else 0))
            box = ImageChops.multiply(tagged, solid).getbbox()
            if box is None:
                if selection and retry:
                    missing.append(index - 1)
                    continue
                raise ValueError(f"No visible tile background for {names[0]}")
            spans.append((box[0], box[2], index))
        if missing:
            # A valid XML file can still hide its plate. Replace all such slots in one retry.
            for i in missing:
                tile = placeholder(selection[i], "no visible background")
                tile.attrib.update({key: main[i][0].get(key) for key in ("x", "y", "width", "height")})
                main[i][0] = tile
            return cls.from_svg(root, selection, retry=False)
        # Keep the gaps and strokes around each tile. XML order controls topic
        # matching, while the coordinates in the drawing control placement.
        spans.sort()
        bounds = [0] + [(a[1] + b[0]) // 2 for a, b in zip(spans, spans[1:])] + [size[0]]
        tiles = {}
        for (left, right, index), start, end in zip(spans, bounds, bounds[1:]):
            if start > left or end < right:
                raise ValueError("Workshop tile backgrounds overlap")
            box = (start, 0, end, size[1])
            tiles[index] = Tile(shops[index - 1][0], start, black.crop(box), coverage.crop(box), ink.crop(box))
        return cls(size, ratio, tuple(tiles[i] for i in sorted(tiles)), bool(selection))

    @lru_cache(maxsize=2)
    def draw(self, size, paper, ink, lamps):
        strip = Image.new("RGB", self.size, paper)
        for tile, (color, opacity) in zip(self.tiles, lamps):
            strip.paste(tile.draw(paper, ink, color, opacity), (tile.x, 0))
        return strip.resize(size, Image.Resampling.LANCZOS) if size != strip.size else strip


def appearance(payload):
    word = payload.strip().lower()
    if word in (b"off", b"snow"):
        return None, 0
    if word == b"on":
        return "green", 100
    try:
        value = float(word)
    except ValueError:
        color = word.decode("ascii", errors="replace")
        return (color, 100) if color in ImageColor.colormap else None
    if value == 0:
        return None, 0
    return ("green", value) if 1 <= value <= 100 else None


RED_SHADES = frozenset(("red", "darkred", "firebrick", "crimson", "indianred", "lightcoral",
                        "salmon", "darksalmon", "lightsalmon", "tomato", "orangered", "maroon"))


@dataclass
class Reading:
    color: str
    opacity: float
    tick: float
    order: int

    def color_priority(self):
        return self.color in RED_SHADES, self.opacity, self.order


@dataclass
class Lamp:
    latest: MessagePreview | None = None
    readings: dict[str, Reading] = field(default_factory=dict)
    color: str | None = None
    opacity: float = 0
    history: bytearray = field(default_factory=lambda: bytearray([255] * 12))

    def record(self, message, color, opacity):
        if opacity:
            self.readings[message.topic] = Reading(color, opacity, message.tick, message.order)
        else:
            self.readings.pop(message.topic, None)
        self.update_appearance()

    def decay(self, at):
        previous = self.color, self.opacity
        for topic, reading in list(self.readings.items()):
            if at - reading.tick >= 60:
                reading.opacity -= 30
                if reading.opacity <= 0:
                    del self.readings[topic]
        self.update_appearance()
        return previous != (self.color, self.opacity)

    def update_appearance(self):
        readings = self.readings.values()
        strongest = max(readings, key=Reading.color_priority, default=None)
        self.color = strongest.color if strongest else None
        self.opacity = max((reading.opacity for reading in readings), default=0)


class Occupancy:
    def __init__(self):
        self.art = None
        self.groups = ()
        self.lamps = {}
        self.last_receipt = None
        self.history_bucket = None

    def advance_history(self, tick):
        bucket = int(tick // 600)
        if self.history_bucket is None:
            self.history_bucket = bucket
        elapsed = min(12, bucket - self.history_bucket)
        if elapsed > 0:
            for lamp in self.lamps.values():
                lamp.history[:] = lamp.history[elapsed:] + bytes([255]) * elapsed
            self.history_bucket = bucket
        return 11 + bucket - self.history_bucket

    def activity(self, tick):
        self.advance_history(tick)
        return tuple((names[0], bytes(self.lamps[names[0].casefold()].history)) for names in self.groups)

    def install(self, art):
        # Sensor priority and activity history are independent of the selected display order.
        self.groups = tuple(shop.sensors for shop in SHOPS) if art.custom else tuple(t.names for t in art.tiles)
        self.lamps = {names[0].casefold(): self.lamps.get(names[0].casefold(), Lamp()) for names in self.groups}
        self.art = art

    def receive(self, message, payload, parsed_location=False):
        self.last_receipt = message.when
        topic = message.topic
        folded_topic = topic.casefold()
        for names in self.groups:
            if any(name.casefold() in folded_topic for name in names):
                lamp = self.lamps[names[0].casefold()]
                lamp.latest = message
                value = appearance(payload)
                if value is not None:
                    color, opacity = value
                    if not message.retained:
                        slot = self.advance_history(message.tick)
                        if slot >= 0:
                            peak = lamp.history[slot]
                            lamp.history[slot] = max(0 if peak == 255 else peak, round(opacity))
                    lamp.record(message, color, opacity)
                    return True
                reason = "unparsable payload"
                break
        else:
            if parsed_location:
                return True
            reason = "no matching shop name or alias" if self.art else "no workshop artwork loaded"
        FLOORPLAN_MESSAGE_LOG.warning("Ignored floorplan message (%s): topic=%r payload=%r", reason, topic, payload)
        return False

    def decay(self, at):
        changed = False
        for lamp in self.lamps.values():
            changed |= lamp.decay(at)
        return changed

    def snapshot(self):
        if self.art:
            visible = (self.lamps[tile.names[0].casefold()] for tile in self.art.tiles)
            return self.art, tuple((lamp.color, lamp.opacity) for lamp in visible)

    def rows(self):
        return tuple((names[0], lamp.color, lamp.opacity, lamp.latest)
                     for names, lamp in zip(self.groups, self.lamps.values()))
