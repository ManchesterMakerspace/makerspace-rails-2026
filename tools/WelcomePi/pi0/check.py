"""Read-only commissioning probes, run by setup.sh in the service environment."""
import argparse
from dataclasses import replace
import logging
from queue import Empty, Queue
import sys
import time
from urllib.error import HTTPError
from uuid import uuid4

from pymongo.errors import PyMongoError

from welcomepi.blueprint import lines
from welcomepi.discovery import FLOORS
from welcomepi.config import Settings
from welcomepi.data import RailsData, database_provider
from welcomepi.directory import DirectoryReader, directory_http_error
from welcomepi.station import StationConnection
from welcomepi.display import connected_hdmi
from welcomepi.inputs import start_mqtt, subscriptions
from welcomepi.logs import MongoFailures, driver_detail, kiosk_logging
from welcomepi.reader import discover_reader


LOG = logging.getLogger(__name__)


class CheckFailed(Exception):
    """A diagnostic suitable for the terminal, without credentials or member data."""


def read_collections(uri, collections):
    listener = MongoFailures()
    db = database_provider(uri, listener)()
    try:
        for name in collections:
            db[name].find_one({}, {"_id": 1})
    finally:
        listener.closing = True
        db.client.close()


def probe_floors():
    for floor in FLOORS:
        if not lines(floor).getbbox():
            raise CheckFailed(f"Floor {floor} is empty")


def probe_directory(settings):
    device = StationConnection(settings.reservation_token, rails_uri=settings.rails_uri,
                               custom_headers=settings.rails_http_headers) if settings.reservation_token else None
    database = None if device else database_provider(settings.mlab_uri)()
    try:
        reader = DirectoryReader(RailsData(lambda: database, station=device))
        generation, revision, _ = reader.head()
        reader.page(generation, revision, revision)
    except HTTPError as error:
        error.close()
        raise CheckFailed(directory_http_error(error)) from None
    finally:
        if database is not None:
            database.client.close()


def probe_reader(settings):
    reader, report = discover_reader(settings)
    LOG.log(logging.INFO if reader else logging.WARNING, "%s", report)
    if reader:
        reader.close()
    print(report)


def probe_mqtt(settings, watch):
    events = Queue()

    def receive(kind, *args):
        if kind == "checkin":
            record, _, topic, fresh = args
            if fresh and (record.uid or record.name) and settings.welcomes_location(record.location):
                events.put((kind, topic, bool(record.uid)))
        elif kind in ("subscribed", "disconnected"):
            refused = args[0] if args else ()
            events.put((kind, *refused))

    def wait_for(kind, seconds, timeout_message):
        deadline = time.monotonic() + seconds
        while True:
            try:
                event, *details = events.get(timeout=max(0, deadline - time.monotonic()))
            except Empty:
                if kind == "subscribed":
                    LOG.error("MQTT commissioning timed out: %s", timeout_message)
                raise CheckFailed(timeout_message) from None
            if event == kind:
                return details
            if event == "disconnected":
                message = "Broker disconnected or refused a subscription. Check TLS and broker ACLs."
                if details:
                    message += " Failed or unconfirmed filters: " + ", ".join(details)
                raise CheckFailed(message)

    # A second client with the kiosk's ID would disconnect the live display.
    settings = replace(settings, mqtt_id="wpi-check-" + uuid4().hex[:10])
    client = start_mqtt(settings, receive)
    try:
        refused = wait_for("subscribed", 20, "No subscription acknowledgment in 20 seconds. Check the broker and its ACLs.")
        if refused:
            message = "Allow MQTT reads for display updates on " + ", ".join(refused)
            if not watch:
                raise CheckFailed(message)
            print(message, flush=True)
        else:
            print(f"MQTT acknowledged all {len(subscriptions(settings))} kiosk subscriptions.", flush=True)
        if watch:
            print("Listening. Check in at a door that matches this kiosk's location settings within 90 seconds.",
                  flush=True)
            topic, has_uid = wait_for("checkin", 90, "No fresh check-in from a matching location in 90 seconds. "
                                                     "Check the location patterns, door, publisher and clock.")
            print(f"Received a fresh door check-in from a matching location on {topic}.")
            if has_uid:
                print("The record includes a card UID. Confirm the eligible member's agenda on HDMI.")
            else:
                print("Name-only record. Check for the large first-name greeting on HDMI. "
                      "The agenda opens after a fresh check-in or local tap supplies an eligible card UID.")
    finally:
        client.disconnect()
        client.loop_stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("check", "watch-door"))
    parser.add_argument("--reader-in-use", action="store_true")
    args = parser.parse_args()
    try:
        settings = Settings.load()
    except ValueError:
        print("Check the required values and their formats in /etc/welcomepi.env.", file=sys.stderr)
        return 1
    with kiosk_logging(settings):
        return run_checks(settings, args)


def run_checks(settings, args):
    checks = []
    if args.mode == "check":
        port = settings.hdmi_port
        connector = connected_hdmi(port)
        selection = "automatic selection" if port == "auto" else f"selected HDMI{port}"
        status = f"connected on {connector}" if connector else "waiting for a connected monitor"
        print(f"HDMI ({selection}): {status}.")
        if args.reader_in_use:
            print("The kiosk owns reader discovery. Verify the selected reader with a local tap.")
        else:
            checks.append(("Reader discovery", probe_reader, (settings,)))
        checks.extend([
            ("Verified directory head and journal access", probe_directory, (settings,)),
            ("Rails member, card and check-in reads", read_collections, (settings.mlab_uri, ("members", "cards", "checkins"))),
            ("Tool discovery floorplans", probe_floors, ()),
            ("Tool locations and member Slack links", read_collections, (settings.mlab_uri, ("locations", "slack_users"))),
            ("Checkout screen reads", read_collections,
             (settings.mlab_uri, ("checkout_approvers", "tool_checkout_requests", "tool_groups", "tool_checkouts", "tools", "shops"))),
            ("Ledger participant read", read_collections, (settings.ledger_uri, ("ledger_participants", "ledger_checkout_suggestions"))),
        ])
    checks.append(("MQTT", probe_mqtt, (settings, args.mode == "watch-door")))
    failed = False
    for label, probe, inputs in checks:
        try:
            probe(*inputs)
        except Exception as error:
            if isinstance(error, PyMongoError):
                LOG.error("MongoDB %s failed: %s", label, driver_detail(error))
            # Keep connection details in configured syslog, separate from operator output.
            reason = str(error) if isinstance(error, CheckFailed) else type(error).__name__
            print(f"FAIL  {label} ({reason})", file=sys.stderr)
            failed = True
        else:
            print(f"OK    {label}")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
