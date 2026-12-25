"""Read the physical display's editable room map once, before MQTT starts."""
from copy import deepcopy
from dataclasses import dataclass
import math
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from .logs import FLOORPLAN_ART_LOG
from .occupancy import LABEL, SVG


DEFAULT_MAP = Path(__file__).with_name("floorplan.svg")


def numbers(value, count=None):
    values = tuple(map(float, value.replace(",", " ").split()))
    if (count is not None and len(values) != count) or not all(map(math.isfinite, values)):
        raise ValueError(f"Invalid floor plan coordinates: {value!r}")
    return values


def room_group(element):
    return element.tag == SVG + "g" and (element.get("id") == "rooms" or "data-rooms" in element.attrib)


def vertices(shape):
    if shape.tag == SVG + "rect":
        x, y = float(shape.get("x", 0)), float(shape.get("y", 0))
        w, h = float(shape.get("width", 0)), float(shape.get("height", 0))
        if w > 0 and h > 0 and all(map(math.isfinite, (x, y, x + w, y + h))):
            return ((x, y), (x + w, y), (x + w, y + h), (x, y + h))
    elif shape.tag == SVG + "polygon":
        values = numbers(shape.get("points", ""))
        if len(values) >= 6 and len(values) % 2 == 0:
            return tuple(zip(values[::2], values[1::2]))
    raise ValueError(f"Expected a room polygon or rectangle for {shape.get('id')!r}")


@dataclass(frozen=True)
class Room:
    name: str
    aliases: tuple
    points: tuple
    label: str
    center: tuple
    font_size: float | None

    @classmethod
    def from_shape(cls, shape, text, dx, dy, bounds):
        name = shape.get("id", "").strip()
        if not name:
            raise ValueError("Room with no id")
        aliases = (shape.get(LABEL, ""), *shape.get("data-aliases", "").split())
        points = tuple((x + dx, y + dy) for x, y in vertices(shape))
        xs, ys = zip(*points)
        left, top, width, height = bounds
        if not (left <= min(xs) < max(xs) <= left + width and
                top <= min(ys) < max(ys) <= top + height):
            raise ValueError(f"Room {name!r} is empty or outside the viewBox")
        font_size = None
        if text is not None:
            label = "".join(text.itertext()).strip()
            center = float(text.get("x", 0)) + dx, float(text.get("y", 0)) + dy
            if text.get("font-size"):
                font_size = float(text.get("font-size"))
                if not math.isfinite(font_size) or font_size <= 0:
                    raise ValueError(f"Invalid font size for {name!r}")
        else:
            label = shape.get("data-label", "").strip()
            center = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
            if shape.get("data-center"):
                x, y = numbers(shape.get("data-center"), 2)
                center = x + dx, y + dy
        if not (left <= center[0] <= left + width and top <= center[1] <= top + height):
            raise ValueError(f"Invalid label position for {name!r}")
        # Editor fills must not obscure activity colors or snapshots.
        shape.set("style", shape.get("style", "") + ";fill:none")
        return cls(name, aliases, points, label, center, font_size)


def take_labels(panel):
    """Keep editable SVG text in the source. Pillow fits and outlines it on HDMI."""
    labels = {}
    for parent in panel.iter():
        for text in parent.findall(SVG + "text[@data-room]"):
            name = text.get("data-room")
            if name in labels:
                raise ValueError(f"Duplicate label for {name!r}")
            if parent.get("font-size") and not text.get("font-size"):
                text.set("font-size", parent.get("font-size"))
            labels[name] = text
            parent.remove(text)
    return labels


@dataclass(frozen=True, eq=False)
class View:
    svg: ET.Element
    bounds: tuple
    rooms: tuple
    hint: tuple | None

    @classmethod
    def build(cls, root, portrait=False):
        if portrait:
            root.set("viewBox", root.get("data-portrait-viewbox", root.get("viewBox", "")))
        bounds = numbers(root.get("viewBox", ""), 4)
        width, height = bounds[2:]
        if width <= 0 or height <= 0 or not math.isfinite(width / height):
            raise ValueError("Invalid floor plan viewBox")
        rooms = {}
        hint = None
        # The room shapes and wall paths move together when a panel is repositioned.
        for panel in root:
            dx, dy = numbers(panel.get("data-portrait-offset", "0 0"), 2) if portrait else (0, 0)
            if dx or dy:
                panel.set("transform", f"translate({dx} {dy}) " + panel.get("transform", ""))
            if panel.get("data-hint"):
                x, y = numbers(panel.get("data-hint"), 2)
                hint = x + dx, y + dy
            labels = take_labels(panel)
            for group in filter(room_group, panel.iter(SVG + "g")):
                for shape in group:
                    if shape.tag in (SVG + "title", SVG + "desc"):
                        continue
                    name = shape.get("id", "").strip()
                    if name in rooms:
                        raise ValueError(f"Duplicate room id {name!r}")
                    if shape.get("transform"):
                        raise ValueError(f"Apply transforms to the room coordinates for {name!r}")
                    rooms[name] = Room.from_shape(shape, labels.pop(name, None), dx, dy, bounds)
            if labels:
                raise ValueError(f"Label for unknown room {next(iter(labels))!r}")
        if not rooms:
            raise ValueError("No floor plan rooms")
        return cls(root, bounds, tuple(rooms.values()), hint)


@dataclass(frozen=True)
class RoomMap:
    landscape: View
    portrait: View
    names: tuple

    @classmethod
    def read(cls, path):
        root = ET.parse(path).getroot()
        if root.tag != SVG + "svg":
            raise ValueError("Expected an SVG floor plan")
        # Reject unflattened room transforms instead of silently painting the
        # camera mask somewhere other than the SVG outline. Wall paths are free
        # to use any SVG transform because librsvg draws them directly.
        for element in root.iter():
            if element.get("transform") and any(room_group(node) or "data-room" in node.attrib
                                                for node in element.iter()):
                raise ValueError("Apply transforms to the room and label coordinates before saving")
        portrait = View.build(deepcopy(root), portrait=True)
        landscape = View.build(root)
        names = {}
        for room in landscape.rooms:
            for alias in (room.name, *room.aliases):
                key = alias.casefold().replace(" ", "")
                if key and names.setdefault(key, room.name) != room.name:
                    raise ValueError(f"Ambiguous room name {alias!r}")
        # Display names must not hide an explicit ID or turn a numbered zone's
        # shared caption (e.g. Back lot) into a match for every camera number.
        for room in landscape.rooms:
            key = room.label.casefold().replace(" ", "")
            if key and key != room.name.casefold().rstrip("0123456789"):
                names.setdefault(key, room.name)
        return cls(landscape, portrait, tuple(sorted(names.items(), key=lambda pair: -len(pair[0]))))

    @classmethod
    def load(cls, path):
        for candidate in dict.fromkeys((path, DEFAULT_MAP)):
            try:
                return cls.read(candidate)
            except (OSError, LookupError, ValueError, ET.ParseError) as error:
                FLOORPLAN_ART_LOG.error("Cannot load room map %s: %s", candidate, error)
        return None

    def match_room(self, value):
        """Prefer the longest SVG name. Never interpret camera 12 as camera 1."""
        folded = value.casefold().replace(" ", "")
        for name, room in self.names:
            if name in folded and (not name[-1].isdigit() or re.search(re.escape(name) + r"(?!\d)", folded)):
                return room
        unnumbered = re.sub(r"\d+", "", folded)
        if unnumbered != folded:
            return next((room for name, room in self.names if name in unnumbered), None)
        return None
