"""Optional per-station, hourly PN532 counts. Only the publisher touches disk or HTTP."""
from http.client import HTTPException
import json
import logging
import os
from pathlib import Path
from queue import Empty, Queue
import re
from tempfile import NamedTemporaryFile
from threading import Thread
import time
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from .portal import NoRedirect
from .reader import NDEF_COMMANDS
from .state import PERSONAL_SECONDS


LOG = logging.getLogger(__name__)
GRAPHS = ("cards_read", "cards_member", "cards_invalid", "cards_unregistered", *NDEF_COMMANDS)
HOUR = 3600
RETENTION = 24 * HOUR
DETAIL_BYTES = 1024


def hour_start(seconds):
    return int(seconds // HOUR) * HOUR


def cache_path(feed, env):
    for key in ("XDG_RUNTIME_DIR", "RUNTIME_DIRECTORY"):
        directory = env.get(key)
        try:
            if directory and Path(directory).is_dir():
                return Path(directory) / f"welcomepi-iotplotter-{feed}.json"
        except OSError:
            LOG.warning("Cannot inspect %s for IoTPlotter history", key)
    return None


def restore(path, feed, now):
    if path is None:
        return {}
    try:
        with path.open("rb") as source:
            raw = source.read(65537)
        if len(raw) > 65536:
            raise ValueError
        data = json.loads(raw)
        if (not isinstance(data, dict) or data.get("version") != 1 or data.get("feed") != feed
                or not isinstance(data.get("hours"), dict)):
            raise ValueError
        rows = {}
        for key, counts in data["hours"].items():
            start = int(key)
            if (start % HOUR or start > now or str(start) != key or not isinstance(counts, dict)
                    or not counts.keys() <= set(GRAPHS)
                    or not all(type(v) is int and v >= 0 for v in counts.values())
                    or sum(v for graph, v in counts.items() if graph != "cards_read") > counts.get("cards_read", 0)):
                raise ValueError
            rows[start] = counts
        return rows
    except FileNotFoundError:
        pass
    except (OSError, ValueError, RecursionError):
        LOG.warning("Could not restore IoTPlotter history, starting with empty counts")
    return {}


def save(path, feed, rows):
    # Replace only complete files. NamedTemporaryFile creates a private file.
    output = NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False)
    try:
        with output:
            json.dump({"version": 1, "feed": feed, "hours": rows}, output)
        os.replace(output.name, path)
    finally:
        Path(output.name).unlink(missing_ok=True)


def publish(feed, key, rows):
    data = {graph: [{"epoch": start, "value": counts.get(graph, 0)} for start, counts in rows.items()]
            for graph in GRAPHS}
    request = Request(f"https://iotplotter.com/api/v2/feed/{feed}",
                      data=json.dumps({"data": data}).encode(),
                      headers={"api-key": key, "Content-Type": "application/json"})
    with build_opener(NoRedirect()).open(request, timeout=5) as response:
        return response.status


def preview(raw, key):
    # The LAN stats page is public. Redact a reflected key even if it straddles
    # the preview boundary, and never copy the response into logs or the cache.
    secret = key.encode()
    boundary = raw.find(secret, max(0, DETAIL_BYTES - len(secret) + 1))
    end = boundary if 0 <= boundary < DETAIL_BYTES else DETAIL_BYTES
    safe = raw[:end].replace(secret, b"[redacted]")
    detail = safe[:DETAIL_BYTES].decode("utf-8", errors="replace").strip()
    return detail + ("…" if len(raw) > end or len(safe) > DETAIL_BYTES else "")


def rejection_detail(error, key):
    try:
        body = error.read(DETAIL_BYTES + len(key))
    except (OSError, HTTPException, ValueError):
        body = b""
    raw = body if body.strip() else str(error.reason or "").encode("utf-8")
    return preview(raw, key)


class History:
    """Single-owner counters. A missing interval means no verified reader coverage."""
    def __init__(self, feed, key, path, now, stats=None):
        self.feed, self.key, self.path = feed, key, path
        self.stats = stats
        self.rows = restore(path, feed, now)
        self.dirty = False
        self.full_hour = None
        self.retry_at = self.delay = 0

    def advance(self, now):
        current = hour_start(now)
        cutoff = current - RETENTION
        expired = [stamp for stamp in self.rows if stamp < cutoff]
        if expired:
            for stamp in expired:
                del self.rows[stamp]
            LOG.warning("Discarded %d expired IoTPlotter hours", len(expired))
            self.dirty = True
        if self.full_hour is not None and self.full_hour < current:
            for stamp in range(max(cutoff, self.full_hour), current, HOUR):
                self.rows.setdefault(stamp, {})
            self.full_hour = current
            self.dirty = True

    def record(self, name, stamp):
        if name in ("connected", "disconnected"):
            self.advance(stamp)
            # Only complete uninterrupted hours qualify for automatic zeros.
            self.full_hour = None
            if name == "connected":
                start = hour_start(stamp)
                self.full_hour = start if stamp == start else start + HOUR
            return
        if name == "cards_read":
            self.rows.setdefault(stamp, {})
        if stamp in self.rows and name in GRAPHS:
            row = self.rows[stamp]
            row[name] = row.get(name, 0) + 1
            self.dirty = True

    def checkpoint(self):
        if self.path and self.dirty:
            try:
                save(self.path, self.feed, self.rows)
            except OSError:
                LOG.warning("IoTPlotter cache unavailable, continuing in memory")
                self.path = None
        self.dirty = False

    def flush(self, now, tick):
        self.advance(now)
        self.checkpoint()
        if tick < self.retry_at:
            return
        # A member lookup or an NDEF read may finish in the following hour.
        ready = {stamp: self.rows[stamp] for stamp in sorted(self.rows)
                 if stamp + HOUR + PERSONAL_SECONDS <= now}
        if not ready:
            return
        if self.stats:
            self.stats.set_iotplotter(self.feed, now, "Uploading")
        try:
            status = publish(self.feed, self.key, ready)
            detail = "" if status == 200 else f"HTTP {status}"
        except HTTPError as error:
            status = error.code
            with error:
                detail = f"HTTP {status} {rejection_detail(error, self.key)}".rstrip()
        except (OSError, HTTPException, ValueError) as error:
            status = None
            reason = getattr(error, "reason", error)
            if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
                detail = "Upload timed out"
            else:
                message = preview(str(reason).encode("utf-8", errors="replace"), self.key)
                detail = f"Upload failed ({message or type(reason).__name__})"
        if self.stats:
            self.stats.set_iotplotter(self.feed, now, detail)
        if status == 200:
            for stamp in ready:
                del self.rows[stamp]
            self.dirty = True
            self.checkpoint()
            if self.delay:
                LOG.info("IoTPlotter delivery recovered")
            self.delay = self.retry_at = 0
            return
        transient = status is None or status in (408, 429) or status >= 500
        self.delay = min(HOUR, self.delay * 2 or 60) if transient else HOUR
        self.retry_at = tick + self.delay
        LOG.warning("IoTPlotter delivery failed (%s), retry in %ds",
                    f"HTTP {status}" if status else "network error", self.delay)


class Reporter:
    def __init__(self, feed, key, stats=None):
        self.feed, self.key, self.stats = feed, key, stats
        self.events = Queue()
        self.thread = Thread(target=self.run, name="IoTPlotter", daemon=True)

    def count(self, graph, hour):
        self.events.put((graph, hour))

    def reader(self, connected, at):
        self.events.put(("connected" if connected else "disconnected", at))

    def close(self):
        self.events.put(None)
        self.thread.join(timeout=7)

    def run(self):
        history = History(self.feed, self.key, cache_path(self.feed, os.environ), time.time(), self.stats)
        while True:
            try:
                event = self.events.get(timeout=10)
            except Empty:
                history.flush(time.time(), time.monotonic())
                continue
            if event is not None:
                # Coalesce the initial UID detection and its classification.
                time.sleep(.25)
            while event is not None:
                history.record(*event)
                try:
                    event = self.events.get_nowait()
                except Empty:
                    break
            if event is None:
                history.advance(time.time())
                history.checkpoint()
                return
            history.flush(time.time(), time.monotonic())


def start(settings, stats=None):
    feed, key = settings.iotplotter_feed_id, settings.iotplotter_api_key
    if not feed and not key:
        return None
    if not re.fullmatch("[0-9]+", feed) or not re.fullmatch("[!-~]+", key):
        LOG.warning("IoTPlotter disabled, check IOTPLOTTER_FEED_ID and IOTPLOTTER_API_KEY")
        return None
    if stats:
        stats.set_iotplotter(feed)
    reporter = Reporter(feed, key, stats)
    reporter.thread.start()
    return reporter
