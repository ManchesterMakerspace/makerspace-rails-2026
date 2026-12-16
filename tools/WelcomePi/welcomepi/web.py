"""Read-only LAN views of the public board and daemon observations."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import re
import subprocess
from threading import Lock
import time

from .inputs import MONGO_TOPICS
from .state import EASTERN, UTC


LOG = logging.getLogger(__name__)
ADDRESS = ("0.0.0.0", 8080)
VIEWER = b"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>WelcomePi public board</title>
<style>
html, body { height: 100%; margin: 0; overflow: hidden; background: black; color: white; }
img { display: block; width: 100%; height: 100%; object-fit: contain; }
</style></head><body><img src="/index.image" alt="WelcomePi public board"></body></html>"""


def elapsed(seconds):
    return str(timedelta(seconds=max(0, int(seconds))))


def timestamp(when):
    return when.astimezone(EASTERN).strftime("%Y-%m-%d %H:%M:%S %Z")


def main_script_updated():
    try:
        modified = Path(__file__).with_name("__main__.py").stat().st_mtime
        return timestamp(datetime.fromtimestamp(modified, UTC))
    except (OSError, OverflowError, ValueError):
        return "Unavailable"


def system_uptime():
    try:
        return elapsed(float(Path("/proc/uptime").read_text().split()[0]))
    except (OSError, ValueError, IndexError):
        return "Unavailable"


def system_statistics():
    try:
        reply = subprocess.run(["ip", "-4", "-j", "address", "show"], capture_output=True, check=True, timeout=2)
        addresses = []
        for interface in json.loads(reply.stdout):
            name, flags = interface["ifname"], interface["flags"]
            if "UP" not in flags or "LOOPBACK" in flags or re.fullmatch(r"lo\d*", name):
                continue
            addresses.extend((name, address["local"]) for address in interface.get("addr_info", ())
                             if address.get("family") == "inet" and address.get("local"))
        if not addresses:
            addresses = [("IP addresses", "None")]
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
        addresses = [("IP addresses", "Unavailable")]
    return [("System uptime", system_uptime()), *addresses, (f"Updated at: {main_script_updated()}", "")]


@dataclass(frozen=True)
class Receipt:
    when: datetime
    tick: float

    def describe(self, at):
        return f"{timestamp(self.when)} ({elapsed(at - self.tick)} ago)"


class WebState:
    def __init__(self, clock=time.monotonic, wall=lambda: datetime.now(UTC)):
        self.clock, self.wall = clock, wall
        self.started = clock()
        self.lock = Lock()
        self.last_message = None
        self.floorplan = (None, ())
        self.mongo_topics = {}
        self.unparsed_messages = {}
        self.subscription = "Awaiting subscriptions"
        self.iotplotter = (None, None, "")
        self.failed_filters = ()
        self.checkins = {}
        self.history_status = "Loading startup history"
        self.snapshot_id = self.snapshot_png = None
        self.snapshot_until = 0
        self.png = None
        self.published_at = None

    def received(self, topic, when, at):
        receipt = Receipt(when, at)
        with self.lock:
            self.last_message = receipt
            if topic in MONGO_TOPICS:
                self.mongo_topics[topic] = receipt

    def set_iotplotter(self, feed, attempted=None, detail=""):
        with self.lock:
            self.iotplotter = (feed, attempted, detail)

    def set_subscription(self, connected, refused=None):
        with self.lock:
            # A transport disconnect supplies no new per-filter result. Keep
            # the last failure visible until a later subscription attempt reports.
            if refused is not None or connected:
                self.failed_filters = tuple(refused or ())
            if connected is None:
                self.subscription = "Awaiting subscription acknowledgment"
            elif connected and refused:
                self.subscription = f"Partially subscribed ({len(refused)} refused)"
            else:
                self.subscription = "Subscribed" if connected else "Disconnected"

    def unparsed(self, message, payload, error=None):
        # Mongo parsing runs on the broker thread; floorplan parsing can finish later.
        key = (message.topic, sha256(payload).digest())
        with self.lock:
            previous = self.unparsed_messages.get(key)
            if previous is not None:
                old, detail, _ = previous
                if old.order > message.order or (old.order == message.order and (detail or not error)):
                    return
            displayed = payload.decode("utf-8", errors="backslashreplace") if error else message.payload
            self.unparsed_messages[key] = (message, error, displayed)
            if len(self.unparsed_messages) > 6:
                oldest = min(self.unparsed_messages, key=lambda k: self.unparsed_messages[k][0].order)
                del self.unparsed_messages[oldest]

    def checkin(self, source, when):
        with self.lock:
            previous = self.checkins.get(source)
            if previous is None or previous < when:
                self.checkins[source] = when

    def history_loaded(self, latest, success):
        if latest is not None:
            self.checkin("recorded", latest)
        with self.lock:
            self.history_status = ("None in 16-hour startup history or since startup" if success
                                   else "Startup history unavailable. Awaiting a check-in.")

    def publish(self, png):
        with self.lock:
            self.png, self.published_at = png, self.clock()

    def occupancy(self, received, lamps):
        with self.lock:
            self.floorplan = received, lamps

    def select_snapshot(self, token, until):
        with self.lock:
            if token is not self.snapshot_id:
                self.snapshot_png = None
            self.snapshot_id, self.snapshot_until = token, until

    def publish_snapshot(self, token, png):
        with self.lock:
            if token is self.snapshot_id and self.clock() < self.snapshot_until:
                self.snapshot_png = png
                self.published_at = self.clock()

    def image(self):
        with self.lock:
            if self.snapshot_png and self.clock() < self.snapshot_until:
                return self.snapshot_png
            return self.png

    def stats_html(self):
        with self.lock:
            topics = dict(self.mongo_topics)
            checkins = dict(self.checkins)
            mqtt, subscription = self.last_message, self.subscription
            feed, attempted, upload_detail = self.iotplotter
            if self.failed_filters:
                subscription += " — Failed or unconfirmed filters: " + ", ".join(self.failed_filters)
            floorplan, lamps = self.floorplan
            failures = sorted(self.unparsed_messages.values(), key=lambda entry: entry[0].order, reverse=True)
            history_status = self.history_status
            image_at, size = self.published_at, len((self.snapshot_png if self.clock() < self.snapshot_until else None) or self.png or b"")
        at, now = self.clock(), self.wall()

        def event(source, missing):
            when = checkins.get(source)
            return f"{timestamp(when)} ({elapsed((now - when).total_seconds())} ago)" if when else missing

        last_mongo = max(topics.values(), key=lambda receipt: receipt.tick, default=None)
        rows = [
            ("Daemon uptime", elapsed(at - self.started)), ("System uptime", system_uptime()),
            ("Main script last updated", main_script_updated()),
            ("Last recorded door check-in", event("recorded", history_status)),
            ("Last door activity announcement", event("activity", "None observed since startup")),
            ("MQTT subscriptions", subscription),
            ("Last floorplan message received", timestamp(floorplan) if floorplan else "Never"),
            ("Last MQTT message received", mqtt.describe(at) if mqtt else "None received"),
            ("Last Mongo change-topic message received", last_mongo.describe(at) if last_mongo else "None received"),
            ("Public board image", f"{size:,} bytes, cached {elapsed(at - image_at)} ago"
             if image_at is not None else "Awaiting first image"),
        ]

        def row(label, value):
            return f'<tr><th scope="row">{escape(label)}</th><td>{escape(value)}</td></tr>'

        details = "".join(row(label, value) for label, value in rows)
        if feed:
            label = timestamp(datetime.fromtimestamp(attempted, UTC)) if attempted is not None else "Awaiting first upload"
            link = f'<a href="https://iotplotter.com/user/feed/{escape(feed)}" rel="noreferrer">{label}</a>'
            suffix = " — " + escape(upload_detail) if upload_detail else ""
            details += f'<tr><th scope="row">IOTPlotter</th><td>{link}{suffix}</td></tr>'
        else:
            details += row("IOTPlotter", "unconfigured")
        lamps = sorted(lamps, key=lambda row: row[3].order if row[3] else 0, reverse=True)
        workshops = "".join(
            f'<tr><th scope="row">{escape(name)}</th><td>{escape(color or "None")}</td>'
            f'<td>{opacity:g}%</td><td>{timestamp(latest.when) if latest else "Never"}</td>'
            f'<td>{escape(latest.payload) if latest else ""}</td><td>{escape(latest.topic) if latest else ""}</td></tr>'
            for name, color, opacity, latest in lamps)
        unparsed = "".join(f'<tr><th scope="row">{escape(msg.topic)}</th><td>{timestamp(msg.when)}</td>'
                           f'<td>{escape(displayed)}</td><td>{escape(error or "")}</td></tr>' for msg, error, displayed in failures)
        receipts = "".join(row(topic, receipt.describe(at)) for topic, receipt in sorted(topics.items()))
        return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>WelcomePi statistics</title><style>
body {{ font: 1rem system-ui, sans-serif; margin: 1rem; }} table {{ border-collapse: collapse; }}
th, td {{ text-align: left; padding: .35rem .6rem; border-bottom: 1px solid #ccc; overflow-wrap: anywhere; }}
table.failures td {{ white-space: pre-wrap; }}
</style></head><body><h1>WelcomePi statistics</h1><table>{details}</table>
<h2>Workshop occupancy</h2><table><tr><th>Shop</th><th>Background color</th><th>Opacity</th><th>Last seen</th>
<th>Most recent payload</th><th>Most recent topic</th></tr>{workshops}</table>
<h2>Recent Unparsed messages</h2><table class="failures"><tr><th>Topic</th><th>Received</th><th>Payload</th><th>Error</th></tr>
{unparsed or '<tr><td colspan="4">None received since startup</td></tr>'}</table>
<h2>Mongo topics received</h2><table><tr><th>Topic</th><th>Last received</th></tr>
{receipts or '<tr><td colspan="2">None received since startup</td></tr>'}</table></body></html>""".encode("utf-8")


class BoardHandler(BaseHTTPRequestHandler):
    timeout = 5

    def do_GET(self):
        path = self.path.partition("?")[0]
        status, mime, headers = 200, "text/html; charset=utf-8", {}
        if path == "/index.html":
            body = VIEWER
            headers["Refresh"] = "180"
        elif path == "/stats.html":
            body = self.server.state.stats_html()
        elif path == "/index.image":
            body = self.server.state.image()
            if body is None:
                status, mime, body = 503, "text/plain", b"Waiting for the first public board image.\n"
                headers["Retry-After"] = "5"
            else:
                mime = "image/png"
        else:
            status, mime, body = 404, "text/plain", b"Not found\n"
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in headers.items():
            self.send_header(name, value)
        try:
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionError, TimeoutError):
            pass  # A viewer closed or moved on during delivery.

    def log_message(self, *_args):
        pass  # Periodic signage requests do not belong in the kiosk journal.


class BoardServer(ThreadingHTTPServer):
    def __init__(self, address, state):
        super().__init__(address, BoardHandler)
        self.state = state
        self.timeout = 0.5


def serve(state, stop, address=ADDRESS):
    while not stop.is_set():
        try:
            with BoardServer(address, state) as server:
                LOG.info("WelcomePi web service listening on %s:%d", *server.server_address)
                while not stop.is_set():
                    server.handle_request()
        except OSError as error:
            LOG.warning("WelcomePi web service unavailable on %s:%d (%s). Retrying in 30 seconds.", *address, error)
            stop.wait(30)
