"""Financial provider contracts. Never log an SDK exception, request, or raw response."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import random
import time
import warnings
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from datetime import time as midnight
from decimal import Decimal
from email.utils import parsedate_to_datetime
from getpass import GetPassWarning, getpass

import requests

from analytics.config import EASTERN

LOG = logging.getLogger(__name__)


@dataclass
class Page:
    transactions: list[dict] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    balances: dict = field(default_factory=dict)
    cursor: str | None = None


def money(value):
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("Missing or invalid amount")
    return result


def iso_day(timestamp):
    if isinstance(timestamp, str):
        timestamp = datetime.fromisoformat(timestamp)
    if timestamp.tzinfo is None:
        raise ValueError("Timestamp must include an offset")
    return timestamp.astimezone(EASTERN).date().isoformat()


def bounds(start: date, end: date):
    def utc(day):
        return datetime.combine(day, midnight.min, EASTERN).astimezone(UTC)
    return utc(start), utc(end + timedelta(days=1))


def stamp(instant):
    return instant.isoformat(timespec="seconds").replace("+00:00", "Z")


def choose(title, labels):
    for number, label in enumerate(labels, start=1):
        # Display only sanitized names in the interactive terminal, never in logs.
        print(f"{number}. {''.join(c for c in str(label) if c.isprintable())[:100]}")
    while True:
        answer = input(title + " (number): ").strip()
        if answer.isdecimal() and 1 <= int(answer) <= len(labels):
            return int(answer) - 1
        print("Select one of the listed numbers.")


def credentials_for(credentials, *fields):
    result = dict(credentials or {})
    with warnings.catch_warnings():
        # Refuse getpass's echo-enabled fallback on a redirected terminal.
        warnings.simplefilter("error", GetPassWarning)
        for name, label in fields:
            while not result.get(name):
                result[name] = getpass(label + ": ").strip()
    return result


# Only known machine codes may escape. APIs can echo user input even in fields
# like message, name, code and details. Never forward those values verbatim.
_SAFE_CODES = frozenset("""
    ACCESS_DENIED ACCOUNT_NOT_FOUND AUTHENTICATION AUTHENTICATION_FAILURE
    AUTHORIZATION AUTHORIZATION_ERROR BAD_CONTINUATION_TOKEN BAD_REQUEST
    CLIENT_ID_RATE_LIMIT_EXCEEDED CONFLICT DATA_UNAVAILABLE FORBIDDEN
    GRAPHQL_VALIDATION_FAILED INSUFFICIENT_PERMISSIONS INTERNAL_SERVER_ERROR
    INVALID_ACCESS_TOKEN INVALID_AUTH INVALID_AUTHENTICATION INVALID_CLIENT
    INVALID_CREDENTIALS INVALID_FIELD INVALID_INPUT INVALID_LINK_TOKEN
    INVALID_PARAMETER INVALID_PERMISSIONS INVALID_PUBLIC_TOKEN INVALID_REQUEST
    INVALID_TOKEN INVALID_USER_TOKEN ITEM_ERROR ITEM_LOGIN_REQUIRED ITEM_LOCKED
    ITEM_NOT_FOUND ITEM_NOT_SUPPORTED MFA_NOT_SUPPORTED NO_ACCOUNTS
    NOT_AUTHORIZED NOT_FOUND OAUTH_REQUEST_REJECTED PERMISSION_DENIED
    PRODUCT_NOT_ENABLED PRODUCT_NOT_READY PRODUCTS_NOT_SUPPORTED
    RATE_LIMIT RATE_LIMIT_ERROR RATE_LIMIT_EXCEEDED RESOURCE_NOT_FOUND
    RESULTSET_TOO_LARGE SERVICE_UNAVAILABLE SYSTEM_ERROR TOO_MANY_REQUESTS
    TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION UNAUTHENTICATED UNAUTHORIZED
    VALIDATION VALIDATION_ERROR USER_SETUP_REQUIRED
""".split())


class ProviderError(Exception):
    """Safe to send to the error channel. The raw exception is never attached."""

    def __init__(self, provider, code, *, status=None, retryable=False, retry_after=None, payload=None):
        self.code = code
        self.status = status
        self.retryable = retryable
        self.retry_after = retry_after
        self.payload = {"provider": provider, "code": code, "status": status}
        if payload:
            self.payload["response"] = payload
        super().__init__(f"{provider} {code}" + (f" (HTTP {status})" if status else ""))


def api_error(provider, status, body, headers=None):
    """Extract allowlisted machine fields only, even on malformed API responses."""
    if not isinstance(body, dict):
        try:
            body = json.loads(body or "{}")
        except (ValueError, TypeError):
            body = {}
    if not isinstance(body, dict):
        body = {}
    sources = [body]
    for key in ("errors", "details"):
        if isinstance(body.get(key), list):
            for error in body[key][:4]:
                if isinstance(error, dict):
                    sources.append(error.get("extensions") or error)
    safe = {}
    for source in sources:
        if isinstance(source, dict):
            for key in ("error_code", "issue", "code", "error", "name", "errorClass", "error_type"):
                value = source.get(key)
                if isinstance(value, str) and value.upper() in _SAFE_CODES:
                    safe[key] = value.upper()
    code = next(iter(safe.values()), "API_ERROR")
    limited = status == 429 or any("RATE_LIMIT" in value or value == "TOO_MANY_REQUESTS"
                                   for value in safe.values())
    retryable = limited or status in (408, 500, 502, 503, 504) or code == "PRODUCT_NOT_READY"
    if limited and code == "API_ERROR":
        code = "RATE_LIMITED"
    delay = next((value for key, value in (headers or {}).items()
                  if key.lower() == "retry-after"), None)
    return ProviderError(provider, code, status=status, retryable=retryable,
                         retry_after=delay, payload=safe or {"body": "[redacted]"})


def retry_seconds(value, now):
    if value is not None:
        try:
            seconds = float(value)
            if math.isfinite(seconds) and seconds >= 0:
                return seconds
        except (ValueError, TypeError):
            try:
                instant = parsedate_to_datetime(str(value))
                return max(0, instant.timestamp() - now)
            except (TypeError, ValueError, OverflowError):
                pass
    return None


class Throttle:
    """Atomically space calls sharing credentials, including across processes."""

    def __init__(self, collection):
        self.collection = collection

    def wait(self, key, interval):
        """Reserve a slot for a safe, opaque key, deferring waits over a minute."""
        while True:
            now = time.time()
            row = self.collection.find_one({"_id": key})
            wait = (row or {}).get("next", 0) - now
            if wait > 60:
                # The scheduler shares one writer with all other providers.
                # Keep the cooldown durable and release the writer for them.
                raise ProviderError(key.split(":")[0], "RATE_LIMIT_DEFERRED", retryable=True)
            if wait > 0:
                time.sleep(wait)
                continue
            if row is None:
                self.collection.update_one({"_id": key}, {"$setOnInsert": {"next": 0}}, upsert=True)
            # Recheck under Mongo's atomic update in case another worker won.
            if self.collection.update_one({"_id": key, "next": {"$lte": now}},
                                          {"$set": {"next": now + interval}}).matched_count:
                return

    def _balance_slot(self, access_token):
        """Reserve a live Balance call under Plaid's per-Item minute and hour caps."""
        key = "plaid:balance:" + hashlib.sha256(access_token.encode()).hexdigest()
        self.collection.update_one({"_id": key}, {"$setOnInsert": {"calls": []}}, upsert=True)
        while True:
            now = time.time()
            previous = self.collection.find_one({"_id": key})["calls"]
            calls = [t for t in previous if t > now - 3600]
            ready = max(calls[-5] + 60 if len(calls) >= 5 else 0,
                        calls[-30] + 3600 if len(calls) >= 30 else 0)
            if ready - now > 60:
                raise ProviderError("plaid", "RATE_LIMIT_DEFERRED", retryable=True)
            if ready > now:
                time.sleep(ready - now)
                continue
            if self.collection.update_one({"_id": key, "calls": previous},
                                          {"$set": {"calls": calls + [now]}}).matched_count:
                return

    def call(self, provider, identity, operation, *, balance_token=None):
        key = provider + ":" + hashlib.sha256(identity.encode()).hexdigest()
        # Eventbrite allows 2,000/hour and 48,000/day per token. Plaid sync
        # allows 50/minute per Item. Apply this budget to the entire app.
        interval = {"eventbrite": 1.85, "plaid": 1.25}.get(provider, 0.25)
        for attempt in range(4):
            self.wait(key, interval)
            if balance_token:
                self._balance_slot(balance_token)
            try:
                return operation()
            except ProviderError as exc:
                failure = exc
            except (requests.RequestException, TimeoutError, ConnectionError):
                failure = ProviderError(provider, "TRANSPORT_ERROR", retryable=True)
            LOG.error("Financial API request failed %s", failure.payload)
            if not failure.retryable:
                raise failure
            now = time.time()
            delay = retry_seconds(failure.retry_after, now)
            if delay is None:
                base = 10 if failure.status == 429 else 1
                delay = base * 2**attempt + random.uniform(0, 1)
            self.collection.update_one({"_id": key}, {"$max": {"next": now + delay}})
            if delay > 60:
                raise ProviderError(provider, "RATE_LIMIT_DEFERRED", status=failure.status,
                                    retryable=True, payload=failure.payload.get("response"))
            if attempt == 3:
                raise failure


def request_json(provider, method, url, **kwargs):
    response = requests.request(method, url, timeout=(5, 45), allow_redirects=False, **kwargs)
    if response.status_code != 200:
        raise api_error(provider, response.status_code, response.content, response.headers)
    try:
        result = response.json(parse_float=Decimal)
    except ValueError:
        raise ProviderError(provider, "INVALID_RESPONSE") from None
    if not isinstance(result, dict):
        raise ProviderError(provider, "INVALID_RESPONSE")
    return result
