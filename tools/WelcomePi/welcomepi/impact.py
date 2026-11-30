"""Community totals for the public impact card. Only aggregates reach the display."""
from dataclasses import dataclass
from datetime import timedelta
from enum import Enum
import logging

from pymongo.errors import PyMongoError

from .logs import driver_detail
from .state import UTC


class Metric(Enum):
    TOOL_SIGNOFFS = ("Tool sign-offs", "A tool sign-off means a member gained clearance to use another tool.")
    VOLUNTEER_POINTS = ("Volunteer points", "Want to help this week? Tap the tasks card.")
    GROUP_QUESTS = ("Group quests completed", "Ask The Ledger for additional quests")
    EVENTS = ("Events hosted", "Suggest a new class in #discuss-education")
    KUDOS = ("Kudos granted", "Type /kudos in Slack to send a thank you to your fellow member")
    TOURS = ("Tours conducted", "Tours introduce visitors to the shops. Tap the tasks card to look for a tour to lead.")
    NEW_MEMBERS = ("New members joined", "Say hello and help a new member find their way around.")

    def __init__(self, label, explanation):
        self.label = label
        self.explanation = explanation


@dataclass(frozen=True)
class WeeklyImpact:
    totals: dict[Metric, int]
    unavailable: tuple[str, ...] = ()

    def next_metric(self, current):
        order = tuple(Metric)
        start = order.index(current) + 1 if current is not None else 0
        return next((metric for metric in order[start:] + order[:start] if metric in self.totals), None)


def read_impact(rails, ledger, now):
    end = now.astimezone(UTC)
    start = end - timedelta(days=7)
    totals, unavailable = {}, []
    for name, source in (("Makerspace", rails), ("Ledger", ledger)):
        try:
            totals.update(source.impact_counts(start, end))
        except (PyMongoError, OSError) as error:
            logging.getLogger(__name__).warning("Weekly impact read for %s failed: %s", name, driver_detail(error))
            unavailable.append(name)
    return WeeklyImpact({metric: totals[metric] for metric in Metric if totals.get(metric, 0) > 0},
                        tuple(unavailable))
