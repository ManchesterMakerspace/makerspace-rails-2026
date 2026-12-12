"""Bounded display text and receive order for MQTT diagnostics."""
from dataclasses import dataclass, field
from datetime import datetime
from itertools import count


@dataclass(frozen=True)
class MessagePreview:
    topic: str
    payload: str
    when: datetime
    tick: float
    retained: bool = False
    # Wall time can move backwards and multiple deliveries can share a clock tick.
    order: int = field(default_factory=count(1).__next__, init=False)

    @classmethod
    def from_payload(cls, topic, payload, when, tick, retained=False):
        prefix = payload[:24].decode("utf-8", errors="replace")
        printable = "".join(ch if ch.isprintable() else " " for ch in prefix)
        return cls(topic, " ".join(printable.split()), when, tick, retained)
