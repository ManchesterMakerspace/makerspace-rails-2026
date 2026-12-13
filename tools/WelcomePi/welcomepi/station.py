"""HTTPS station configuration and token-bound, display-only offline scope."""
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import build_opener

from . import polling
from .config import DEFAULT_RAILS_URI
from .portal import MAX_RESPONSE, NoRedirect, rails_request

LOG = logging.getLogger(__name__)
EMPTY = {"shops": [], "tools": {}}


def request(token, url, data=None, *, custom_headers=()):
    req = rails_request(url, custom_headers, data=None if data is None else json.dumps(data).encode(),
                        headers={"Accept": "application/json", "Content-Type": "application/json",
                                 "Cache-Control": "no-store", "Authorization": "Bearer " + token})
    polling.check()
    with build_opener(NoRedirect()).open(req, timeout=5) as response:
        raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise ValueError("Oversized response")
    return json.loads(raw)


def scope(value):
    if not isinstance(value, dict):
        raise ValueError("Invalid station scope")
    shops, tools = value.get("shops"), value.get("tools")
    if (not isinstance(shops, list) or not isinstance(tools, dict)
            or not all(isinstance(i, str) for i in shops)
            or not all(isinstance(k, str) and isinstance(v, str) for k, v in tools.items())):
        raise ValueError("Invalid station resources")
    return {"shops": shops, "tools": tools}


def decode_rows(data):
    from .data import StripeReservation
    if not isinstance(data, list):
        raise ValueError("Invalid reservation list")
    result = []
    for row in data:
        start, end = (datetime.fromisoformat(row[k].replace("Z", "+00:00")) for k in ("start", "end"))
        if not start.tzinfo or not end.tzinfo:
            raise ValueError("Missing reservation timezone")
        result.append(StripeReservation(row["title"], row["owner"], row["resources"], row["status"],
                                       start, end, row["checkedIn"], row["inScope"]))
    return sorted(result, key=lambda r: not r.in_scope)


@dataclass(frozen=True)
class Snapshot:
    station_id: str
    revision: int
    scope: dict
    rows: list


class StationConnection:
    def __init__(self, token, directory=None, *, rails_uri=DEFAULT_RAILS_URI, custom_headers=()):
        self.rails_uri = rails_uri
        self.custom_headers = custom_headers
        self.token = token
        self.online = False
        self.metadata = None
        folder = directory or os.environ.get("STATE_DIRECTORY", "/var/lib/welcomepi")
        # Preserve the deployed default portal cache across upgrades.
        identity = token if rails_uri == DEFAULT_RAILS_URI else rails_uri + "\0" + token
        self.path = Path(folder) / ("scope-" + sha256(identity.encode()).hexdigest() + ".json")
        try:
            value = json.loads(self.path.read_text("utf-8"))
            scope(value["scope"])
            self.metadata = value
        except (OSError, ValueError, TypeError, KeyError):
            pass

    def fetch(self, hours):
        try:
            data = request(self.token, self.rails_uri + "/api/welcomepi/station?" + urlencode({"hours": hours}),
                           custom_headers=self.custom_headers)
        except HTTPError as error:
            if error.code in (401, 403):
                return Snapshot("", 0, EMPTY, [])
            raise
        return Snapshot(data["id"], data["revision"], scope(data["scope"]), decode_rows(data["reservations"]))

    def install(self, snapshot):
        self.online = bool(snapshot.station_id)
        value = {"id": snapshot.station_id, "revision": snapshot.revision, "scope": snapshot.scope}
        if value == self.metadata:
            return
        self.metadata = value
        try:
            with NamedTemporaryFile(mode="w", dir=self.path.parent, encoding="utf-8", delete=False) as tmp:
                json.dump(value, tmp)
            os.replace(tmp.name, self.path)
        except OSError:
            LOG.warning("Could not persist the station display scope")

    def display(self, hours, member=None):
        body = {"hours": hours}
        if member:
            body["cardUid"] = member.uid
        return decode_rows(request(self.token, self.rails_uri + "/api/welcomepi/reservations/display", body,
                                   custom_headers=self.custom_headers))
