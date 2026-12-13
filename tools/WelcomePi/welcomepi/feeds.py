"""Shared, display-only kiosk feeds. The display loop owns every cache entry."""
from concurrent.futures import CancelledError
from dataclasses import dataclass
from datetime import datetime
from http.client import HTTPException
from math import isfinite
from urllib.error import HTTPError

from . import polling, portal, station
from .data import points, task_label
from .logs import FEED_LOG
from .state import clock_label, day_bounds


PATHS = {"bounties": "/volunteer/bounties.json?view=welcomepi",
         "leaders": "/volunteer/leaderboard.json?view=welcomepi",
         "events": "/api/welcomepi/eventbrite/agenda"}
CHANGE_FEEDS = {"volunteer_tasks": "bounties", "volunteer_events": "bounties", "fix_tickets": "bounties",
                "shops": "bounties", "tools": "bounties", "volunteer_credits": "leaders", "eventbrite_events": "events"}


@dataclass
class FeedEntry:
    ttl: int
    requested: bool = True
    revision: int = 0
    due: float = 0
    refresh_after: float = 0
    value: object = None
    retry_delay: int = 0

    def discard(self):
        self.revision += 1
        self.value = None
        if not self.retry_delay:
            self.due = self.refresh_after

    def complete(self, at, value, *, stale=False):
        # A change during the read invalidates its rows, not a failure deadline.
        self.value = None if stale else value
        if value is None:
            self.retry_delay = polling.next_retry_delay(self.retry_delay)
            self.due = at + self.retry_delay
        else:
            self.retry_delay = 0
            self.due = self.refresh_after if stale else at + self.ttl


def rows(value):
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise ValueError("Expected feed rows")
    return value


def label(row, key):
    value = row[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Missing display label")
    return value


def credit(row, key):
    value = row[key]
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError("Invalid credit value")
    return value


def decode(name, data, now):
    if name == "leaders":
        return [(label(row, "name"), points(credit(row, "lifetime_credits"))) for row in rows(data)]
    if name == "events":
        start, end = day_bounds(now)
        events = []
        for row in rows(data):
            when = datetime.fromisoformat(label(row, "starts_at").replace("Z", "+00:00"))
            if when.tzinfo is None or not start <= when < end:
                raise ValueError("Event outside the agenda date")
            events.append((label(row, "name"), clock_label(when)))
        return events
    tasks = []
    for row in rows(data["tasks"]):
        required, shop = row["prerequisite_tools"], row["shop_name"]
        if (not isinstance(required, list) or not all(isinstance(tool, str) for tool in required)
                or not isinstance(row["description"], (str, type(None))) or not isinstance(shop, (str, type(None)))
                or type(row["task_number"]) not in (int, type(None))):
            raise ValueError("Invalid task details")
        tasks.append(task_label(label(row, "title"), row["task_number"], credit(row, "credit_value"),
                                row["description"], shop, required))
    opportunities = [(label(row, "title"), points(credit(row, "credit_value"))) for row in rows(data["opportunities"])]
    return {"tasks": tasks, "opportunities": opportunities}


def read(name, now, rails, uri, token, custom_headers=()):
    path = PATHS[name]
    if token or name != "events":
        try:
            if token:
                data = station.request(token, uri + path, custom_headers=custom_headers)
            else:
                data = portal.read_json(uri + path, custom_headers)
            return decode(name, data, now)
        except HTTPError as error:
            reason = f"HTTP {error.code}"
            error.close()
        except (OSError, HTTPException, ValueError, KeyError, TypeError, OverflowError, RecursionError) as error:
            reason = type(error).__name__
    else:
        reason = "WELCOMEPI_RAILS_TOKEN is missing"
    polling.check()
    FEED_LOG.warning("WelcomePi feed %s: %s; falling back to MongoDB", path, reason)
    try:
        if name == "events":
            return rails.eventbrite(now)
        if name == "leaders":
            return rails.leaderboard()
        return {"tasks": rails.task_details(now), "opportunities": rails.opportunities(None, now, 10)}
    except CancelledError:
        raise
    except Exception as error:
        FEED_LOG.error("WelcomePi feed %s: MongoDB fallback failed (%s)", path, type(error).__name__)
        raise
