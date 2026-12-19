"""Publish one weekly receipt per destination and revise only its running footer."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from datetime import date, timedelta

from analytics.config import EASTERN, environment, now, safe_text, secret
from analytics.providers.common import api_error
from analytics.reports import summary

from .web import SAFE_CODES, SlackError, Web

LOG = logging.getLogger(__name__)


def money(amount, currency):
    if amount is None:
        return "unavailable"
    sign = "−" if amount < 0 else ""
    return sign + ("$" if currency == "USD" else currency + " ") + f"{abs(amount):,.2f}"


def label(value):
    return " ".join(str(value).split()).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def base_text(data, start, end):
    mode = "Sandbox · " if environment() == "sandbox" else ""
    lines = [f"{mode}Financial summary · {start} through {end}", "Latest account balances"]
    for name, balances in data["balances"].items():
        amounts = ", ".join(money(amount, currency) for currency, amount in balances.items())
        lines.append(f"{label(name)} · {amounts or 'unavailable'}")
    if not data["balances"]:
        lines.append("Unavailable")
    for key, title in (("braintree", "Braintree settled gross"), ("eventbrite", "Eventbrite gross sales")):
        amounts = data["sales"].get(key)
        if not amounts:
            lines.append(f"{title} · unavailable")
        for currency, totals in (amounts or {}).items():
            line = f"{title} · {money(totals['gross'], currency)}"
            if key == "braintree":
                line += " · refunds " + money(totals["refunds"], currency)
            lines.append(line)
    if data.get("warnings"):
        lines.append("Some data is incomplete or stale. Review the report for coverage.")
    return "\n".join(lines)


def footer(data):
    parts = ["This week so far"]
    for name, currencies in data["flows"].items():
        for code, amounts in currencies.items():
            plus = money(amounts["income"], code)
            minus = money(amounts["outgo"], code)
            parts.append(f"{label(name)} +{plus} / −{minus}")
    if len(parts) == 1 or data.get("warnings"):
        parts.append("Some data unavailable")
    return " · ".join(parts)


def message(channel, text, **extras):
    if len(text) > 39_000:
        raise ValueError("Summary exceeds Slack's message size")
    if "ts" in extras:
        return dict(channel=channel, text=text, parse="none", **extras)
    return dict(channel=channel, text=text, mrkdwn=False, unfurl_links=False, unfurl_media=False)


class Publisher:
    def __init__(self, store):
        self.store = store
        self.enabled = os.getenv("SLACK_ENABLED", "").lower() == "true"
        self.team = os.getenv("SLACK_TEAM_ID", "")
        self.channel = os.getenv("SLACK_CHANNEL_ID", "")
        self.error_channel = os.getenv("SLACK_ERROR_CHANNEL_ID", "")
        self.api = Web(secret("SLACK_BOT_TOKEN") if self.enabled else "", self.alert, team=self.team,
                       cooldowns=self.store.db.cooldowns if self.enabled else None)
        if self.enabled and not (self.team and self.channel and self.api.token):
            raise ValueError("Slack requires team, channel and bot token")
        self._lock = threading.Lock()
        self._alert_times = {}

    def alert(self, message, payload):
        if not self.enabled or not self.error_channel:
            return
        # Only allow known diagnostic fields. Do not include unknown provider objects,
        # urls, request bodies, arbitrary freeform validation messages or tracebacks.
        fields = {}
        if isinstance(payload, dict):
            for key in ("provider", "method", "status", "code", "error"):
                value = payload.get(key)
                if key == "error" and (not isinstance(value, str) or value not in SAFE_CODES):
                    continue
                if isinstance(value, (int, str)) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,72}", str(value)):
                    fields[key] = safe_text(value)
            if isinstance(payload.get("response"), dict):
                # Reuse the provider allowlist even if callers accidentally pass a raw response.
                fields["response"] = api_error("provider", 400, payload["response"]).payload["response"]
        content = label(safe_text(message))[:180] + " " + label(json.dumps(fields, sort_keys=True))[:1200]
        digest = hashlib.sha256(content.encode()).hexdigest()
        now = time.monotonic()
        with self._lock:
            self._alert_times = {k: t for k, t in self._alert_times.items() if t > now - 3600}
            if digest in self._alert_times:
                return
            self._alert_times[digest] = now
        try:
            self.api.call("chat.postMessage", channel=self.error_channel, text=content, mrkdwn=False,
                          unfurl_links=False, unfurl_media=False, _alert=False)
        except SlackError as exc:
            LOG.error("Slack error alert failed (%s)", exc.code)

    def _footer(self, start, end):
        data = summary(self.store, start, end)
        text = footer(data)
        for account in self.store.accounts():
            if account["type"] in ("plaid", "paypal") and account["name"] not in data["flows"]:
                text += f" · {label(account['name'])} unavailable"
        return text

    def preview(self, start, end):
        sunday = end + timedelta(days=1)
        today = now().astimezone(EASTERN).date()
        through = min(max(sunday, today), sunday + timedelta(days=6))
        return (base_text(summary(self.store, start, end), start, end) + "\n"
                + self._footer(sunday, through))

    def _key(self, start):
        return f"{self.team}:{self.channel}:{start}"

    def _archive(self, current):
        receipts = self.store.db.slack_messages
        # Finish an interrupted rollover even if the new message is already saved.
        for old in receipts.find({"team": self.team, "channel": self.channel, "status": "sent",
                                  "start": {"$lt": current}, "running": True}):
            self.api.call("chat.update", **message(old["channel"], old["base"], ts=old["ts"]))
            receipts.update_one({"_id": old["_id"]}, {"$set": {"running": False, "text": old["base"]}})

    def weekly(self, start, end):
        if not self.enabled:
            return
        receipts = self.store.db.slack_messages
        key = self._key(start)
        old = receipts.find_one({"_id": key})
        if old and old["status"] == "sent":
            self._archive(start.isoformat())
            return
        if old and old["status"] in ("sending", "ambiguous"):
            raise RuntimeError("Verify the Slack receipt before retrying")
        text = self.preview(start, end)
        base = text.rsplit("\n", 1)[0]
        args = message(self.channel, text)
        receipt = {"team": self.team, "channel": self.channel, "start": start.isoformat(), "end": end.isoformat(),
                   "base": base, "text": text, "status": "sending", "running": True}
        if not old:
            receipts.insert_one(dict(receipt, _id=key))
        elif not receipts.update_one({"_id": key, "status": "rejected"}, {"$set": receipt}).modified_count:
            raise RuntimeError("Slack receipt already claimed")
        try:
            response = self.api.call("chat.postMessage", **args)
            if response.get("channel") != self.channel or not response.get("ts"):
                raise SlackError("invalid_receipt", ambiguous=True)
        except SlackError as exc:
            receipts.update_one({"_id": key}, {"$set": {"status": "ambiguous" if exc.ambiguous else "rejected"}})
            raise
        receipts.update_one({"_id": key}, {"$set": {"status": "sent", "ts": response["ts"]}})
        self._archive(start.isoformat())

    def recover(self, start: date, ts: str):
        if not self.enabled:
            raise RuntimeError("Slack disabled")
        if ts != "absent" and not re.fullmatch(r"[0-9]+\.[0-9]+", ts):
            raise ValueError("Provide the verified Slack timestamp or absent")
        fields = {"status": "rejected"} if ts == "absent" else {"ts": ts, "status": "sent"}
        result = self.store.db.slack_messages.update_one(
            {"_id": self._key(start), "status": {"$in": ["ambiguous", "sending"]}}, {"$set": fields})
        if not result.matched_count:
            raise ValueError("No outstanding Slack send for this period")
        if ts != "absent":
            self._archive(start.isoformat())

    def nightly(self, start, end):
        if not self.enabled:
            return
        receipts = self.store.db.slack_messages
        key = self._key(start - timedelta(days=7))
        old = receipts.find_one({"_id": key})
        if not old:
            # Midweek installs do not post a new summary before the first Sunday.
            return
        if old["status"] != "sent" or not old["running"]:
            raise RuntimeError("No active weekly Slack receipt")
        text = old["base"] + "\n" + self._footer(start, end)
        if text != old["text"]:
            self.api.call("chat.update", **message(old["channel"], text, ts=old["ts"]))
            receipts.update_one({"_id": key, "running": True}, {"$set": {"text": text}})
