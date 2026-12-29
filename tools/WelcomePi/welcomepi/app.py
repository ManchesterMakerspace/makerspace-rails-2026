"""Single-owner display loop. Reader, broker, database and Slack work run off-thread."""
from collections import defaultdict
from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from math import ceil
import random
from queue import Empty, Queue
from subprocess import SubprocessError
from threading import Event, Lock, Thread
import time
from xml.etree.ElementTree import ParseError

from PIL import Image
from pymongo.errors import PyMongoError

from urllib.error import HTTPError

from . import feeds, iotplotter, polling
from .directory import DirectoryReader, directory_http_error
from .attendance import Attendance
from .data import RailsData, database_provider
from .floorplan import FloorPlan, body_fields
from .floorplan_render import draw_floorplan
from .impact import WeeklyImpact, read_impact
from .inputs import INFORMATION_SCREENS_BY_COLLECTION, listen_mqtt
from .ledger import Details, LedgerData, Suggestion
from .logs import AVATAR_LOG, NDEF_LOG, SNAPSHOT_LOG, driver_detail
from .occupancy import Artwork, Occupancy
from . import portal
from .cloud import draw_cloud
from .reader import NDEF_COMMANDS, read_nfc
from .recent import RecentCheckins
from .render import VARIANT_COUNT, agenda_complete, agenda_ready, attendance_panel, information_pages, lamp_strip, render, scan_reminder, snapshot_tile
from .snapshot import Snapshot, camera_name, load_snapshot
from .station import StationConnection
from .data import PersonalSchedule
from .state import ApprovalScope, CardMatch, Directory, EASTERN, INFORMATION_TITLES, PERSONAL_SECONDS, SLEEP_SECONDS, Screen, UTC, uid_key
from .tool_tour import Tour
from .web import WebState, serve, system_statistics
from .web_board import DisplayedBoard, WebBoard


LOG = logging.getLogger(__name__)
# Coalesce bursts, leaving time for the query and repaint within 30 seconds.
CHANGE_REFRESH_SECONDS = 15
IMPACT_SPOTLIGHT_SECONDS = 60
TAP_BADGE_SECONDS = 2
DIRECTORY_HOLD_SECONDS = 10 * 60


@dataclass(frozen=True)
class LocalTap:
    uid: str
    at: float
    read_ndef: Event
    retap_visit: int | None = None
    hour: int | None = None


class Kiosk:
    def __init__(self, settings, rails, ledger, display, *, clock=time.monotonic,
                 wall=lambda: datetime.now(UTC)):
        self.settings, self.rails, self.ledger, self.display = settings, rails, ledger, display
        self.clock, self.wall = clock, wall
        self.stats = WebState(clock, wall)
        self.web_board = WebBoard(self.stats, settings)
        self.events = Queue()
        self.snapshot_slot = Lock()
        self.snapshot_work = ThreadPoolExecutor(1, "camera-snapshot")
        self.map_work = ThreadPoolExecutor(1, "floorplan-snapshot")
        self.pending_photo = self.active_photo = self.public_photo_token = None
        self.snapshot_source = self.photo_wait_reason = None
        self.pending_until = self.active_until = 0
        self.photo_dirty = False
        self.work = ThreadPoolExecutor(3, "agenda")
        self.identity_work = ThreadPoolExecutor(2, "directory")
        self.jobs = {}
        self.screen = Screen(clock())
        self.floorplan = FloorPlan(settings, self.screen.last_activity)
        self.tour = None
        hours = settings.reservation_hours
        self.screen.reservation_heading = f"Reservations in the next {hours:g} hour{'s' if hours != 1 else ''}"
        self.attendance = Attendance(settings, self.submit, clock)
        self.station = rails.station if settings.reservation_token else None
        self.agenda_changes = set()
        self.agenda_refresh_after = {}
        self.personal_schedule = None
        self.fallback_due = 0
        self.stripe_rows = ()
        self.stripe_revision = 0
        self.stripe_due = 0
        self.stripe_refresh_after = 0
        self.directory = Directory()
        self.recent = RecentCheckins()
        # Subscribe before reading history when possible. A disconnected broker
        # must not prevent the startup board from showing the MongoDB seed.
        self.recent_seed_due = clock() + 5
        self.connected = self.trusted = False
        self.epoch = self.revision = 0
        self.generation, self.directory_revision = None, 0
        self.required_revision = 0
        self.buffer_overflow = False
        self.directory_reader = DirectoryReader(rails)
        self.directory_hold_until = 0
        self.directory_backoff = 0
        self.legacy_barriers = {}
        self.pause_token = Event()
        self.paused = False
        self.during_load = None
        self.next_snapshot = 0
        self.waiting = defaultdict(list)
        self.sequence = self.last_accepted = 0
        self.latest_uid = self.preview_sequence = None
        self.local_tap = None
        self.visible_date = None
        self.tap_badge = None
        self.tap_badge_started = 0
        self.tap_badge_phase = 0
        self.date_scan = None
        self.day = wall().astimezone(EASTERN).date()
        self.last_local_scan = float("-inf")
        self.last_reminder_activity = float("-inf")
        self.reader_connected = False
        self.reporter = None
        self.reminder_requested = False
        self.visible_reminder = None
        self.drawn_generation = -1
        self.data = {}
        self.board_data = {}
        if settings.reservation_scope:
            self.board_data["attendance_enabled"] = False
        self.feed_cache = {"bounties": feeds.FeedEntry(3600), "leaders": feeds.FeedEntry(3600),
                           "events": feeds.FeedEntry(21600, requested=False)}
        self.next_recent_refresh = 0
        self.page = 0
        self.page_count = 1
        self.next_page = self.next_refresh = 0
        self.next_spotlight = 0
        self.shop_colors = portal.FALLBACK_COLORS
        self.cloud_cancel = None
        self.last_information_refresh = float("-inf")
        self.last_display_activity = self.screen.last_activity
        self.visible_visit = None
        self.next_variant = {"board": 0, "welcome": 1, "agenda": 2, "details": 3, "checkouts": 0}
        self.presented_agenda = None
        self.next_variant.update(dict.fromkeys(INFORMATION_TITLES, 0))
        self.variant = 0
        self.layout_started = self.screen.entered
        self.dimmed = False
        self.dirty = True
        self.retry_paint_at = 0
        self.greeting_started = None
        self.uids_after_paint = set()
        self.occupancy = Occupancy()
        self.lamps = None
        self.strip_dirty = False
        self.next_decay = clock() + settings.floorplan_decay_interval_seconds
        try:
            self.install_art(Artwork.load(settings.floorplan_svg_path, settings.floorplan_tiles))
        except (OSError, ValueError, LookupError, ParseError, SubprocessError) as error:
            LOG.warning("Occupancy strip unavailable: %s", error)

    def install_art(self, art):
        self.occupancy.install(art)
        self.update_lamps(True)
        if self.screen.page == "board" or self.screen.page in INFORMATION_TITLES:
            self.dirty = True  # A new viewBox can change the page layout.

    def update_lamps(self, changed):
        self.stats.occupancy(self.occupancy.last_receipt, self.occupancy.rows())
        if changed:
            snapshot = self.occupancy.snapshot()
            if snapshot != self.lamps:
                self.lamps = snapshot
                self.strip_dirty = True

    def emit(self, *event):
        if event[0] == "camera_snapshot":
            _, message, payload = event
            source = f"Snapshot #{message.order} on {message.topic!r}"
            mapped = bool(self.settings.snapshot_topics) and any(
                self.floorplan.target(message.topic, body_fields(payload)[0]))
            shared = self.snapshot_slot.acquire(blocking=False)
            if mapped:
                self.events.put(("map_camera", message, payload, shared))
            if not shared:
                if mapped:
                    SNAPSHOT_LOG.info("%s routed to floor plan only (QR slot busy)", source)
                else:
                    SNAPSHOT_LOG.info("%s ignored (another snapshot is still processing or waiting for a QR)", source)
                return
            self.snapshot_source = source
            try:
                self.snapshot_work.submit(self.fetch_photo, message, payload, mapped)
            except RuntimeError:  # Broker shutdown can overlap executor shutdown.
                SNAPSHOT_LOG.info("%s ignored (snapshot worker is shutting down)", source)
                self.release_snapshot()
            return
        self.events.put(event)

    def release_snapshot(self):
        # Clear the receipt before the MQTT thread can claim the slot for its successor.
        self.snapshot_source = None
        self.snapshot_slot.release()

    def fetch_photo(self, message, payload, mapped, *, qr=True):
        source = self.snapshot_source if qr else f"Map snapshot #{message.order} on {message.topic!r}"
        thumbnail = None
        try:
            image, caption = load_snapshot(payload, message.when, self.settings.snapshot_max_bytes, source,
                                            insecure=self.settings.snapshot_insecure)
            if mapped:
                # Never resize the public QR image in place.
                thumbnail = image.copy() if qr else image
                thumbnail.thumbnail((640, 480))
        except Exception as error:
            thumbnail = None
            if qr:
                self.stats.unparsed(message, payload, str(error) or type(error).__name__)
                self.release_snapshot()
            else:
                SNAPSHOT_LOG.warning("%s unavailable (%s)", source, type(error).__name__)
        else:
            if qr:
                self.emit("photo_ready", Snapshot(image, caption, camera_name(message.topic)), self.clock() + 30)
        if mapped:
            self.emit("map_photo", message.order, thumbnail, qr)

    def report_photo_wait(self, at):
        if self.pending_photo is None:
            return
        if self.screen.page == "sleep":
            reason = "display is asleep"
        elif at < self.retry_paint_at:
            reason = "HDMI presentation failed, retry pending"
        elif not self.display.output or self.display.lost_signal:
            reason = "HDMI is disconnected"
        elif self.visible_reminder:
            reason = "scan prompt covers the QR"
        else:
            page = "greeting" if self.screen.greeting else self.screen.page
            if page in ("agenda", "checkouts", "details", "greeting", "welcome"):
                page = f"personalized {page}"
            reason = f"no visible QR on the {page} page"
        if reason != self.photo_wait_reason:
            SNAPSHOT_LOG.info("%s display deferred (%s)", self.snapshot_source, reason)
            self.photo_wait_reason = reason

    def expire_photos(self, at):
        if self.pending_photo is not None and at >= self.pending_until:
            SNAPSHOT_LOG.info("%s not displayed within 30 seconds (%s)", self.snapshot_source,
                              self.photo_wait_reason or "no successful HDMI presentation")
            self.pending_photo = None
            self.release_snapshot()
        if self.active_photo is not None and at >= self.active_until:
            self.active_photo = self.public_photo_token = None
            self.stats.select_snapshot(None, 0)
            if self.screen.page in ("board", "agenda") and not self.display.lost_signal:
                self.photo_dirty = True

    def reads_paused(self):
        at = self.clock()
        return (self.screen.page == "sleep" or at - self.screen.last_activity >= SLEEP_SECONDS or
                (self.screen.page == "board" and at - self.last_display_activity >= self.settings.dim_after_minutes * 60))

    def periodic(self, name):
        if name == "snapshot" and self.directory_hold_until and self.waiting:
            return False  # A post-hold tap may need to wake a sleeping display.
        return name not in ("lookup", "verify_command", "attendance_confirm", "attendance_preview", "cloud_image",
                            "floorplan_art", "information_layout", "system_statistics")

    def sync_pause(self):
        paused = self.reads_paused()
        if paused == self.paused:
            return
        self.paused = paused
        if paused:
            self.pause_token.set()
            for (name, tag), future in list(self.jobs.items()):
                if self.periodic(name) and future.cancel():
                    del self.jobs[name, tag]
                    self.deferred(name)
        else:
            self.pause_token = Event()
        if self.clock() >= self.next_snapshot:
            self.trusted = False

    def deferred(self, name):
        if name == "snapshot":
            self.during_load = None
            self.request_directory_refresh()
        elif name == "recent":
            self.recent_seed_due = 0
        elif name in ("stripe", "station"):
            self.stripe_due = self.fallback_due = 0
        elif name not in self.feed_cache:
            self.next_refresh = 0

    def submit(self, name, tag, function, *args, identity=False):
        key = (name, tag)
        if key in self.jobs:
            return
        pool = self.identity_work if identity else self.work
        if self.periodic(name):
            if self.reads_paused():
                self.deferred(name)
                return
            token = self.pause_token
            future = pool.submit(polling.run, lambda: token.is_set() or self.reads_paused(), function, *args)
        else:
            future = pool.submit(function, *args)
        self.jobs[key] = future
        future.add_done_callback(lambda done: self.emit("result", name, tag, done))

    def request_directory_refresh(self):
        # MQTT reconnects and gaps invalidate the cache, but must respect retry deadlines.
        if not self.directory_hold_until and not self.directory_backoff:
            self.next_snapshot = 0

    def back_off_directory(self):
        self.trusted = False
        self.directory_backoff = polling.next_retry_delay(self.directory_backoff)
        self.next_snapshot = self.clock() + self.directory_backoff

    def reset_directory(self, connected):
        self.clear_attendance()
        if connected:
            self.stripe_revision += 1
            self.stripe_due = 0
        previous = self.jobs.get(("snapshot", self.epoch))
        if previous is not None and previous.cancel():
            del self.jobs["snapshot", self.epoch]
        # A running read still owns the retry decision. Discard its rows after
        # reconnect, but don't start overlapping requests or lose an HTTP denial.
        self.epoch += 1
        self.revision += 1
        self.connected, self.trusted = connected, False
        self.during_load = None
        self.request_directory_refresh()
        self.cancel_ndef()
        self.discard_scans(list(self.waiting), "identity cache reset")
        if self.screen.member or self.screen.info_uid:
            self.screen.show("board", self.clock())
        self.screen.pending = None

    def change(self, collection, operation, doc):
        self.information_changed(collection, self.clock())
        self.revision += 1
        if self.attendance.affected_by(collection, doc, self.directory.cards.get(doc["_id"])):
            self.clear_attendance()
        if collection == "cards":
            previous = self.directory.cards.get(doc["_id"])
            # A tap observed before reassignment must never greet the new
            # owner. An unknown prior UID can affect any unresolved lookup.
            if previous is None and operation != "insert":
                self.cancel_ndef()
                self.discard_scans(list(self.waiting), "card assignment changed")
            else:
                uids = [uid_key(previous["uid"]) if previous else None, uid_key(doc.get("uid"))]
                if self.local_tap and self.local_tap.uid in uids:
                    self.cancel_ndef()
                self.discard_scans(uids, "card assignment changed")
        self.directory.update(collection, operation, doc)
        if self.screen.info_uid and self.screen.info_uid in self.directory.by_uid:
            self.screen.show("board", self.clock())
        if self.trusted and not self.legacy_barriers:
            now = self.wall()
            self.recent.resolve(self.directory, now)
            self.update_recent_board(now)
            self.screen.reconcile(self.directory, now, self.clock())
        else:
            # A direct lookup may have opened a page before the snapshot finished.
            def touches(member):
                if member is None:
                    return False
                if collection == "members":
                    return doc["_id"] == member.member_id
                return doc["_id"] == member.card_id or uid_key(doc.get("uid")) == uid_key(member.uid)
            if touches(self.screen.member):
                self.screen.show("board", self.clock())
            elif touches(self.screen.pending):
                self.screen.pending = None

    def legacy_change(self, collection, operation, doc):
        # Legacy deliveries have no cursor and updateLookup can observe a later write.
        # They can close a visit immediately. Only ordered data may grant one.
        key = doc["_id"]
        cached = (self.directory.cards if collection == "cards" else self.directory.members).get(key)
        expected = None if operation == "delete" else doc
        member = self.screen.member
        active_key = member and key == (member.member_id if collection == "members" else member.card_id)
        if expected == cached and self.trusted and not self.legacy_barriers and not (active_key and cached is None):
            return
        self.information_changed(collection, self.clock())
        self.legacy_barriers[collection, key] = (int(self.wall().timestamp()) + 5, expected)
        self.cancel_ndef()
        self.screen.pending = None
        if self.attendance.affected_by(collection, doc, cached):
            self.clear_attendance()
        self.discard_scans(list(self.waiting), "unsequenced directory change")
        self.revision += 1
        uids = {uid_key(row.get("uid")) for row in (doc, cached) if row}
        if active_key or (collection == "cards" and
                ((member and uid_key(member.uid) in uids) or (self.screen.info_uid and self.screen.info_uid in uids))):
            self.screen.show("board", self.clock())

    def directory_batch(self, generation, after, revision, changes):
        if generation == self.generation and revision <= self.directory_revision:
            return
        if generation == self.generation:
            self.required_revision = max(self.required_revision, revision)
        if self.during_load is not None and not self.buffer_overflow:
            if len(self.during_load) < 128:
                self.during_load.append((generation, after, revision, changes))
            else:
                # Finish this pinned read, then repair from its revision.
                self.during_load.clear()
                self.buffer_overflow = True
        if generation != self.generation or after != self.directory_revision or changes is None:
            self.revision += 1
            self.trusted = False
            self.request_directory_refresh()
            self.clear_attendance()
            self.cancel_ndef()
            self.screen.pending = None
            self.discard_scans(list(self.waiting), "directory gap")
            if generation == self.generation:
                for change in changes or ():
                    self.change(*change)
            if self.screen.member or self.screen.info_uid:
                self.screen.show("board", self.clock())
            return
        for collection, operation, doc in changes:
            key = (collection, doc["_id"])
            barrier = self.legacy_barriers.get(key)
            if barrier and barrier[1] == (None if operation == "delete" else doc):
                del self.legacy_barriers[key]
            self.change(collection, operation, doc)
        self.directory_revision = revision

    def discard_scans(self, uids, reason):
        for uid in uids:
            self.accept(None, self.waiting.pop(uid_key(uid), ()), reason)

    def accept(self, member, scans, reason="card or membership is ineligible", *, unidentified=False,
               ndef_pending=False, registered=False):
        for seq, local, at, source, record, hour in scans:
            now = self.wall()
            if hour is not None and self.clock() - at < PERSONAL_SECONDS:
                if member and member.valid(now):
                    self.reporter.count("cards_member", hour)
                elif registered or member:
                    self.reporter.count("cards_invalid", hour)
            if (local and self.screen.page == "tool" and self.tour and self.tour.claim == seq
                    and self.screen.visit == self.tour.visit and seq >= self.last_accepted):
                self.clear_attendance()
                if member and member.valid(now) and self.clock() - at < PERSONAL_SECONDS:
                    self.local_tap = None
                    self.tour.send(member, self.clock())
                    continue
                self.screen.show("board", self.clock())
            if member is None or not member.valid(now):
                if local and seq == self.date_scan and not ndef_pending:
                    self.reject_scan()
                remaining = self.directory_hold_until - self.clock()
                if remaining > 0:
                    if local:
                        NDEF_LOG.info("NDEF skipped at %s (directory lookup paused)", source)
                    LOG.warning("Card scan at %s skipped during directory hold, retry in %ds",
                                source, ceil(remaining))
                    continue
                if local:
                    if not ndef_pending:
                        NDEF_LOG.info("NDEF skipped at %s (%s)", source, reason)
                    LOG.info("Card scan at %s, member unknown", source)
                level = logging.ERROR if not local and unidentified else logging.WARNING
                LOG.log(level, "No valid member found at %s (%s)", source, reason)
                continue
            if record is not None:
                self.recent.add(record.with_member(member), now)
                self.update_recent_board(now)
            if local:
                if seq == self.date_scan:
                    self.date_scan = None
                self.attendance.identify(uid_key(member.uid), at, "member", member)
            if seq < self.last_accepted or self.clock() - at >= PERSONAL_SECONDS:
                LOG.warning("Card scan at %s ignored: %s", source,
                            "superseded by a newer scan" if seq < self.last_accepted else "expired during lookup")
                continue
            LOG.info("Card scan at %s, member %s", source, f"{member.first} {member.last}".strip())
            if self.screen.page == "welcome" and seq == self.preview_sequence:
                # This lookup belongs to the record whose large greeting was painted.
                self.screen.enrich_greeting(member)
                self.preview_sequence = None
                self.load_agenda(self.screen_tag(), member, now)
                self.next_refresh = float("inf")
                continue
            self.last_accepted = seq
            self.screen.tick(at, now)
            generation = self.screen.generation
            self.screen.scan(member, local, at)
            if generation != self.screen.generation and self.screen.page == "agenda":
                self.greeting_started = at

    def resolve(self, uid):
        scans = self.waiting[uid]
        if self.clock() >= self.next_snapshot:
            self.trusted = False
        if self.directory_hold_until:
            if self.clock() < self.directory_hold_until:
                self.accept(None, self.waiting.pop(uid))
            # A tap at or after expiry waits for the new directory result. In
            # particular, a wake-up tap must survive a replacement snapshot.
            return
        ready = self.trusted and not self.legacy_barriers
        member = self.directory.lookup(uid, self.wall()) if ready else None
        if member:
            del self.waiting[uid]
            self.accept(member, scans)
        elif ready and self.local_tap and self.local_tap.uid == uid and uid not in self.directory.by_uid:
            # The synchronized snapshot contains every registered card, including ineligible ones.
            pending = self.allow_ndef(uid)
            self.accept(None, self.waiting.pop(uid), "unregistered card", unidentified=True, ndef_pending=pending)
        else:
            self.submit("lookup", (uid, self.revision), self.rails.scan_identity, uid, self.wall(), identity=True)

    def allow_ndef(self, uid):
        tap = self.local_tap
        if tap and tap.uid == uid and self.clock() - tap.at < PERSONAL_SECONDS:
            NDEF_LOG.info("No matching member card, reading NDEF")
            tap.read_ndef.set()
            return True
        return False

    def cancel_ndef(self):
        if self.local_tap and self.local_tap.read_ndef.is_set():
            self.reject_scan()
        self.local_tap = None

    def card_command(self, uid, request, command, *, verified=False):
        tap = self.local_tap
        if not tap or tap.read_ndef is not request or uid != tap.uid or not request.is_set():
            return
        if command not in NDEF_COMMANDS or self.directory_hold_until:
            # Only the original authorized reader request can report a completed miss.
            if (command is None and tap.hour is not None and not self.directory_hold_until
                    and self.clock() - tap.at < PERSONAL_SECONDS):
                self.reporter.count("cards_unregistered", tap.hour)
            self.cancel_ndef()
            return
        if not verified and (not self.trusted or self.legacy_barriers or self.clock() >= self.next_snapshot):
            self.submit("verify_command", (uid, self.revision, request, command), self.rails.scan_identity,
                        uid, self.wall(), identity=True)
            return
        at = self.clock()
        if (not verified and uid in self.directory.by_uid) or at - tap.at >= PERSONAL_SECONDS:
            self.cancel_ndef()
            return
        self.local_tap = None
        self.date_scan = None
        if tap.hour is not None:
            self.reporter.count(command, tap.hour)
        matched = command
        wild = command == "wild"
        if wild:
            command = random.choice(tuple(INFORMATION_TITLES))
        if command != "reservations":
            self.clear_attendance()
        if command == "reservations":
            self.attendance.identify(uid, tap.at, command)
            self.dirty = True
        if tap.retap_visit is not None:
            self.screen.tick(at, self.wall())
            if self.screen.visit != tap.retap_visit or self.screen.info_uid != uid:
                return
            if not wild:
                if command == self.screen.page == "skills" and (days := self.screen.next_skills_days):
                    self.screen.skills_days = days
                    self.screen.generation += 1
                elif command == self.screen.page == "tool" and self.tour:
                    self.tour.advance(at)
                NDEF_LOG.info("NDEF command %r retained current screen %r", matched, self.screen.page)
                return
        if self.screen.info_uid == uid and not (wild and self.screen.wild):
            NDEF_LOG.info("NDEF command %r retained current screen %r", matched, self.screen.page)
            return
        if command == "floorplan" and self.floorplan.artwork is None:
            NDEF_LOG.warning("Room map unavailable, ignoring floorplan card")
            return
        self.screen.show_information(command, uid, at)
        if command == "floorplan":
            self.floorplan.tap(tap.at)
            NDEF_LOG.info("NDEF command %r launching screen 'floorplan' (Room activity)", matched)
            return
        self.screen.wild = wild
        title = self.screen.reservation_heading if command == "reservations" else INFORMATION_TITLES[command]
        NDEF_LOG.info("NDEF command %r launching screen %r (%s)", matched, command, title)
        LOG.info("Local information card opened %s", command)

    def result(self, name, tag, future):
        if self.jobs.get((name, tag)) is not future:
            return
        del self.jobs[name, tag]
        if future.cancelled():
            if name == "snapshot" and tag == self.epoch:
                self.deferred(name)
            return
        error = future.exception()
        if isinstance(error, CancelledError):
            if name == "cloud_image":
                return  # A superseded layout needs no database retry.
            if name != "snapshot" or tag == self.epoch:
                self.deferred(name)
            return
        if name in self.feed_cache:
            entry = self.feed_cache[name]
            entry.complete(self.clock(), None if error else future.result(), stale=tag != ("feed", entry.revision))
            self.present_feed(name)
            return
        if error and self.station and self.station.online and (name == "reservations" or
                (name == "information" and self.screen.page == "reservations")):
            self.station.online = False
            self.set_attendance_enabled(False)
            self.clear_attendance()
            self.stripe_due = self.clock()
            self.agenda_changes.add("reservations")
        if name.startswith("attendance_"):
            if error and self.station and (not hasattr(error, "code") or error.code >= 500 or error.code == 401):
                self.station.online = False
                self.set_attendance_enabled(False)
                self.stripe_due = self.clock()
            if error:
                LOG.warning("Reservation scan service unavailable (%s)", type(error).__name__)
            self.attendance.result(name, tag[0], None if error else future.result())
            if name == "attendance_confirm":
                self.information_changed("reservations", self.clock())
                self.next_refresh = self.clock()
            self.dirty = True
            return
        if name == "station":
            snapshot = None if error else future.result()
            if not snapshot or not snapshot.station_id:
                # Even an invalidated request may have hit an unavailable server.
                self.stripe_refresh_after = self.clock() + 60
            if tag != (self.stripe_revision,):
                return
            previous = self.station.metadata
            if error:
                self.station.online = False
                self.stripe_due = self.stripe_refresh_after
                if self.clock() >= self.fallback_due and self.has_display_scope():
                    if self.reads_paused():
                        self.stripe_due = 0
                    else:
                        self.submit("stripe", tag, self.rails.reservation_stripe, self.wall())
                        self.fallback_due = self.clock() + self.settings.stripe_refresh_minutes * 60
            else:
                self.station.install(snapshot)
                self.stripe_rows = snapshot.rows
            self.set_attendance_enabled(self.station.online and self.has_display_scope())
            if previous != self.station.metadata:
                self.clear_attendance()
                self.agenda_changes.add("reservations")
                if self.screen.page == "reservations":
                    self.next_refresh = self.clock()
            return
        if name == "stripe":
            if error:
                self.stripe_refresh_after = self.clock() + 60
            if tag == (self.stripe_revision,):
                self.stripe_rows = None if error else future.result()
                if error:
                    LOG.warning("Reservation stripe unavailable (%s)", type(error).__name__)
            return
        if name == "floorplan_art":
            if error:
                LOG.warning("Occupancy strip reload failed: %s", error)
            else:
                self.install_art(future.result())
            return
        if error:
            if name == "snapshot" and isinstance(error, HTTPError):
                LOG.error("Directory sync failed. %s", directory_http_error(error))
                error.close()
            elif name == "palette":
                LOG.warning("Shop color palette unavailable (%s); using cached colors", type(error).__name__)
            elif name in ("information", "information_layout", "cloud_image") and not isinstance(error, PyMongoError):
                LOG.warning("Information screen unavailable (%s)", type(error).__name__)
            elif name == "avatar":
                detail = driver_detail(error) if isinstance(error, PyMongoError) else type(error).__name__
                AVATAR_LOG.error("Custom Ledger avatar %s unavailable: %s", tag[2].file_id, detail)
            else:
                LOG.error("MongoDB %s failed: %s", name, driver_detail(error))
        value = None if error else future.result()
        if name == "snapshot":
            if not error and (tag != self.epoch or self.during_load is None):
                self.back_off_directory()
                return
            buffered, self.during_load = self.during_load, None
            retrying = bool(self.directory_hold_until)
            self.directory_hold_until = 0
            if value is None:
                self.trusted = False
                if isinstance(error, HTTPError) and 400 <= error.code < 500:
                    self.directory_backoff = 0
                    self.directory_hold_until = self.clock() + DIRECTORY_HOLD_SECONDS
                    self.next_snapshot = self.directory_hold_until
                    if error.code == 410:
                        self.generation = None  # The next read must rebuild the expired journal.
                    LOG.warning("Directory requests and card lookups paused for 10 minutes (HTTP %d)", error.code)
                    self.discard_scans(list(self.waiting), "directory request denied")
                else:
                    self.back_off_directory()
                if not retrying or self.directory_hold_until:
                    self.cancel_ndef()
                self.screen.pending = None
                self.clear_attendance()
                if self.screen.member or self.screen.info_uid:
                    self.screen.show("board", self.clock())
                self.revision += 1
                if retrying:
                    for uid in list(self.waiting):
                        self.resolve(uid)
                return
            self.next_snapshot = self.check_started + 300
            self.trusted = self.connected and self.clock() < self.next_snapshot
            self.legacy_barriers = {key: barrier for key, barrier in self.legacy_barriers.items()
                                    if barrier[0] >= value.verified_seconds}
            if self.legacy_barriers:
                self.trusted = False
                self.next_snapshot = self.clock() + 12
            if value.snapshot is not None:
                self.directory = value.snapshot
                self.rails.directory_members = self.directory.members
                self.revision += 1
                if not retrying:
                    self.cancel_ndef()
                    self.discard_scans(list(self.waiting), "directory snapshot replaced")
                self.clear_attendance()
            for change in value.changes:
                self.change(*change)
            if value.generation != self.generation:
                self.required_revision = value.revision
            self.generation, self.directory_revision = value.generation, value.revision
            for batch in buffered:
                self.directory_batch(*batch)
            if self.buffer_overflow or self.directory_revision < self.required_revision:
                # A valid but lagging head is still a failed repair. Replaying a
                # gap must not spin on /head or restore trust in an older revision.
                self.back_off_directory()
            else:
                self.directory_backoff = 0
            now = self.wall()
            if self.trusted and not self.legacy_barriers:
                self.recent.resolve(self.directory, now)
                self.update_recent_board(now)
                self.screen.reconcile(self.directory, now, self.clock())
            if self.screen.info_uid in self.directory.by_uid:
                self.screen.show("board", self.clock())
            if retrying:
                for uid in list(self.waiting):
                    self.resolve(uid)
        elif name == "recent":
            now = self.wall()
            self.stats.history_loaded(max((record.at for record in value or ()), default=None), error is None)
            for record in value or ():
                self.recent.add(record.with_directory(self.directory) if self.trusted else record, now)
            self.update_recent_board(now)
        elif name == "verify_command":
            uid, version, request, command = tag
            if not error and version == self.revision and value[1] is CardMatch.ABSENT and not self.directory_hold_until:
                self.card_command(uid, request, command, verified=True)
            elif self.local_tap and self.local_tap.read_ndef is request:
                NDEF_LOG.info("NDEF command %r rejected, could not confirm card is still unassigned", command)
                self.cancel_ndef()
        elif name == "lookup":
            uid, revision = tag
            if uid not in self.waiting:
                return
            if revision != self.revision:
                self.resolve(uid)
            elif error:
                self.accept(None, self.waiting.pop(uid), "MongoDB lookup failed", unidentified=True)
            else:
                member, match = value
                pending = match is CardMatch.ABSENT and self.allow_ndef(uid)
                reason = {CardMatch.LINKED: "card or membership is ineligible",
                          CardMatch.UNLINKED: "card could not be linked to a member",
                          CardMatch.ABSENT: "No matching member card"}[match]
                self.accept(member, self.waiting.pop(uid), reason,
                            unidentified=match is not CardMatch.LINKED,
                            registered=match is not CardMatch.ABSENT,
                            ndef_pending=pending)
        elif tag[:2] == self.screen_tag():
            if name == "palette":
                if not error and self.shop_colors != value:
                    self.shop_colors = value
                    self.dirty = True
                return
            if name == "information" and self.screen.page == "busytimes":
                self.data["busy_error"] = bool(error)
                if not error:
                    grid = self.data["busy_grid"]
                    for cell, count in value.items():
                        grid[cell] = (grid[cell] or 0) + count
                    self.data["busy_days"] += 1
                    if self.data["busy_days"] < 7:
                        self.next_refresh = self.clock()  # Paint this slice before requesting the next.
                    else:
                        self.data.pop("previous_busy_grid", None)
                self.dirty = True
                return
            if name == "information" and self.screen.page == "skills":
                session = self.screen.skills
                if session.reading != session.revision:
                    return  # A newer MQTT notice already requires another read.
                self.data["skills_error"] = bool(error)
                self.dirty = True
                if not error:
                    # Each row is one visible tool. Only widen the opening read, never a refresh.
                    fallback = {1: 7, 7: 30}.get(self.screen.skills_days)
                    if fallback and "information" not in self.data and len(value) < 4:
                        self.screen.skills_days = fallback
                        self.load_skills(self.data["skills_end"])
                        return
                    session.accept(value)
                    self.data["information"] = value
                    if self.data.pop("cloud_error", False):
                        self.data.pop("cloud_tag", None)
                return
            if name == "cloud_image":
                if tag == self.data.get("cloud_tag"):
                    self.data["cloud_error"] = bool(error)
                    self.data["cloud_image"] = value
                    self.dirty = True
                return
            if name == "reservations":
                self.personal_schedule = value if isinstance(value, PersonalSchedule) and not error else None
                if self.personal_schedule is not None:
                    value = self.rails.personal_labels(self.personal_schedule.rows, self.wall())
            if name == "information_layout":
                if tag == self.data.get("layout_tag"):
                    self.data["layout_pages"] = value or [[("title", "Temporarily unavailable")]]
                    self.dirty = True
                return
            if name == "verify":
                if self.trusted:
                    return  # A completed snapshot has already revalidated this screen.
                if not value or value.member_id != self.screen.member.member_id:
                    self.screen.show("board", self.clock())
                elif value != self.screen.member:
                    self.screen.update_member(value, self.clock())
                return
            if name == "checkout_scope":
                # On a failed assignment read, only independently verified shop tags count.
                scope = ApprovalScope(self.screen.member.managed_shops, assignment_verified=False) if error else value
                self.screen.set_scope(scope, self.clock())
                if tag == self.screen_tag() and self.presented_agenda == tag:
                    self.load_request_queue()
                self.dirty = True
                return
            if name == "agenda_suggestion":
                if not isinstance(value, Suggestion) or value.expiration <= self.wall():
                    value = None
                if self.data.get(name) != value:
                    self.data[name] = value
                    self.dirty = True
                return
            if name == "avatar":
                details = self.data.get("details")
                if details and details.avatar == tag[2]:
                    self.data["avatar"] = value
            elif name == "details":
                old = self.data.get("details")
                details = value or Details([("Member details", [("The Ledger is temporarily unavailable.", "")])])
                if not old or details.avatar != old.avatar:
                    self.data.pop("avatar", None)
                self.data["details"] = details
                if details.avatar and not self.data.get("avatar"):
                    self.submit("avatar", (*tag, details.avatar), self.ledger.download, self.screen.member, details.avatar)
                if details == old:
                    return
            else:
                if error:
                    if name == "request_queue":
                        value = []
                    elif name == "checkout_columns":
                        value = ([("", "Temporarily unavailable")], [("", "Temporarily unavailable")])
                    else:
                        value = (WeeklyImpact({}, ("Makerspace", "Ledger")) if self.screen.page == "impact"
                                 else [("Temporarily unavailable", "")])
                if self.data.get(name) == value:
                    return
                self.data[name] = value
                if self.screen.greeting:
                    return  # tick advances the welcome after the minimum visible time.
            self.dirty = True

    def screen_tag(self):
        return self.screen.generation, self.screen.member.member_id if self.screen.member else None

    def has_display_scope(self):
        if self.station and self.station.metadata is not None:
            scope = self.station.metadata["scope"]
            return bool(scope["shops"] or scope["tools"])
        return self.settings.reservation_scope

    def set_attendance_enabled(self, enabled):
        self.rails.attendance_enabled = self.attendance.online = enabled
        self.set_board_rows("attendance_enabled", enabled)

    def information_changed(self, collection, received, operation=None, checkout=None):
        self.feed_changed(collection)
        if self.screen.skills and collection == "tool_checkouts":
            if received >= self.screen.entered and self.screen.skills.change(operation, checkout):
                if self.cloud_cancel is not None:
                    self.cloud_cancel.set()
                self.data.pop("cloud_tag", None)
            return
        if self.screen.page in ("agenda", "welcome") and self.screen.member:
            if collection in ("reservations", "shops", "tools"):
                self.agenda_changes.add("reservations")
            if collection in ("volunteer_tasks", "volunteer_events", "fix_tickets", "shops", "tools", "tool_checkouts", "members"):
                self.agenda_changes.add("opportunities")
            if collection in ("tool_checkout_requests", "tool_checkouts", "tool_groups", "checkins", "cards", "members", "shops", "tools"):
                self.agenda_changes.add("request_queue")

        if (self.settings.reservation_scope or self.station) and collection in ("shops", "tools", "reservations", "members"):
            self.fallback_due = 0
            self.stripe_revision += 1
            self.stripe_due = 0
        if collection == "checkout_approvers" and self.screen.local and self.screen.member.reads_approver_assignment:
            # Change deliveries can omit the affected member on deletion. Recheck the local visit.
            self.screen.scope = None
            self.screen.generation += 1
        if (self.screen.page in INFORMATION_SCREENS_BY_COLLECTION.get(collection, ())
                and received >= self.last_information_refresh):
            self.next_refresh = min(self.next_refresh, self.last_information_refresh + CHANGE_REFRESH_SECONDS)

    def feed_changed(self, collection):
        name = feeds.CHANGE_FEEDS.get(collection)
        if name:
            entry = self.feed_cache[name]
            entry.requested = True
            entry.discard()
            self.present_feed(name)

    def present_feed(self, name):
        entry = self.feed_cache[name]
        value = entry.value
        unavailable = [("Temporarily unavailable", "")] if entry.retry_delay and self.clock() < entry.due else None
        if name in ("leaders", "bounties"):
            key = "leaders" if name == "leaders" else "opportunities"
            rows = unavailable if value is None else (value if name == "leaders" else value[key])
            if rows is not None:
                self.set_board_rows(key, rows)
            elif key in self.board_data:
                self.board_data = {k: v for k, v in self.board_data.items() if k != key}
                self.dirty = True
        if name == "events" and self.screen.member and self.screen.page in ("agenda", "welcome"):
            key, rows = "events", unavailable if value is None else value
        elif name == "bounties" and self.screen.page == "tasks":
            key, rows = "information", unavailable if value is None else value["tasks"]
            if value is None:
                self.data.pop("layout_tag", None)
                self.data.pop("layout_pages", None)
        else:
            return
        if self.data.get(key) != rows:
            if rows is None:
                self.data.pop(key, None)
            else:
                self.data[key] = rows
            self.dirty = True

    def refresh_feeds(self, at, now):
        for name, entry in self.feed_cache.items():
            if not entry.requested or at < entry.due:
                continue
            if not any(job == name for job, _ in self.jobs):
                entry.refresh_after = at + CHANGE_REFRESH_SECONDS
                self.submit(name, ("feed", entry.revision), feeds.read, name, now, self.rails,
                            self.settings.rails_uri, self.settings.reservation_token, self.settings.rails_http_headers)

    def set_board_rows(self, name, rows):
        # Replace the mapping so an encoder already reading it sees one complete frame.
        if self.board_data.get(name) != rows:
            self.board_data = {**self.board_data, name: rows}
            if self.screen.page == "board":
                self.dirty = True

    def update_recent_board(self, now):
        self.set_board_rows("recent", self.recent.rows(now))

    def clear_attendance(self):
        if self.attendance.notice:
            self.dirty = True
        self.attendance.clear()

    def redraw_date(self, rejected):
        """Patch the current HDMI frame only. A full paint always uses its normal palette."""
        if not self.visible_date or self.display.lost_signal or self.retry_paint_at:
            return False
        output, day, label = self.visible_date
        if output is not self.display.output or day != self.wall().astimezone(EASTERN).date():
            return False
        try:
            patch = label.patch(rejected, self.visible_reminder)
            if patch:
                output.present_strip(*patch)
                return True
        except (OSError, RuntimeError, ValueError) as error:
            LOG.warning("Could not display card feedback (%s)", type(error).__name__)
            self.visible_date = None
            self.dirty = True
        return False

    def reject_scan(self):
        if self.date_scan is not None:
            self.date_scan = None
            self.redraw_date(True)

    def scan(self, uid, local, at, source, record=None, *, after_paint=False, ndef_request=None):
        uid = uid_key(uid)
        hour = None
        if ndef_request is not None and self.reporter:
            # PN532 timestamps are monotonic. Freeze the original hour before asynchronous work.
            hour = iotplotter.hour_start(self.wall().timestamp() - (self.clock() - at))
            self.reporter.count("cards_read", hour)
        self.local_tap = None
        self.date_scan = None
        if local:
            if self.redraw_date(False):
                self.date_scan = self.sequence + 1
            if ndef_request is not None:
                if self.visible_reminder or self.attendance.notice:
                    self.dirty = True
                self.attendance.begin(uid, at)
            self.last_local_scan = at
            self.floorplan.last_scan = max(self.floorplan.last_scan, at)
            if self.screen.page == "floorplan" and self.screen.info_uid is None:
                self.screen.show("board", at)
            self.last_reminder_activity = max(at, self.last_reminder_activity)
            self.reminder_requested = False
            self.last_display_activity = max(at, self.last_display_activity)
            self.sync_pause()
            retap_visit = None
            if self.screen.info_uid is not None:
                self.screen.tick(at, self.wall())
                if uid == self.screen.info_uid:
                    if ndef_request is None:
                        return
                    if not self.screen.wild and self.screen.page not in ("skills", "tool"):
                        if self.screen.page == "floorplan":
                            self.floorplan.tap(at)
                        if self.screen.page == "reservations":
                            self.local_tap = LocalTap(uid, at, ndef_request, hour=hour)
                            self.resolve_retapped_information(uid)
                        else:
                            if hour is not None:
                                self.reporter.count(self.screen.page, hour)
                            NDEF_LOG.info("NDEF skipped, same information card retained current screen %r", self.screen.page)
                        return
                    retap_visit = self.screen.visit
            if self.screen.info_uid is not None and retap_visit is None:
                if not (self.screen.page == "tool" and self.tour and self.tour.visit == self.screen.visit
                        and self.tour.collect(self.sequence + 1, at)):
                    self.screen.show("board", at)
            if ndef_request is not None:
                self.local_tap = LocalTap(uid, at, ndef_request, retap_visit, hour)
        self.sequence += 1
        # A new card supersedes older lookups, even if it supplies no display name.
        # Consecutive local taps on the same card still run in their original order.
        if uid != self.latest_uid or after_paint:
            self.last_accepted = self.sequence
        self.latest_uid = uid
        self.preview_sequence = self.sequence if after_paint else None
        self.waiting[uid].append((self.sequence, local, at, source, record, hour))
        if after_paint:
            self.uids_after_paint.add(uid)
        else:
            self.resolve(uid)

    def resolve_retapped_information(self, uid):
        if self.trusted and not self.legacy_barriers and self.clock() < self.next_snapshot and uid not in self.directory.by_uid:
            self.allow_ndef(uid)
        else:
            self.resolve(uid)

    def checkin(self, record, at, topic, fresh):
        now = self.wall()
        can_greet = bool(record.name or record.uid)
        self.recent.add(record.with_directory(self.directory if self.trusted else None, live=fresh and can_greet), now)
        self.update_recent_board(now)
        source = f"MQTT {topic} ({record.location})"
        if not fresh:
            return  # The receiver logged the reason. History can still use this record.
        if at < self.last_local_scan:
            # Richer MQTT copies may complete a greeting until a local card supersedes it.
            LOG.debug("Check-in at %s superseded by a local tap", source)
            return
        if self.clock() - at >= PERSONAL_SECONDS:
            LOG.warning("Check-in at %s ignored: expired in the kiosk queue", source)
            return
        self.local_tap = None
        self.date_scan = None
        self.clear_attendance()
        self.floorplan.last_scan = max(self.floorplan.last_scan, at)
        if self.screen.info_uid is not None or self.screen.page == "floorplan":
            self.screen.show("board", at)
        if not can_greet:
            LOG.warning("Check-in at %s has no card UID or display name for a greeting", source)
            return
        self.last_display_activity = max(at, self.last_display_activity)
        if not self.settings.welcomes_location(record.location):
            LOG.warning("Check-in at %s, recorded name %s, time %s: welcome skipped by location filter",
                     source, record.name or "unknown", record.at.isoformat())
            return
        self.screen.tick(at, now)
        generation = self.screen.generation
        same_card = self.screen.member and uid_key(self.screen.member.uid) == uid_key(record.uid)
        preview = bool(record.name) and not same_card and self.screen.greet_record(record.name, at)
        if preview:
            if self.screen.generation != generation:
                self.greeting_started = at
            LOG.info("First-name welcome at %s for %s", source, self.screen.record_first)
            if not record.uid:
                # An older pending lookup cannot identify this new arrival, even for namesakes.
                self.sequence += 1
                self.last_accepted = self.sequence
                self.latest_uid = self.preview_sequence = None
        if record.uid:
            self.scan(record.uid, False, at, source, record, after_paint=preview)
        else:
            if not preview:
                LOG.warning("Check-in at %s ignored for welcome: private details page is active", source)
            LOG.error("Check-in at %s cannot identify a member: no verifiable card UID", source)

    def handle(self, event):
        kind, *args = event
        if kind == "map_camera":
            self.floorplan.camera(*args)
        elif kind == "map_photo":
            order, image, shared = args
            if not shared:
                self.floorplan.downloading = False
            self.floorplan.complete(order, image, self.clock())
        elif kind == "photo_ready":
            self.pending_photo, self.pending_until = args
            self.photo_wait_reason = None
            if self.screen.page in ("board", "agenda") and not self.display.lost_signal:
                self.photo_dirty = True
        elif kind == "scan":
            self.scan(*args)
        elif kind == "local_card":
            uid, at, source, request = args
            self.scan(uid, True, at, source, ndef_request=request)
        elif kind == "card_command":
            self.card_command(*args)
        elif kind == "card_removed":
            if self.local_tap and self.local_tap.read_ndef is args[0]:
                if args[0].is_set():
                    NDEF_LOG.info("Card removed before NDEF could be read")
                self.cancel_ndef()
        elif kind == "reader_connected":
            self.reader_connected, = args
            if self.reporter:
                self.reporter.reader(self.reader_connected, self.wall().timestamp())
            if not self.reader_connected:
                if self.local_tap and self.local_tap.read_ndef.is_set():
                    NDEF_LOG.info("NDEF read interrupted by reader disconnect")
                self.cancel_ndef()
                self.clear_attendance()
                self.reminder_requested = False
                if self.visible_reminder:
                    self.dirty = True
        elif kind == "checkin":
            self.checkin(*args)
        elif kind == "floorplan":
            message, payload, parsed_location = args
            if parsed_location and self.settings.is_location_activity(message.topic, payload):
                self.last_display_activity = max(self.last_display_activity, message.tick)
                if (self.reader_connected and self.screen.page == "board" and
                        message.tick - self.last_reminder_activity >= self.settings.min_scan_nfc_reminder_interval):
                    self.reminder_requested = True
            mapped = self.floorplan.sensor(message, payload)
            accepted = self.occupancy.receive(message, payload, parsed_location or mapped)
            if not accepted and not mapped:
                self.stats.unparsed(message, payload)
            self.update_lamps(accepted)
        elif kind == "legacy_change":
            self.legacy_change(*args)
        elif kind == "directory_batch":
            self.directory_batch(*args)
        elif kind == "change":
            self.change(*args)
        elif kind == "station_changed":
            if self.station and (not self.station.metadata or args[0] == self.station.metadata["id"]):
                if (len(args) == 2 and self.station.online and self.station.metadata
                        and args[1] == self.station.metadata["revision"]):
                    return
                self.clear_attendance()
                self.set_attendance_enabled(False)
                self.stripe_revision += 1
                self.stripe_due = self.fallback_due = 0
        elif kind == "information_change":
            self.information_changed(*args)
        elif kind == "feed_change":
            self.feed_changed(*args)
        elif kind == "subscription_pending":
            self.stats.set_subscription(None, *args)
        elif kind in ("subscribed", "disconnected", "resync"):
            if kind != "resync":
                self.stats.set_subscription(kind == "subscribed", *args)
            if kind == "resync":
                # A null legacy updateLookup has no ID. Wait for a later verified source marker.
                self.legacy_barriers[None] = (int(self.wall().timestamp()) + 5, None)
            self.reset_directory(self.connected if kind == "resync" else kind == "subscribed")
        elif kind == "result":
            self.result(*args)

    def handle_ready(self, event):
        self.handle(event)
        # Paint immediately when the queue is empty. Combine already-delivered
        # sensor updates in one flip, and let a waiting tap take the next frame.
        for _ in range(63):
            if event[0] != "floorplan":
                break
            try:
                event = self.events.get_nowait()
            except Empty:
                break
            self.handle(event)

    def load_agenda(self, tag, member, now):
        self.submit("reservations", tag, self.rails.personal_snapshot, member, now)
        self.feed_cache["events"].requested = True
        self.present_feed("events")
        self.submit("opportunities", tag, self.rails.opportunities, member, now, self.settings.opportunity_count,
                    self.settings.opportunity_min_points)

    def refresh_agenda_changes(self, now):
        tag, member = self.screen_tag(), self.screen.member
        at = self.clock()
        for name in self.agenda_changes.copy():
            if (name, tag) in self.jobs or at < self.agenda_refresh_after.get(name, 0):
                continue
            self.agenda_changes.discard(name)
            self.agenda_refresh_after[name] = at + CHANGE_REFRESH_SECONDS
            if name == "reservations":
                self.submit(name, tag, self.rails.personal_snapshot, member, now)
            elif name == "opportunities":
                self.submit(name, tag, self.rails.opportunities, member, now, self.settings.opportunity_count,
                            self.settings.opportunity_min_points)
            elif name == "request_queue":
                self.load_request_queue()

    def load_request_queue(self):
        if self.screen.scope and self.screen.local and self.presented_agenda == self.screen_tag():
            self.submit("request_queue", self.screen_tag(), self.rails.approvable_requests, self.screen.scope, self.wall())

    def load_skills(self, now):
        session = self.screen.skills
        session.reading = session.revision
        self.data["skills_end"] = now
        self.submit("information", self.screen_tag(), self.rails.skills, self.screen.skills_days, now,
                    tuple(session.candidates))

    def refresh(self, now):
        tag, member = self.screen_tag(), self.screen.member
        if self.screen.local and member.reads_approver_assignment:
            self.submit("checkout_scope", tag, self.rails.checkout_scope, member)
        if member and not self.trusted:
            self.submit("verify", tag, self.rails.identity, member.uid, now, identity=True)
        if self.screen.page == "agenda":
            self.load_agenda(tag, member, now)
            if self.screen.local:
                if member.role == "admin":
                    self.submit("system_statistics", tag, system_statistics)
                if not member.reads_approver_assignment:
                    self.load_request_queue()
        elif self.screen.page == "checkouts":
            self.submit("checkout_columns", tag, self.rails.checkout_columns, member, now)
        elif self.screen.page == "details":
            self.submit("details", tag, self.ledger.details, member, now)
        elif self.screen.page == "impact":
            self.submit("information", tag, read_impact, self.rails, self.ledger, now)
        elif self.screen.page == "busytimes":
            if self.data.get("busy_days", 7) == 7:
                if "busy_grid" in self.data:
                    self.data["previous_busy_grid"] = self.data["busy_grid"]
                self.data.update(busy_end=now, busy_days=0, busy_grid=[None] * 168)
            end = self.data["busy_end"] - timedelta(days=self.data["busy_days"])
            self.submit("information", tag, self.rails.busy_slice, end)
        elif self.screen.page == "skills":
            self.load_skills(now)
            self.submit("palette", tag, portal.shop_colors, self.settings.rails_uri, self.settings.rails_http_headers)
        elif self.screen.page == "workshopactivity":
            rows = self.occupancy.activity(self.clock())
            if self.data.get("activity") != rows:
                self.data["activity"] = rows
                self.dirty = True
        elif self.screen.page == "tasks":
            self.present_feed("bounties")
        elif self.screen.info_uid is not None:
            self.submit("information", tag, self.rails.information, self.screen.page, now)

    def update_spotlight(self, at):
        report = self.data.get("information")
        if not report or not report.totals:
            self.data.pop("spotlight", None)
            return
        current = self.data.get("spotlight")
        if current in report.totals and at < self.next_spotlight:
            return
        selected = report.next_metric(current)
        self.next_spotlight = at + IMPACT_SPOTLIGHT_SECONDS
        if selected != current:
            self.data["spotlight"] = selected
            self.page, self.next_page = 0, at + 8
            self.dirty = True

    def update_appearance(self, at):
        # Name-only welcomes and a verified member's loading greeting are one
        # visible layout, including when the first record gains an identity.
        view = "welcome" if self.screen.greeting else self.screen.page
        visit = (view, self.screen.visit)
        if visit != self.visible_visit or (view == "board" and
                                           at - self.layout_started >= self.settings.layout_interval_minutes * 60):
            self.visible_visit = visit
            self.tap_badge = None
            self.variant = self.next_variant[view]
            self.next_variant[view] = (self.variant + 1) % VARIANT_COUNT
            self.layout_started = at
            self.dirty = True
        dimmed = view == "board" and at - self.last_display_activity >= self.settings.dim_after_minutes * 60
        if self.dimmed != dimmed:
            self.dimmed = dimmed
            self.dirty = True

    def information_layout(self, rows, size, width, capacity):
        # A long task list can take seconds to wrap on a Pi Zero. The display loop
        # must keep handling taps and MQTT while a worker measures the new list.
        tag = (*self.screen_tag(), rows, size, width, capacity)
        previous = self.data.get("layout_tag")
        if tag != previous:
            self.data["layout_tag"] = tag
            # Keep the current list visible during a refresh at the same resolution.
            if previous is None or previous[-3:] != tag[-3:]:
                self.data.pop("layout_pages", None)
            self.submit("information_layout", tag, information_pages, rows, size, width, capacity)
        return self.data.get("layout_pages")

    def cloud_image(self, *layout):
        session = self.screen.skills
        if session.loaded != session.revision:
            return None
        tag = (*self.screen_tag(), session.loaded, *layout)
        if self.data.get("cloud_tag") != tag:
            if self.cloud_cancel is not None:
                self.cloud_cancel.set()
            self.cloud_cancel = Event()
            self.data["cloud_tag"] = tag
            self.data.pop("cloud_image", None)
            self.data.pop("cloud_error", None)
            self.submit("cloud_image", tag, draw_cloud, *layout, self.cloud_cancel)
        return self.data.get("cloud_image")

    def composite_photo(self, frame, bounds):
        x, y, side = bounds
        self.expire_photos(self.clock())
        while (photo := self.pending_photo or self.active_photo) is not None:
            tile = snapshot_tile(side, photo, self.dimmed)
            # Resizing on a Pi Zero can cross a deadline. Keep the QR intact
            # until the tile is ready, and fall back to any still-active photo.
            self.expire_photos(self.clock())
            if photo is self.pending_photo or photo is self.active_photo:
                frame.paste(tile, (x, y))
                return photo
        return None

    def paint(self, at, now):
        show_reminder = self.reminder_requested and self.screen.page == "board"
        self.reminder_requested = False
        if at < self.retry_paint_at:
            return
        reusable_board = None
        try:
            idle = self.screen.page == "sleep"
            standby = idle and self.settings.idle_display == "standby"
            recovered = self.display.probe(at, sleeping=standby)
            if recovered:
                self.dirty = True
            output = self.display.output
            if output:
                self.web_board.observe_rotation(getattr(output, "angle", None))
            if not output or idle or self.screen.page == "tool":
                self.visible_date = None
            if recovered or not output or self.display.lost_signal or not self.screen.local:
                self.tap_badge = None
            if output and self.screen.page == "floorplan":
                self.visible_date = self.visible_reminder = None
                plan = self.floorplan
                photos = plan.photos_visible(self.screen)
                if self.display.lost_signal:
                    return
                if self.dirty or plan.dirty or (photos and plan.layers and at >= plan.next_frame):
                    output.present(draw_floorplan(output.size, self.settings.insets, plan, photos, at))
                    plan.next_frame = at + max(1, plan.fade / 100)
                    plan.dirty = False
                self.dirty = self.photo_dirty = self.strip_dirty = False
                self.retry_paint_at = 0
                return
            if output and self.screen.page == "tool" and self.tour:
                self.visible_reminder = None
                if self.display.lost_signal:
                    return
                self.tour.paint(output, at, force=recovered or bool(self.retry_paint_at))
                self.dirty = self.photo_dirty = self.strip_dirty = False
                self.retry_paint_at = 0
                return
            if output and not idle:
                if self.screen.greeting and self.screen.welcome_presented_at is not None:
                    if not self.screen.dated_welcome_presented:
                        self.dirty = True
                    elif (at - self.screen.welcome_presented_at >= 3 and agenda_ready(self.data)
                          and (not self.screen.local or self.screen.sequence)):
                        self.screen.greeting = False
                        self.dirty = True
                self.update_appearance(at)
            # Flip only the badge while the rest of the member page is unchanged.
            phase = int((at - self.tap_badge_started) // TAP_BADGE_SECONDS) % 2 if self.tap_badge else 0
            if self.tap_badge and phase != self.tap_badge_phase and not (self.dirty or self.photo_dirty):
                frames, position = self.tap_badge
                output.present_strip(frames[phase], position)
                self.tap_badge_phase = phase
            if not output or not (self.dirty or self.strip_dirty or self.photo_dirty or show_reminder):
                return
            strip = lamp_strip(output.size, self.screen, self.variant, self.dimmed, self.settings.insets, self.lamps)
            if not (self.dirty or self.photo_dirty or show_reminder):
                if strip:
                    if self.visible_reminder:
                        panel, (x, y) = self.visible_reminder
                        band, (left, top) = strip
                        # The cached strip can also be used by the LAN board.
                        band = band.copy()
                        band.paste(panel, (x - left, y - top))
                        strip = band, (left, top)
                    output.present_strip(*strip)
                self.strip_dirty = False
                return
            # A snapshot-only repaint preserves an existing scan prompt.
            panel = self.visible_reminder if not self.dirty else None
            self.visible_reminder = None
            if standby:
                output.standby()
            elif idle:
                output.present(Image.new("RGB", output.size, "black"))
            else:
                previous_count = self.page_count
                board = self.screen.page == "board" and not self.screen.greeting
                data = self.board_data if board else self.data
                if self.screen.page == "skills":
                    data = {**data, "shop_colors": self.shop_colors, "draw_cloud": self.cloud_image}
                bounds, dates, badges = [], [], []
                image, self.page_count = render(output.size, self.screen, now, data, self.page,
                                                variant=self.variant, dimmed=self.dimmed,
                                                insets=self.settings.insets, stroke=self.settings.font_stroke,
                                                information_layout=self.information_layout, strip=strip, qr_bounds=bounds,
                                                date_labels=dates, tap_badges=badges)
                if show_reminder:
                    panel = scan_reminder(output.size, self.settings.insets, self.settings.font_stroke,
                                          self.settings.scan_nfc_reminder_coverage_percent)
                if self.attendance.notice:
                    panel, self.attendance.notice_pages = attendance_panel(
                        output.size, self.settings.insets, self.settings.font_stroke,
                        self.attendance.notice, self.attendance.notice_page)
                qr_visible = bool(bounds) and not self.display.lost_signal
                if qr_visible and panel:
                    qr_x, qr_y, side = bounds[0]
                    prompt, (x, y) = panel
                    qr_visible = (x >= qr_x + side or x + prompt.width <= qr_x or
                                  y >= qr_y + side or y + prompt.height <= qr_y)
                photo = self.composite_photo(image, bounds[0]) if qr_visible else None
                if board and not self.dimmed and output.size == self.web_board.size and (photo or not self.public_photo_token):
                    reusable_board = image
                badge = badges[0] if badges and not self.display.lost_signal else None
                if badge:
                    frames, position = badge
                    if panel:
                        overlay, (x, y) = panel
                        for frame in frames:
                            frame.paste(overlay, (x - position[0], y - position[1]))
                    if phase:
                        image.paste(frames[phase], position)
                if panel:
                    if reusable_board is not None:
                        image = image.copy()
                    image.paste(*panel)
                output.present(image)
                if badge and not self.tap_badge:
                    self.tap_badge_started = self.clock()
                self.tap_badge, self.tap_badge_phase = badge, phase
                self.visible_date = (output, self.day, dates[0]) if dates else None
                if (self.screen.local and self.screen.page == "agenda" and not self.screen.greeting
                        and not self.display.lost_signal and agenda_complete(data)
                        and self.screen.scope is not None and (not self.screen.scope or "request_queue" in data)
                        and (self.screen.member.role != "admin" or "system_statistics" in data)
                        and not self.data.get("suggestion_lookup_started")):
                    self.data["suggestion_lookup_started"] = True
                    self.submit("agenda_suggestion", self.screen_tag(), self.ledger.suggestion, self.screen.member, now)
                if (self.screen.local and self.screen.page == "agenda" and not self.screen.greeting
                        and not self.display.lost_signal and self.presented_agenda != self.screen_tag()):
                    self.presented_agenda = self.screen_tag()
                    self.load_request_queue()
                self.visible_reminder = panel
                if show_reminder:
                    self.last_reminder_activity = self.clock()
                if photo is not None:
                    if photo is self.pending_photo:
                        self.active_photo, self.pending_photo = photo, None
                        self.active_until = self.clock() + 30
                        SNAPSHOT_LOG.info("%s displayed on HDMI (%s)", self.snapshot_source,
                                          "public board" if board else "personal agenda")
                        self.release_snapshot()
                        self.public_photo_token = None
                        self.stats.select_snapshot(None, 0)
                    if board and self.public_photo_token is None:
                        self.public_photo_token = object()
                        self.stats.select_snapshot(self.public_photo_token, self.active_until)
                if self.screen.info_uid is not None and previous_count == 1 and self.page_count > 1:
                    self.next_page = at + 8  # Give the first populated page its full reading time.
                if self.screen.page == "welcome" or self.screen.greeting:
                    self.last_reminder_activity = self.clock()
                    if self.screen.welcome_presented_at is None:
                        self.screen.welcome_presented_at = self.clock()
                    elif self.screen.greeting:
                        self.screen.dated_welcome_presented = True
                if self.greeting_started is not None and self.screen.page in ("agenda", "welcome"):
                    LOG.info("Welcome frame submitted in %.0f ms", (self.clock() - self.greeting_started) * 1000)
            self.dirty = self.photo_dirty = False
            self.strip_dirty = False
            self.retry_paint_at = 0
            self.greeting_started = None
            return reusable_board
        except (OSError, RuntimeError, ValueError, IndexError, StopIteration) as error:
            if not self.retry_paint_at:
                LOG.warning("HDMI unavailable (%s); probing again", type(error).__name__)
            self.display.retry()
            self.dirty = True
            self.retry_paint_at = at + 2

    def tick(self):
        at, now = self.clock(), self.wall()
        self.screen.tick(at, now)
        plan = self.floorplan
        plan.tick(self.screen, at)
        if plan.pending and not plan.downloading:
            message, payload = plan.pending.pop(next(iter(plan.pending)))
            plan.downloading = True
            self.map_work.submit(self.fetch_photo, message, payload, True, qr=False)
        if self.tour and self.tour.visit != self.screen.visit:
            self.tour.close()
            self.tour = None
        if self.screen.page == "tool":
            if self.tour is None:
                self.tour = Tour(self)
            if not self.tour.tick(at):
                self.tour.close()
                self.tour = None
                self.screen.show("board", at)
        self.sync_pause()
        if not self.paused:
            for name, entry in self.feed_cache.items():
                if entry.value is not None and at >= entry.due:
                    entry.discard()
                    self.present_feed(name)
        if self.attendance.tick(at):
            self.dirty = True
        if self.station or self.settings.reservation_scope:
            if self.stripe_rows is None:
                self.set_board_rows("stripe_error", True)
            else:
                self.set_board_rows("stripe_error", False)
            cutoff = now + timedelta(hours=self.settings.reservation_hours)
            if self.has_display_scope():
                self.set_board_rows("reservation_stripe", [(r, r.timing(now)) for r in self.stripe_rows or ()
                                                          if r.end > now and r.start < cutoff])
            elif "reservation_stripe" in self.board_data:
                self.board_data = {key: value for key, value in self.board_data.items() if key != "reservation_stripe"}
                self.dirty = True
            if (not self.paused and at >= max(self.stripe_due, self.stripe_refresh_after)
                    and not any(name in ("stripe", "station") for name, _ in self.jobs)):
                self.stripe_refresh_after = at + CHANGE_REFRESH_SECONDS
                if self.station:
                    self.submit("station", (self.stripe_revision,), self.station.fetch,
                                self.settings.reservation_hours + self.settings.stripe_refresh_minutes / 60)
                else:
                    self.submit("stripe", (self.stripe_revision,), self.rails.reservation_stripe, now)
                self.stripe_due = at + self.settings.stripe_refresh_minutes * 60
        self.expire_photos(at)
        if at >= self.next_decay:
            self.next_decay = at + self.settings.floorplan_decay_interval_seconds
            plan.decay(at)
            if self.occupancy.decay(at):
                self.update_lamps(True)
        if self.screen.member and not self.screen.member.valid(now):
            self.screen.show("board", at)
        details = self.data.get("details")
        for suggestion in (self.data.get("agenda_suggestion"), details.suggestion if isinstance(details, Details) else None):
            if isinstance(suggestion, Suggestion) and suggestion.expiration <= now:
                if details and details.suggestion is suggestion:
                    details.suggestion = None
                else:
                    self.data.pop("agenda_suggestion", None)
                self.dirty = True
        day = now.astimezone(EASTERN).date()
        if day != self.day:
            self.day = day
            self.next_recent_refresh = at
            for name in ("bounties", "events"):
                self.feed_cache[name].discard()
                self.present_feed(name)
            if self.screen.page == "impact":
                self.next_refresh = at  # Recheck date-only events without restarting the spotlight.
            elif self.screen.page in ("busytimes", "skills", "workshopactivity"):
                self.dirty = True  # Update the date without interrupting the active chart.
            else:
                self.screen.generation += 1
        if self.drawn_generation != self.screen.generation:
            if self.cloud_cancel is not None:
                self.cloud_cancel.set()
                self.cloud_cancel = None
            for (name, tag), task in list(self.jobs.items()):
                if (name not in ("snapshot", "lookup", "verify_command", "recent", "floorplan_art", "stripe", "station", "attendance_preview", "attendance_confirm")
                        and name not in self.feed_cache and tag[:2] != self.screen_tag()):
                    task.cancel()
            self.drawn_generation = self.screen.generation
            self.data = {}
            self.personal_schedule = None
            self.agenda_changes.clear()
            self.agenda_refresh_after.clear()
            self.page, self.page_count, self.dirty = 0, 1, True
            self.next_page, self.next_refresh = at + 8, at
            if self.screen.page == "workshopactivity":
                self.data["activity"] = self.occupancy.activity(at)
                self.next_refresh = at + 60
        if self.screen.page == "agenda":
            if self.personal_schedule is not None:
                labels = self.rails.personal_labels(self.personal_schedule.rows, now)
                if labels != self.data.get("reservations"):
                    self.data["reservations"] = labels
                    self.dirty = True
            if not self.paused:
                self.refresh_agenda_changes(now)
        if self.screen.page == "impact":
            self.update_spotlight(at)
        if at >= self.next_recent_refresh:
            self.update_recent_board(now)
            self.next_recent_refresh = at + 60
        if self.page_count > 1 and at >= self.next_page:
            self.page = (self.page + 1) % self.page_count
            self.dirty = True
            self.next_page = at + 8
        # Present the first-name greeting before scheduling any agenda reads.
        image = self.paint(at, now)
        self.report_photo_wait(at)
        visible = None
        if self.screen.page == "board" and self.display.output and not self.dirty and not self.display.lost_signal:
            visible = DisplayedBoard(self.page, self.variant, self.display.output.size, self.page_count, image)
        self.web_board.update(at, now, self.board_data, visible, self.lamps,
                              snapshot=self.active_photo if self.public_photo_token else None,
                              token=self.public_photo_token)
        for uid in self.uids_after_paint:
            if uid in self.waiting:
                self.resolve(uid)
        self.uids_after_paint.clear()
        if ((not self.paused or not self.periodic("snapshot"))
                and (self.connected or self.generation is not None or self.directory_hold_until)
                and self.during_load is None and at >= self.next_snapshot
                and not any(name == "snapshot" for name, _ in self.jobs)):
            self.trusted = False
            self.during_load = []
            self.buffer_overflow = False
            self.check_started = at
            self.submit("snapshot", self.epoch, self.directory_reader.read, self.generation,
                        self.directory_revision, polling.check, identity=True)
        if self.paused:
            return
        if self.recent_seed_due is not None and (self.connected or at >= self.recent_seed_due):
            self.recent_seed_due = None
            self.submit("recent", (), self.rails.recent, now)
        if (at >= self.next_refresh and self.screen.page not in ("sleep", "board", "tool", "floorplan")
                and ("information", self.screen_tag()) not in self.jobs):
            if self.screen.info_uid is not None:
                self.last_information_refresh = at
                interval = self.settings.information_refresh_seconds
                if self.screen.page == "workshopactivity":
                    interval = 60
            else:
                interval = float("inf") if self.screen.page in ("agenda", "welcome") else 15
            self.refresh(now)
            self.next_refresh = at + interval
        elif (self.screen.skills and self.screen.skills.reading != self.screen.skills.revision
              and ("information", self.screen_tag()) not in self.jobs):
            # Coalesce a burst behind one active read without delaying the scheduled palette refresh.
            self.load_skills(now)
        self.refresh_feeds(at, now)

    def wait_seconds(self):
        if self.tour and self.display.output and not self.display.lost_signal and not self.retry_paint_at:
            return max(0, min(.2, self.tour.due - self.clock()))
        return .2

    def close(self):
        if self.tour:
            self.tour.close()
        if self.cloud_cancel is not None:
            self.cloud_cancel.set()
        self.discard_scans(list(self.waiting), "kiosk stopped before verification")
        if self.reporter:
            self.reporter.close()
        self.work.shutdown(wait=False, cancel_futures=True)
        self.identity_work.shutdown(wait=False, cancel_futures=True)
        self.snapshot_work.shutdown(wait=True, cancel_futures=True)
        self.map_work.shutdown(wait=True, cancel_futures=True)
        if self.snapshot_source is not None:
            SNAPSHOT_LOG.info("%s not displayed (kiosk is shutting down)", self.snapshot_source)
        self.web_board.close()
        if self.display.output:
            try:
                self.display.output.disable()
            except (OSError, RuntimeError):
                pass
        self.display.close()


def run(settings, display, stop, art_revision=lambda: 0):
    rails = RailsData(database_provider(settings.mlab_uri), settings.organizations, hours=settings.reservation_hours,
                      tools=settings.reservation_tools, shops=settings.reservation_shops,
                      refresh_minutes=settings.stripe_refresh_minutes, rails_uri=settings.rails_uri,
                      custom_headers=settings.rails_http_headers,
                      station=StationConnection(settings.reservation_token, rails_uri=settings.rails_uri,
                                                custom_headers=settings.rails_http_headers)
                      if settings.reservation_token else None)
    ledger = LedgerData(database_provider(settings.ledger_uri), rails, settings.excluded, settings.slack_token)
    kiosk = Kiosk(settings, rails, ledger, display)
    reader = Thread(target=read_nfc, args=(settings, kiosk.emit, stop), daemon=True, name="PN532")
    broker = Thread(target=listen_mqtt, args=(settings, kiosk.emit, stop, kiosk.stats), daemon=True, name="MQTT")
    web = Thread(target=serve, args=(kiosk.stats, stop), daemon=True, name="HTTP")
    try:
        kiosk.reporter = iotplotter.start(settings, kiosk.stats)
        broker.start()
        web.start()
        kiosk.tick()
        reader.start()
        loaded_revision = 0
        while not stop.is_set():
            requested_revision = art_revision()
            if requested_revision != loaded_revision and ("floorplan_art", ()) not in kiosk.jobs:
                loaded_revision = requested_revision
                kiosk.submit("floorplan_art", (), Artwork.load, settings.floorplan_svg_path, settings.floorplan_tiles)
            try:
                event = kiosk.events.get(timeout=kiosk.wait_seconds())
            except Empty:
                event = None
            if event:
                kiosk.handle_ready(event)
            kiosk.tick()
    finally:
        stop.set()
        kiosk.close()
        if web.is_alive():
            web.join(timeout=2)
        if broker.is_alive():
            broker.join(timeout=3)
        if reader.is_alive():
            reader.join(timeout=2)
