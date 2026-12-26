"""Room activity for the HDMI floor plan. Only the kiosk loop mutates this state."""
from dataclasses import dataclass
from datetime import datetime
import json
import re
from urllib.parse import parse_qsl, unquote, urlsplit

from .floorplan_svg import RoomMap
from .occupancy import Lamp, appearance
from .state import EASTERN


def body_fields(payload):
    """Read a room hint and a sensor value. Ignore URL hosts, credentials and signatures."""
    text = payload[:8192].decode("utf-8", "replace").strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            return "", None
        if isinstance(data, dict):
            room = data.get("room") or data.get("camera")
            value = data.get("value", data.get("motion", room))
            if isinstance(value, bool):
                value = "on" if value else "off"
            return (room if isinstance(room, str) else "",
                    str(value).encode("utf-8", "replace") if isinstance(value, (str, float, int)) else None)
    if text.lower().startswith(("http://", "https://")):
        try:
            parts = urlsplit(re.split("[, ]", text, 1)[0])
            names = [v for k, v in parse_qsl(parts.query) if k.casefold() in ("room", "camera")]
            return " ".join([unquote(parts.path), *names]), None
        except ValueError:
            return "", None
    return text, payload


def capture_tick(message, payload):
    """Translate camera wall time once to the same monotonic clock as MQTT."""
    fields = re.split(rb"[, ]", payload, maxsplit=1)
    if len(fields) == 2:
        caption = fields[1].decode("ascii", "ignore").strip()
        try:
            date, _, zone = caption.rpartition(" ")
            if zone in ("EST", "EDT"):
                stamp = datetime.fromisoformat(date).replace(tzinfo=EASTERN)
                if stamp.tzname() != zone:
                    stamp = stamp.replace(fold=1)
                if stamp.tzname() != zone:
                    raise ValueError
            else:
                stamp = datetime.fromisoformat(caption)
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=EASTERN)
            age = message.when.timestamp() - stamp.timestamp()
            if age >= -10:
                return message.tick - max(0, age)
        except (ValueError, OverflowError, OSError):
            pass
    return None if message.retained else message.tick


@dataclass(frozen=True)
class Shot:
    room: str
    tick: float
    order: int

    @property
    def key(self):
        return self.tick, self.order


class FloorPlan:
    def __init__(self, settings, started):
        self.settings = settings
        self.artwork = RoomMap.load(settings.room_map_path)
        self.last_scan = started
        self.local = {}
        self.lamps = {}
        self.fade = settings.floorplan_snapshot_fade_minutes * 60
        self.latest = {}
        self.layers = {}
        self.pending = {}
        self.downloading = False
        self.dirty = True
        self.next_frame = 0

    def tap(self, at):
        self.local[None] = at

    def activity(self, message, room, local, value, *, motion_at=None):
        if local and not message.retained:
            if value[1]:
                at = message.tick if motion_at is None else motion_at
                self.local[message.topic] = max(at, self.local.get(message.topic, at))
            else:
                self.local.pop(message.topic, None)
        if room:
            lamp = self.lamps.setdefault(room, Lamp())
            before = lamp.color, lamp.opacity
            lamp.record(message, *value)
            self.dirty |= before != (lamp.color, lamp.opacity)

    def target(self, topic, hint):
        if self.artwork is None:
            return None, False
        room = self.artwork.match_room(topic)
        local = self.settings.matches_location(topic)
        if not room and hint:
            room = self.artwork.match_room(hint)
            local |= self.settings.matches_location(hint)
        return room, local

    def sensor(self, message, payload):
        hint, raw = body_fields(payload)
        room, local = self.target(message.topic, hint)
        if not (room or local):
            return False
        value = appearance(raw) if raw is not None else None
        if value is None:
            word = raw.strip().lower() if raw else b""
            if word == b"false":
                value = None, 0
            elif word in (b"motion", b"true") or (message.topic.casefold().endswith("motion")
                                                  and word == hint.encode("utf-8", "replace").lower()
                                                  and self.artwork.match_room(hint)):
                value = "green", 100
            else:
                return False
        self.activity(message, room, local, value)
        return True

    def camera(self, message, payload, shared):
        """A shared download also serves the existing QR slot. Coalesce other work by zone."""
        hint, raw = body_fields(payload)
        if raw is not None and (appearance(raw) is not None or raw.strip().lower() in (b"motion", b"true", b"false")):
            self.sensor(message, payload)
            return
        room, local = self.target(message.topic, hint)
        tick = capture_tick(message, payload)
        if tick is None:
            return
        age = message.tick - tick
        if not message.retained and age < self.settings.floorplan_occupancy_minutes * 60:
            self.activity(message, room, local, ("green", 100), motion_at=tick)
        if not room or age >= self.fade:
            return
        shot = Shot(room, tick, message.order)
        if room in self.latest and shot.key <= self.latest[room].key:
            return
        self.latest[room] = shot
        self.pending.pop(room, None)
        if not shared:
            self.pending[room] = (message, payload)

    def complete(self, order, image, at):
        for room, shot in self.latest.items():
            if shot.order == order and at - shot.tick < self.fade:
                # A failure is an opaque return to the room color. It must also
                # hide older snapshots in the overlapping part of another zone.
                self.layers[room] = (shot, image)
                self.dirty = True
                break

    def decay(self, at):
        for lamp in self.lamps.values():
            self.dirty |= lamp.decay(at)

    def tick(self, screen, at):
        for key, last in list(self.local.items()):
            if at - last >= self.settings.floorplan_occupancy_minutes * 60:
                del self.local[key]
        for room, (shot, _) in list(self.layers.items()):
            if at - shot.tick >= self.fade:
                del self.layers[room]
                self.dirty = True
        for room, shot in list(self.latest.items()):
            if at - shot.tick >= self.fade:
                del self.latest[room]
                self.pending.pop(room, None)
        if screen.page == "floorplan" and not self.local:
            screen.show("board", at)
        elif (screen.page == "board" and self.artwork and self.settings.floorplan_on_idle and self.local
              and at - self.last_scan >= self.settings.floorplan_idle_minutes * 60):
            screen.show("floorplan", at)

    def photos_visible(self, screen):
        return screen.info_uid is not None or self.settings.floorplan_idle_snapshots
