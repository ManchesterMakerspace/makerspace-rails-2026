from dataclasses import dataclass, field
from ipaddress import ip_address
import json
import math
import os
import re
import socket
from pathlib import Path
from urllib.parse import urlsplit

from .floorplan_svg import DEFAULT_MAP
from .occupancy import DEFAULT_SVG


HDMI_CONNECTORS = {"auto": None, "0": "HDMI-A-1", "1": "HDMI-A-2"}
DEFAULT_RESERVATION_HOURS = 8
DEFAULT_RAILS_URI = "https://members.manchestermakerspace.org"


def rails_base_url(value):
    uri = value.strip() or DEFAULT_RAILS_URI
    try:
        parsed = urlsplit(uri)
        if (parsed.scheme == "https" and parsed.hostname and parsed.username is None
                and "?" not in uri and "#" not in uri and not any(c.isspace() for c in uri)
                and (parsed.port is None or parsed.port > 0)):
            return uri.rstrip("/")
    except ValueError:
        pass
    raise ValueError("RAILS_URI must be an absolute HTTPS base URL without credentials, query, or fragment")


def parse_rails_headers(value):
    """Accept a simple comma-separated list, or JSON strings for values containing commas."""
    if not value.strip():
        return ()
    message = "WELCOMEPI_RAILS_HTTP_HEADERS must be a list of valid Name: value pairs"
    try:
        entries = json.loads(value) if value.lstrip().startswith("[") else value.split(",")
    except json.JSONDecodeError:
        raise ValueError(message) from None
    if not isinstance(entries, list):
        raise ValueError(message)
    headers = {}
    reserved = {"authorization", "proxy-authorization", "host", "content-length", "transfer-encoding", "connection"}
    for entry in entries:
        if not isinstance(entry, str) or not re.fullmatch(r"[\x20-\x7e]+", entry):
            raise ValueError(message)
        key, _, content = entry.partition(":")
        key, content = key.strip().lower(), content.strip()
        if not re.fullmatch(r"[a-z0-9!#$%&'*+.^_`|~-]+", key) or not content:
            raise ValueError(message)
        if key in reserved or key in headers:
            raise ValueError("WELCOMEPI_RAILS_HTTP_HEADERS contains a reserved or duplicate header")
        headers[key] = content
    return tuple(headers.items())


def reservation_names(value):
    return tuple(dict.fromkeys(name.strip().lower() for name in value.split(",") if name.strip()))


def hdmi_connector(port):
    try:
        return HDMI_CONNECTORS[port]
    except KeyError:
        raise ValueError("WELCOMEPI_HDMI_PORT must be auto, 0 or 1") from None


def positive_interval(env, key, default, unit):
    value = env.get(key, str(default))
    interval = int(value) if value.isascii() and value.isdecimal() else 0
    if interval < 1:
        raise ValueError(f"{key} must be a positive whole number of {unit}")
    return interval


def enabled(value):
    return value is not None and value.strip().lower() in ("1", "yes", "true")


def pixels(env, key, default=0):
    value = env.get(key, str(default))
    if not (value.isascii() and value.isdecimal()):
        raise ValueError(f"{key} must be a nonnegative whole number of pixels")
    return int(value)


def floorplan_filters(value, setting="FLOORPLAN_TOPICS"):
    filters = []
    for topic in value.split(","):
        root = topic.strip().removeprefix("/").removesuffix("/")
        if not root:
            continue
        levels = root.split("/")
        if (any("+" in level and level != "+" for level in levels) or
                "#" in "/".join(levels[:-1]) or ("#" in levels[-1] and levels[-1] != "#") or "\0" in root):
            raise ValueError(f"Invalid MQTT filter in {setting}")
        subtree = root if levels[-1] == "#" else root + "/#"
        filters.extend((subtree, "/" + subtree))
    return tuple(dict.fromkeys(filters))


def parse_location_patterns(value):
    if value is None:
        return None
    try:
        patterns = json.loads(value)
    except json.JSONDecodeError as error:
        raise ValueError("WELCOMEPI_LOCATION_PATTERNS must be a JSON array of regex strings") from error
    if not isinstance(patterns, list) or any(not isinstance(pattern, str) for pattern in patterns):
        raise ValueError("WELCOMEPI_LOCATION_PATTERNS must be a JSON array of regex strings")
    try:
        return tuple(re.compile(pattern, re.IGNORECASE) for pattern in patterns)
    except (re.error, OverflowError) as error:
        raise ValueError(f"Invalid regex in WELCOMEPI_LOCATION_PATTERNS: {error}") from error


@dataclass(frozen=True)
class Settings:
    mlab_uri: str = field(repr=False)
    ledger_uri: str = field(repr=False)
    mqtt_host: str
    mqtt_port: int
    mqtt_tls: bool
    mqtt_user: str | None
    mqtt_password: str | None = field(repr=False)
    mqtt_id: str
    nfc_port: str
    rotation: str
    opportunity_count: int
    organizations: tuple
    excluded: frozenset
    slack_token: str = field(repr=False)
    syslog_server: tuple[str, int] | None = None
    i2c_bus: str = "/dev/i2c-1"
    i2c_addresses: tuple[int, ...] = (0x24,)
    hdmi_port: str = "auto"
    location_patterns: tuple[re.Pattern[str], ...] | None = None
    layout_interval_minutes: int = 7
    dim_after_minutes: int = 15
    mqtt_cafile: str | None = None
    insets: tuple[int, int, int, int] = (0, 0, 0, 0)
    font_stroke: int = 0
    opportunity_min_points: float = 1.0
    idle_display: str = "black"
    information_refresh_seconds: int = 300
    floorplan_topics: tuple = ("floorplan/#", "/floorplan/#")
    snapshot_topics: tuple = ()
    snapshot_max_bytes: int = 1_048_576
    floorplan_svg_path: Path = DEFAULT_SVG
    room_map_path: Path = DEFAULT_MAP
    floorplan_decay_interval_seconds: int = 60
    floorplan_on_idle: bool = False
    floorplan_idle_snapshots: bool = False
    floorplan_idle_minutes: int = 10
    floorplan_occupancy_minutes: int = 5
    floorplan_snapshot_fade_minutes: int = 5
    location_names: tuple[str, ...] = ()
    min_scan_nfc_reminder_interval: int = 509
    scan_nfc_reminder_coverage_percent: float = 20
    mqtt_insecure_value: str | None = field(default=None, repr=False)
    snapshot_insecure_value: str | None = field(default=None, repr=False)
    rails_uri: str = DEFAULT_RAILS_URI
    reservation_hours: float = DEFAULT_RESERVATION_HOURS
    stripe_refresh_minutes: int = 30
    reservation_tools: tuple = ()
    reservation_shops: tuple = ()
    reservation_token: str = field(default="", repr=False)
    rails_http_headers: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    iotplotter_feed_id: str = field(default="", repr=False)
    iotplotter_api_key: str = field(default="", repr=False)
    floorplan_tiles: str = ""

    @property
    def reservation_scope(self):
        return bool(self.reservation_tools or self.reservation_shops)

    @property
    def mqtt_insecure(self):
        return enabled(self.mqtt_insecure_value)

    @property
    def snapshot_insecure(self):
        return enabled(self.snapshot_insecure_value)

    def welcomes_location(self, location):
        return self.location_patterns is None or any(pattern.search(location) for pattern in self.location_patterns)

    def matches_location(self, topic):
        folded = topic.casefold()
        return any(name in folded for name in self.location_names)

    def is_location_activity(self, topic, payload):
        if not self.matches_location(topic):
            return False
        digits = payload.strip().lstrip(b"0")
        return 1 <= len(digits) <= 3 and digits.isdigit() and int(digits) <= 100

    @classmethod
    def load(cls, env=None):
        env = os.environ if env is None else env
        def required(key):
            if not env.get(key):
                raise ValueError(f"Missing {key}")
            return env[key]

        tls = env.get("MQTT_TLS", "true").lower()
        if tls not in ("true", "false"):
            raise ValueError("MQTT_TLS must be true or false")
        rotation = env.get("WELCOMEPI_ROTATION", "auto")
        if rotation not in ("auto", "normal", "left", "right"):
            raise ValueError("Invalid WELCOMEPI_ROTATION")
        hdmi_port = env.get("WELCOMEPI_HDMI_PORT", "auto")
        hdmi_connector(hdmi_port)
        idle_display = env.get("WELCOMEPI_IDLE_DISPLAY", cls.idle_display)
        if idle_display not in ("standby", "black"):
            raise ValueError("WELCOMEPI_IDLE_DISPLAY must be standby or black")
        count = int(env.get("WELCOMEPI_OPPORTUNITIES", "5"))
        try:
            minimum = float(env.get("WELCOMEPI_OPPORTUNITY_MIN_POINTS", "1.0"))
        except ValueError:
            raise ValueError("WELCOMEPI_OPPORTUNITY_MIN_POINTS must be numeric") from None
        if not math.isfinite(minimum) or minimum < 0:
            raise ValueError("WELCOMEPI_OPPORTUNITY_MIN_POINTS must be a finite, nonnegative point value")
        if count < 1:
            raise ValueError("WELCOMEPI_OPPORTUNITIES must be positive")
        excluded = env.get("SLACKIDS_INELIGIBLE", "").strip() or "[]"
        if excluded.startswith("{") and excluded.endswith("}"):
            excluded = "[" + excluded[1:-1] + "]"
        ids = json.loads(excluded)
        if not isinstance(ids, list) or any(not isinstance(s, str) or not re.fullmatch("[UW][A-Z0-9]+", s)
                                           for s in ids):
            raise ValueError("Invalid SLACKIDS_INELIGIBLE")
        host = env.get("WELCOMEPI_SYSLOG_HOST", "").strip()
        port = env.get("WELCOMEPI_SYSLOG_PORT", "").strip()
        server = None
        if host or port:
            if not (host and port.isascii() and port.isdecimal() and 1 <= int(port) <= 65535):
                raise ValueError("Set both WELCOMEPI_SYSLOG_HOST and WELCOMEPI_SYSLOG_PORT (1–65535)")
            server = (str(ip_address(host)), int(port))
        bus = env.get("WELCOMEPI_I2C_BUS", "/dev/i2c-1")
        if not re.fullmatch(r"/dev/i2c-[0-9]+", bus):
            raise ValueError("WELCOMEPI_I2C_BUS must name a Linux /dev/i2c-N adapter")
        addresses = tuple(dict.fromkeys(int(addr.strip(), 0) for addr in
                                        env.get("WELCOMEPI_I2C_ADDRESSES", "0x24").split(",")))
        if not all(0x08 <= addr <= 0x77 for addr in addresses):
            raise ValueError("WELCOMEPI_I2C_ADDRESSES must contain usable 7-bit I2C addresses")
        inset = pixels(env, "WELCOMEPI_INSET")
        insets = tuple(pixels(env, f"WELCOMEPI_INSET_{edge}", inset) for edge in ("LEFT", "TOP", "RIGHT", "BOTTOM"))
        stroke = pixels(env, "WELCOMEPI_FONT_STROKE")
        if stroke > 3:
            raise ValueError("WELCOMEPI_FONT_STROKE must be between 0 and 3 pixels")
        try:
            coverage = float(env.get("SCAN_NFC_REMINDER_COVERAGE_PERCENT", cls.scan_nfc_reminder_coverage_percent))
        except ValueError:
            raise ValueError("SCAN_NFC_REMINDER_COVERAGE_PERCENT must be between 10 and 100") from None
        if not 10 <= coverage <= 100:
            raise ValueError("SCAN_NFC_REMINDER_COVERAGE_PERCENT must be between 10 and 100")
        artwork = env.get("FLOORPLAN_SVG_PATH") or DEFAULT_SVG.name
        room_map = env.get("WELCOMEPI_FLOORPLAN_SVG_PATH", "").strip() or DEFAULT_MAP.name
        hours = float(env.get("RESERVATIONS_TIMEFRAME", DEFAULT_RESERVATION_HOURS))
        if not math.isfinite(hours) or hours <= 0:
            raise ValueError("RESERVATIONS_TIMEFRAME must be a positive number of hours")
        artwork_path = DEFAULT_SVG.parent / artwork if os.path.basename(artwork) == artwork else Path(artwork)
        return cls(required("MLAB_URI"), required("LEDGER_URI"), required("MQTT_HOST"),
                   int(env.get("MQTT_PORT", "8883" if tls == "true" else "1883")), tls == "true",
                   env.get("MQTT_USERNAME"), env.get("MQTT_PASSWORD"),
                   env.get("MQTT_CLIENT_ID") or "welcomepi-" + socket.gethostname(),
                   env.get("WELCOMEPI_NFC_PORT", "/dev/serial0"), rotation, count,
                   tuple(part.strip() for part in env.get("EVENTBRITE_ORGANIZATION_IDS", "").split(",") if part.strip()),
                   frozenset(ids), env.get("WELCOMEPI_SLACK_TOKEN", ""), server, bus, addresses, hdmi_port,
                   parse_location_patterns(env.get("WELCOMEPI_LOCATION_PATTERNS")),
                   layout_interval_minutes=positive_interval(env, "WELCOMEPI_LAYOUT_INTERVAL_MINUTES", 7, "minutes"),
                   dim_after_minutes=positive_interval(env, "WELCOMEPI_DIM_AFTER_MINUTES", 15, "minutes"),
                   min_scan_nfc_reminder_interval=positive_interval(env, "MIN_SCAN_NFC_REMINDER_INTERVAL",
                                                                   cls.min_scan_nfc_reminder_interval, "seconds"),
                   scan_nfc_reminder_coverage_percent=coverage,
                   mqtt_insecure_value=env.get("MQTT_INSECURE"), snapshot_insecure_value=env.get("SNAPSHOT_INSECURE"),
                   mqtt_cafile=env.get("MQTT_CAFILE") or None, insets=insets, font_stroke=stroke,
                   rails_uri=rails_base_url(env.get("RAILS_URI", "")),
                   rails_http_headers=parse_rails_headers(env.get("WELCOMEPI_RAILS_HTTP_HEADERS", "")),
                   iotplotter_feed_id=env.get("IOTPLOTTER_FEED_ID", "").strip(),
                   iotplotter_api_key=env.get("IOTPLOTTER_API_KEY", "").strip(),
                   reservation_hours=hours, reservation_tools=reservation_names(env.get("RESERVATIONS_TOOLS", "")),
                   reservation_shops=reservation_names(env.get("RESERVATIONS_SHOPS", "")),
                   reservation_token=env.get("WELCOMEPI_RAILS_TOKEN", "").strip(),
                   stripe_refresh_minutes=positive_interval(env, "RESERVATIONS_STRIPE_REFRESH_MINUTES", 30, "minutes"),
                   opportunity_min_points=minimum, idle_display=idle_display,
                   floorplan_topics=floorplan_filters(env.get("FLOORPLAN_TOPICS", "floorplan/#")),
                   snapshot_topics=floorplan_filters(env.get("SNAPSHOT_TOPIC", ""), "SNAPSHOT_TOPIC"),
                   snapshot_max_bytes=positive_interval(env, "SNAPSHOT_MAX_BYTES", cls.snapshot_max_bytes, "bytes"),
                   location_names=tuple(name.strip().casefold() for name in re.split(r"[,|]", env.get("LOCATION_NAME", ""))
                                        if name.strip()),
                   floorplan_svg_path=artwork_path,
                   floorplan_tiles=env.get("FLOORPLAN_TILES", ""),
                   room_map_path=DEFAULT_MAP.parent / room_map,
                   floorplan_on_idle=enabled(env.get("WELCOMEPI_FLOORPLAN_ON_IDLE")),
                   floorplan_idle_snapshots=enabled(env.get("WELCOMEPI_FLOORPLAN_IDLE_SNAPSHOTS")),
                   floorplan_idle_minutes=positive_interval(env, "WELCOMEPI_FLOORPLAN_IDLE_MINUTES", 10, "minutes"),
                   floorplan_occupancy_minutes=positive_interval(env, "WELCOMEPI_FLOORPLAN_OCCUPANCY_MINUTES",
                                                                5, "minutes"),
                   floorplan_snapshot_fade_minutes=positive_interval(env, "WELCOMEPI_FLOORPLAN_SNAPSHOT_FADE_MINUTES",
                                                                    5, "minutes"),
                   floorplan_decay_interval_seconds=positive_interval(env, "FLOORPLAN_DECAY_INTERVAL_SECONDS",
                                                                    60, "seconds"),
                   information_refresh_seconds=positive_interval(env, "WELCOMEPI_INFORMATION_REFRESH_SECONDS",
                                                                 cls.information_refresh_seconds, "seconds"))
