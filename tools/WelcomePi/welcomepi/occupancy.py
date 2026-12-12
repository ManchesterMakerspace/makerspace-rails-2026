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


DEFAULT_SVG = Path(__file__).with_name("shop_indicators_strip_named.svg")
SVG = "{http://www.w3.org/2000/svg}"
LABEL = "{http://www.inkscape.org/namespaces/inkscape}label"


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


def is_plate(rect):
    fill = rect.get("fill", "")
    for declaration in rect.get("style", "").split(";"):
        name, _, value = declaration.partition(":")
        if name.strip().lower() == "fill":
            fill = value.strip()
    return rect.get("rx") and fill.lower() in ("white", "#fff", "#ffffff")


@dataclass(frozen=True, eq=False)
class Artwork:
    size: tuple
    ratio: float
    tiles: tuple

    @classmethod
    def load(cls, path):
        path = Path(path)
        try:
            data = path.read_bytes()
        except (FileNotFoundError, NotADirectoryError):
            if path == DEFAULT_SVG:
                FLOORPLAN_ART_LOG.error("Default floorplan SVG missing: %s", path)
                raise
            FLOORPLAN_ART_LOG.error("Floorplan SVG missing: %s. Falling back to %s", path, DEFAULT_SVG)
            data = DEFAULT_SVG.read_bytes()
        root = ET.fromstring(data)
        _, _, width, height = map(float, root.attrib.get("viewBox", "").replace(",", " ").split())
        if not (width >= height > 0 and math.isfinite(width / height)):
            raise ValueError("Expected a horizontal SVG viewBox")
        ratio = width / height
        size = (1920, max(1, round(1920 / ratio)))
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
            # The authored tile is the white rounded rectangle. It can be nested,
            # transformed, or painted after other artwork (the vestibule).
            plates = [rect for rect in group.iter(SVG + "rect") if is_plate(rect)]
            if len(plates) != 1:
                raise ValueError(f"Expected one white tile background for {names[0]}")
            shops.append((names, plates[0]))
        if not shops or len(shops) > 65535:
            raise ValueError("Expected labeled workshop tiles")

        # Two renders preserve all SVG paint order, inline styles and antialiasing.
        # Changing only the plate's red channel from 0 to 255 measures precisely
        # how much background shows through each pixel of the finished artwork.
        for _, plate in shops:
            plate.set("style", plate.get("style", "") + ";fill:#000000")
        black = raster(root, *size)
        for index, (_, plate) in enumerate(shops, 1):
            plate.set("style", plate.get("style") + f";fill:#ff{index:04x}")
        marked = raster(root, *size)
        coverage = ImageChops.subtract(marked.convert("RGBa").getchannel("R"),
                                       black.convert("RGBa").getchannel("R"))
        ink = ImageChops.subtract(black.getchannel("A"), coverage)
        solid = coverage.point(lambda x: 255 if x == 255 else 0)
        green, blue = marked.getchannel("G"), marked.getchannel("B")
        spans = []
        for index, (names, _) in enumerate(shops, 1):
            tagged = ImageChops.multiply(green.point(lambda v: 255 if v == index >> 8 else 0),
                                         blue.point(lambda v: 255 if v == index % 256 else 0))
            box = ImageChops.multiply(tagged, solid).getbbox()
            if box is None:
                raise ValueError(f"No visible tile background for {names[0]}")
            spans.append((box[0], box[2], index))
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
        return cls(size, ratio, tuple(tiles[i] for i in sorted(tiles)))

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

    def update_appearance(self):
        readings = self.readings.values()
        strongest = max(readings, key=Reading.color_priority, default=None)
        self.color = strongest.color if strongest else None
        self.opacity = max((reading.opacity for reading in readings), default=0)


class Occupancy:
    def __init__(self):
        self.art = None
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
        return tuple((tile.names[0], bytes(self.lamps[tile.names[0].casefold()].history))
                     for tile in self.art.tiles) if self.art else ()

    def install(self, art):
        self.lamps = {tile.names[0].casefold(): self.lamps.get(tile.names[0].casefold(), Lamp())
                      for tile in art.tiles}
        self.art = art

    def receive(self, message, payload, parsed_location=False):
        self.last_receipt = message.when
        topic = message.topic
        folded_topic = topic.casefold()
        for tile in self.art.tiles if self.art else ():
            if any(name.casefold() in folded_topic for name in tile.names):
                lamp = self.lamps[tile.names[0].casefold()]
                lamp.latest = message
                value = appearance(payload)
                if value is not None:
                    color, opacity = value
                    if not message.retained:
                        slot = self.advance_history(message.tick)
                        if slot >= 0:
                            peak = lamp.history[slot]
                            lamp.history[slot] = max(0 if peak == 255 else peak, round(opacity))
                    if opacity:
                        lamp.readings[topic] = Reading(color, opacity, message.tick, message.order)
                    else:
                        lamp.readings.pop(topic, None)
                    lamp.update_appearance()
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
            previous = lamp.color, lamp.opacity
            stale = [topic for topic, reading in lamp.readings.items() if at - reading.tick >= 60]
            for topic in stale:
                reading = lamp.readings[topic]
                reading.opacity -= 30
                if reading.opacity <= 0:
                    del lamp.readings[topic]
            if stale:
                lamp.update_appearance()
                changed |= previous != (lamp.color, lamp.opacity)
        return changed

    def snapshot(self):
        if self.art:
            return self.art, tuple((lamp.color, lamp.opacity) for lamp in self.lamps.values())

    def rows(self):
        if not self.art:
            return ()
        return tuple((tile.names[0], lamp.color, lamp.opacity, lamp.latest)
                     for tile, lamp in zip(self.art.tiles, self.lamps.values()))
