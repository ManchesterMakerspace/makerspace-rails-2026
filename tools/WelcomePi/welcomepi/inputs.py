"""Input adapters for door arrivals, identity changes and information-screen refreshes."""
from collections import deque
from dataclasses import dataclass
from datetime import datetime
import logging
import ssl
import sys
from threading import RLock, Timer
import time

from bson import ObjectId, json_util
from bson.errors import BSONError
import paho.mqtt.client as mqtt

from . import polling
from .checkin_payload import CheckinFormatError, parse_checkin
from .directory import TOPIC as DIRECTORY_TOPIC, decode_batch
from .feeds import CHANGE_FEEDS
from .logs import MQTT_SUBSCRIPTION_LOG, SNAPSHOT_LOG, driver_detail
from .mqtt_receipt import MessagePreview
from .occupancy import appearance
from .recent import COPY_INTERVAL, Checkin, compatible_names
from .state import CARD_FIELDS, MEMBER_FIELDS, PERSONAL_SECONDS, UTC, uid_key


LOG = logging.getLogger(__name__)
CHECKIN_LOG = LOG.getChild("checkin")
MUTATIONS = ("insert", "update", "replace", "delete")
STATION_TOPICS = tuple(f"welcomepi_stations/{op}" for op in ("changed", *MUTATIONS))
ACTIVITY = "activity/checkins/#"
DIRECTORY_COLLECTIONS = ("members", "cards")
INFORMATION_SCREENS_BY_COLLECTION = {
    "eventbrite_events": ("eventbrite", "impact"),
    "invoice_options": ("rates",),
    "reservations": ("reservations",),
    "volunteer_tasks": ("tasks", "impact"),
    "volunteer_credits": ("impact",),
    "volunteer_events": ("impact",),
    "tool_checkouts": ("impact", "skills"),
    "tool_checkout_requests": (),
    "tool_groups": (),
    "checkout_approvers": (),  # Assignment changes invalidate a local member's approval scope.
    "fix_tickets": ("tasks",),
    "shops": ("tasks", "reservations", "skills"),
    "tools": ("tasks", "reservations", "skills"),
    "members": ("checkins", "reservations", "impact"),
    "cards": ("checkins",),
    "checkins": ("checkins", "busytimes"),
}
CORE_TOPICS = [("checkins/insert", 2), (ACTIVITY, 2), (DIRECTORY_TOPIC, 2)] + [
    (f"{collection}/{op}", 2) for collection in DIRECTORY_COLLECTIONS for op in MUTATIONS
]
TOPICS = CORE_TOPICS + [
    (f"{collection}/{op}", 2) for collection in INFORMATION_SCREENS_BY_COLLECTION
    for op in MUTATIONS if collection not in DIRECTORY_COLLECTIONS and (f"{collection}/{op}", 2) not in CORE_TOPICS
]
MONGO_TOPICS = frozenset(topic for topic, _ in TOPICS if topic != ACTIVITY)


@dataclass
class Arrival:
    received: float
    record: Checkin
    door_time: datetime
    ids: set
    sources: set

    def matches(self, record, identifier):
        previous = self.record
        if record.location.casefold() != previous.location.casefold():
            return False
        if record.uid and previous.uid:
            return uid_key(record.uid) == uid_key(previous.uid)
        if record.member_id is not None and previous.member_id is not None:
            return str(record.member_id) == str(previous.member_id)
        if record.name and previous.name:
            return compatible_names(record.name, previous.name)
        return identifier in self.ids


class DoorFeed:
    def __init__(self, on_persisted_checkin=None, on_checkin_time=None):
        self.seen = deque()
        self.last_public = None
        self.on_persisted_checkin = on_persisted_checkin
        self.on_checkin_time = on_checkin_time

    def arrival_time(self, record, source, identifier, door_time, monotonic):
        """Return the first receipt time for a new arrival or useful enrichment."""
        while self.seen and self.seen[0].received <= monotonic - PERSONAL_SECONDS - 10:
            self.seen.popleft()
        for arrival in reversed(self.seen):
            previous = arrival.record
            if not arrival.matches(record, identifier):
                continue
            # Copies from the activity and change-stream feeds may have unrelated
            # IDs and timestamps a few seconds apart. Pair each format once so
            # another genuine, rapid tap on the same reader can still wake it.
            other_format = source not in arrival.sources and abs(door_time - arrival.door_time) <= COPY_INTERVAL
            if identifier in arrival.ids or other_format:
                seen = source in arrival.sources and identifier in arrival.ids
                arrival.sources.add(source)
                arrival.ids.add(identifier)
                if record.uid and not previous.uid:
                    arrival.record = record
                    return arrival.received
                if record.name and not previous.name and not record.uid:
                    if not previous.uid:
                        arrival.record = record
                    return None if seen else arrival.received
                if record.uid and record.name and not previous.name:
                    # A name-only welcome may have displaced the first UID-only
                    # lookup. Give this fuller, independently credentialed copy
                    # one chance to complete the public greeting.
                    arrival.record = record
                    public = self.last_public
                    if (public is not None and public.location.casefold() == record.location.casefold()
                            and abs(door_time - public.at) <= COPY_INTERVAL
                            and compatible_names(record.name, public.name)):
                        return arrival.received
                return None
        self.seen.append(Arrival(monotonic, record, door_time, {identifier}, {source}))
        return monotonic

    def message(self, topic, payload, retained, now, monotonic, *, on_malformed=None):
        if topic == "checkins/insert" or mqtt.topic_matches_sub(ACTIVITY, topic):
            CHECKIN_LOG.debug("Received MQTT check-in on %s (%d bytes, retained=%s)", topic, len(payload), retained)
            record, operation, published, identifier, door_time = parse_checkin(payload)
            ages = [(now - stamp).total_seconds() for stamp in (published, record.at)]
            if self.on_checkin_time and ages[1] >= -10:
                if topic == "checkins/insert" and operation == "insert":
                    self.on_checkin_time("recorded", record.at)
                elif topic != "checkins/insert":
                    self.on_checkin_time("activity", record.at)
            if (topic == "checkins/insert" and operation == "insert" and not retained
                    and -10 <= ages[0] < PERSONAL_SECONDS and self.on_persisted_checkin):
                # A newly persisted backfill or copy of an earlier door tap can change the history list.
                self.on_persisted_checkin(monotonic)
            if retained:
                reason = "retained delivery"
            elif max(ages) >= PERSONAL_SECONDS:
                reason = "stale publication or check-in time"
            elif min(ages) < -10:
                reason = "publication or check-in time is in the future"
            else:
                first = self.arrival_time(record, (topic, operation), identifier, door_time, monotonic)
                if first is not None:
                    self.last_public = record if record.name and not record.uid else None
                    return ("checkin", record, first, topic, True)
                reason = "duplicate delivery"
            CHECKIN_LOG.warning("MQTT check-in on %s ignored for welcome: %s", topic, reason)
            return ("checkin", record, monotonic, topic, False)
        if topic == DIRECTORY_TOPIC:
            operation, stamp, body = payload.decode("utf-8").split(None, 2)
            if retained or operation != "update" or not stamp.isdecimal():
                return ("resync",)
            return ("directory_batch", *decode_batch(json_util.loads(body)["document"]))
        if topic in STATION_TOPICS:
            if retained:
                return None
            operation, _, body = payload.decode("utf-8").split(None, 2)
            if operation != topic.split("/")[1]:
                return None
            document = json_util.loads(body)["document"]
            identifier = document.get("_id") if isinstance(document, dict) else None
            if not isinstance(identifier, (ObjectId, str)) or not str(identifier).strip():
                return None
            # Legacy bridges also publish attendance_guard increments. The station
            # revision changes on each admin edit, but stays the same on a scan.
            revision = document.get("revision")
            if operation == "update" and type(revision) is int:
                return ("station_changed", str(identifier), revision)
            return ("station_changed", str(identifier))
        if (topic, 2) not in TOPICS:
            return None
        collection, operation = topic.split("/")
        directory = collection in DIRECTORY_COLLECTIONS
        shared_feed = collection in CHANGE_FEEDS
        if retained:
            if shared_feed:
                return ("feed_change", collection)
            return ("resync",) if directory else None
        prefix, published, body = payload.decode("utf-8").split(None, 2)
        if prefix != operation:
            raise ValueError("Operation differs from topic")
        published_at = int(published)
        fresh = -10 <= now.timestamp() - published_at < PERSONAL_SECONDS
        if not directory and not fresh:
            return ("feed_change", collection) if shared_feed else None
        document = json_util.loads(body)["document"]
        # A delayed notification or a null updateLookup still invalidates the
        # collection's feed. Its document never supplies display data.
        identifier = document.get("_id") if isinstance(document, dict) else None
        if identifier is None or (directory and not isinstance(identifier, (ObjectId, str, int))):
            if on_malformed:
                on_malformed()
            if shared_feed and document is None:
                return ("feed_change", collection)
            return ("resync",) if directory else None
        if collection == "tool_checkouts" and ObjectId.is_valid(identifier):
            # A grant needs a verifiable ID. Other notices can still invalidate the screen below.
            return ("information_change", collection, monotonic, operation, ObjectId(identifier))
        if not directory:
            # The display worker re-reads its authoritative feed. Keep record fields off the queue.
            return ("information_change", collection, monotonic)
        # updateLookup can yield only documentKey when a full document
        # could not be supplied. Never install a patch as a complete record.
        if operation in ("update", "replace") and ("uid" if collection == "cards" else "status") not in document:
            return ("resync",)
        fields = MEMBER_FIELDS if collection == "members" else CARD_FIELDS
        projected = {k: document[k] for k in fields if k in document}
        return ("change", collection, operation, projected)


def reason_text(reason, legacy, properties=None):
    code = getattr(reason, "value", reason)
    description = str(reason) if hasattr(reason, "is_failure") else legacy(code)
    message = getattr(properties, "ReasonString", None)
    return f"{description} ({code})" + (f" — {message}" if message else "")


def subscriptions(settings):
    floorplan = [(topic, 2) for topic in settings.floorplan_topics + settings.snapshot_topics]
    station = [(topic, 2) for topic in STATION_TOPICS] if settings.reservation_token else []
    return list(dict.fromkeys(TOPICS + floorplan + station))


def start_mqtt(settings, emit, stats=None):
    topics = subscriptions(settings)
    filters = tuple(topic for topic, _ in topics)
    feed = DoorFeed(on_persisted_checkin=lambda at: emit("information_change", "checkins", at),
                    on_checkin_time=stats.checkin if stats is not None else None)
    pending = None
    timer = None
    subscription_lock = RLock()

    def clear_subscription():
        nonlocal pending, timer
        with subscription_lock:
            if timer:
                timer.cancel()
            pending = timer = None

    def log_batch_failure(message):
        # A failed request or absent ACK has no per-filter broker result.
        MQTT_SUBSCRIPTION_LOG.error("%s (requested filters: %s)", message, ", ".join(filters))

    def request_subscriptions(client):
        nonlocal pending, timer
        with subscription_lock:
            clear_subscription()
            try:
                rc, mid = client.subscribe(topics)
            except (OSError, ValueError) as error:
                log_batch_failure(f"MQTT subscribe failed: {driver_detail(error)}")
                emit("disconnected", filters)
                return
            if rc != mqtt.MQTT_ERR_SUCCESS:
                log_batch_failure(f"MQTT subscribe failed: {reason_text(rc, mqtt.error_string)}")
                emit("disconnected", filters)
                return
            pending = mid

            def timed_out():
                with subscription_lock:
                    if timer is deadline:
                        log_batch_failure(f"MQTT subscription ACK timed out after 20 seconds (packet {mid}). Retrying.")
                        emit("subscription_pending", filters)
                        request_subscriptions(client)

            deadline = Timer(20, timed_out)
            deadline.daemon = True
            timer = deadline
            deadline.start()

    def connected(client, _data, _flags, rc, properties=None):
        if rc == 0:
            request_subscriptions(client)
        else:
            LOG.error("MQTT connection refused: %s", reason_text(rc, mqtt.connack_string, properties))
            emit("disconnected")

    def connection_failed(_client, _data):
        # Paho calls on_connect_fail inside its socket/TLS exception handler in 1.x and 2.x.
        error = sys.exc_info()[1]
        LOG.error("MQTT connection to %s:%s failed: %s", settings.mqtt_host, settings.mqtt_port,
                  driver_detail(error) if error else "Paho reported a connection failure")

    def subscribed(_client, _data, mid, grants, properties=None):
        with subscription_lock:
            if mid != pending:
                return
            clear_subscription()
        grants = grants or ()
        refused = {topic: reason_text(qos, lambda _: "subscription refused", properties)
                   for (topic, _), qos in zip(topics, grants) if getattr(qos, "value", qos) not in (0, 1, 2)}
        for topic, _ in topics[len(grants):]:
            refused[topic] = f"missing grant (received {len(grants)} of {len(topics)} grants)"
        for topic, why in refused.items():
            MQTT_SUBSCRIPTION_LOG.error("MQTT subscription failed for %r: %s", topic, why)
        if len(grants) > len(topics):
            log_batch_failure(f"MQTT subscription failed: received {len(grants)} grants for {len(topics)} filters")
            emit("disconnected", filters)
        elif len(grants) < len(topics) or any(topic in refused for topic, _ in CORE_TOPICS):
            emit("disconnected", tuple(refused))
        elif refused:
            # A Pi with the original ACL can still trust its identity subscriptions.
            emit("subscribed", tuple(refused))
        else:
            emit("subscribed")

    def disconnected(_client, _data, flags_or_rc, reason=None, properties=None):
        clear_subscription()
        rc = flags_or_rc if reason is None else reason
        if rc != 0:
            LOG.error("MQTT disconnected: %s", reason_text(rc, mqtt.error_string, properties))
        emit("disconnected")

    def received(_client, _data, msg):
        station_notice = msg.topic in STATION_TOPICS
        private = station_notice or msg.topic == DIRECTORY_TOPIC
        if station_notice and not settings.reservation_token:
            return
        # Station documents may include credentials and grants. Never send their
        # payloads to camera, floorplan, or diagnostic previews on overlapping filters.
        snapshot = not private and any(mqtt.topic_matches_sub(f, msg.topic) for f in settings.snapshot_topics)
        if not msg.payload:
            if snapshot:
                SNAPSHOT_LOG.info("Received MQTT snapshot on %r, ignored empty payload", msg.topic)
            return
        now, at = datetime.now(UTC), time.monotonic()
        if stats is not None:
            stats.received(msg.topic, now, at)
        preview = None
        if snapshot:
            preview = MessagePreview.from_payload(msg.topic, msg.payload, now, at, msg.retain)
            test_topic = msg.topic.lower().endswith("test")
            SNAPSHOT_LOG.info("Received MQTT snapshot #%d on %r (%d bytes, retained=%s)%s",
                              preview.order, msg.topic, len(msg.payload), msg.retain,
                              ", ignored test suffix" if test_topic else "")
            if not test_topic:
                emit("camera_snapshot", preview, msg.payload)
        parsed_location = False
        if not private and any(mqtt.topic_matches_sub(f, msg.topic) for f in settings.floorplan_topics):
            preview = preview or MessagePreview.from_payload(msg.topic, msg.payload, now, at, msg.retain)
            parsed_location = settings.matches_location(msg.topic) and appearance(msg.payload) is not None
            emit("floorplan", preview, msg.payload, parsed_location)

        def report_malformed():
            if stats is not None and not private and msg.topic in MONGO_TOPICS and not parsed_location:
                stats.unparsed(preview or MessagePreview.from_payload(msg.topic, msg.payload, now, at), msg.payload)

        try:
            event = feed.message(msg.topic, msg.payload, msg.retain, now, at, on_malformed=report_malformed)
        except (BSONError, ValueError, KeyError, TypeError, OverflowError, AttributeError, OSError, RecursionError) as error:
            # BSON decode errors can quote field values. These are payload errors, not driver errors.
            reason = str(error) if isinstance(error, CheckinFormatError) else type(error).__name__
            if not parsed_location:
                LOG.warning("Ignored malformed MQTT message on %s (%s)", msg.topic, reason)
            report_malformed()
            event = ("resync",) if msg.topic == DIRECTORY_TOPIC or msg.topic.split("/")[0] in DIRECTORY_COLLECTIONS else None
        if event and event[0] == "change":
            emit("legacy_change", *event[1:])
        elif event:
            emit(*event)

    def driver_log(_client, _data, level, message):
        if level == mqtt.MQTT_LOG_ERR:
            LOG.error("MQTT driver: %s", message)

    try:
        args = {"callback_api_version": mqtt.CallbackAPIVersion.VERSION2} if hasattr(mqtt, "CallbackAPIVersion") else {}
        client = mqtt.Client(client_id=settings.mqtt_id, clean_session=True, **args)
        if settings.mqtt_tls and settings.mqtt_insecure:
            client.tls_set(cert_reqs=ssl.CERT_NONE)
            client.tls_insecure_set(True)
        elif settings.mqtt_tls:
            client.tls_set(ca_certs=settings.mqtt_cafile)
        if settings.mqtt_user:
            client.username_pw_set(settings.mqtt_user, settings.mqtt_password)
        client.on_connect = connected
        client.on_connect_fail = connection_failed
        client.on_subscribe = subscribed
        client.on_disconnect = disconnected
        client.on_message = received
        client.on_log = driver_log
        client.reconnect_delay_set(min_delay=1, max_delay=30)
        client.connect_async(settings.mqtt_host, settings.mqtt_port, keepalive=30)
        rc = client.loop_start()
        if rc not in (None, mqtt.MQTT_ERR_SUCCESS):  # Paho 1.x returns None on success.
            raise RuntimeError(reason_text(rc, mqtt.error_string))
        return client
    except (OSError, ValueError, RuntimeError) as error:
        LOG.error("MQTT startup failed: %s", driver_detail(error))
        raise


def listen_mqtt(settings, emit, stop, stats=None):
    delay = 0
    while not stop.is_set():
        try:
            client = start_mqtt(settings, emit, stats)
        except (OSError, ValueError, RuntimeError):
            delay = polling.next_retry_delay(delay)
            stop.wait(delay)
            continue
        try:
            stop.wait()
        finally:
            client.disconnect()
            client.loop_stop()
        return
