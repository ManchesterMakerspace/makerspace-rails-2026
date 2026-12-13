"""Slack Web API and single-use external uploads with conservative retry semantics."""
from __future__ import annotations

import logging
import random
import threading
import time
from urllib.parse import urlsplit

import requests
from pymongo.errors import PyMongoError

from analytics.providers.common import ProviderError, Throttle, retry_seconds

LOG = logging.getLogger(__name__)
AMBIGUOUS = {"chat.postMessage", "files.completeUploadExternal", "views.open"}
TRANSIENT = {"service_unavailable", "internal_error", "fatal_error", "request_timeout"}
SAFE_CODES = TRANSIENT | {
    "invalid_auth", "not_authed", "token_revoked", "account_inactive", "missing_scope",
    "channel_not_found", "not_in_channel", "is_archived", "message_not_found", "cant_update_message",
    "invalid_blocks", "invalid_arguments", "invalid_trigger_id", "expired_trigger_id", "exchanged_trigger_id",
    "ratelimited", "rate_limited", "hash_conflict", "view_not_found", "not_found", "invalid_view",
    "file_type_not_allowed", "file_upload_size_restricted", "file_uploads_disabled",
    "file_uploads_except_images_disabled", "access_denied", "no_permission", "msg_too_long",
}


class SlackError(RuntimeError):
    def __init__(self, code, *, ambiguous=False):
        self.code = code
        self.ambiguous = ambiguous
        super().__init__(code)


def retry_after(header):
    return retry_seconds(header, time.time()) or 0


class Web:
    def __init__(self, token, on_error=None, *, team="", cooldowns=None,
                 post=None, sleep=time.sleep, clock=time.monotonic):
        self.token, self.on_error = token, on_error
        self.team = team
        self.throttle = Throttle(cooldowns) if cooldowns is not None else None
        self.post, self.sleep, self.clock = post or requests.post, sleep, clock
        self.lock = threading.Lock()
        self.cooldown = {}

    def _wait(self, method):
        if self.throttle:
            # Slack tiers 3 and 4 permit at least 50 and 100 calls per minute.
            # Pace chat.postMessage conservatively across all channels in this workspace.
            interval = 1.25 if method in ("chat.postMessage", "chat.update", "conversations.open") else 0.65
            try:
                self.throttle.wait(f"slack:{self.team}:{method}", interval)
            except ProviderError:
                raise SlackError("rate_limit_deferred") from None
            except PyMongoError:
                raise SlackError("cooldown_store_unavailable") from None
        else:
            # The Socket Mode listener has no Atlas write permission.
            with self.lock:
                wait = self.cooldown.get(method, 0) - self.clock()
            if wait > 0:
                self.sleep(wait)

    def _defer(self, method, pause):
        if self.throttle:
            self.throttle.collection.update_one(
                {"_id": f"slack:{self.team}:{method}"}, {"$max": {"next": time.time() + pause}}, upsert=True)
        else:
            with self.lock:
                self.cooldown[method] = max(self.cooldown.get(method, 0), self.clock() + pause)

    def call(self, method, *, _alert=True, _before=None, _file=None, _url=None, **data):
        # No redirects or bearer credentials on signed upload URLs.
        if _file is not None:
            url = urlsplit(_url)
            if url.scheme != "https" or url.netloc != "files.slack.com":
                raise SlackError("unsafe_upload_url")
        elif not self.token:
            raise SlackError("missing_token")

        for attempt in range(4):
            self._wait(method)
            if _before:
                _before()
            status, code, delay, error = 0, "connection_error", 0, None
            try:
                if _file is not None:
                    with _file.open("rb") as stream:
                        response = self.post(_url, data=stream, timeout=(5, 120), allow_redirects=False)
                else:
                    # The first upload step accepts only application/x-www-form-urlencoded.
                    body = {"data": data} if method == "files.getUploadURLExternal" else {"json": data}
                    response = self.post("https://slack.com/api/" + method, **body,
                                         headers={"Authorization": "Bearer " + self.token},
                                         timeout=(3, 20), allow_redirects=False)
                status = response.status_code
                if status == 200 and _file is not None:
                    return {}
                try:
                    body = response.json()
                except ValueError:
                    body = {}
                if not isinstance(body, dict):
                    body = {}
                if status == 200 and body.get("ok") is True:
                    return body
                error = body.get("error")
                code = error if isinstance(error, str) and error in SAFE_CODES else "slack_error"
                delay = retry_after(response.headers.get("Retry-After"))
            except requests.RequestException:
                pass
            limited = status == 429 or code in {"ratelimited", "rate_limited"}
            unknown = status in (0, 408) or status >= 500 or code in TRANSIENT or (status == 200 and not error)
            ambiguous = unknown and method in AMBIGUOUS and not limited
            LOG.error("Slack %s returned %s (%s)", method, status, code)
            if limited or (unknown and not ambiguous):
                pause = max(delay, 2 ** attempt + random.random())
                self._defer(method, pause)
                if attempt < 3:
                    continue
            if _alert and self.on_error and code not in {"hash_conflict", "view_not_found", "not_found"}:
                self.on_error("Slack API failure", {"method": method, "status": status, "error": code})
            raise SlackError(code, ambiguous=ambiguous)

    def upload(self, channel, path, before):
        info = self.call("files.getUploadURLExternal", filename=path.name,
                         length=path.stat().st_size, _before=before)
        self.call("upload", _file=path, _url=info["upload_url"], _before=before)
        self.call("files.completeUploadExternal", channel_id=channel,
                  files=[{"id": info["file_id"], "title": path.name}], _before=before)
