"""Pair two distinct physical taps. Door check-ins never enter this state."""
from dataclasses import dataclass
from datetime import datetime
from urllib.error import HTTPError, URLError
import json
from urllib.request import build_opener

from .portal import MAX_RESPONSE, NoRedirect, rails_request
from .state import local_datetime


PAIR_SECONDS = 30


def station_request(settings, operation, uid, confirmation=None):
    body = {"cardUid": uid}
    if confirmation:
        body["confirmationToken"] = confirmation
    request = rails_request(f"{settings.rails_uri}/api/welcomepi/reservations/{operation}",
                            settings.rails_http_headers, data=json.dumps(body).encode(),
                            headers={"Authorization": "Bearer " + settings.reservation_token,
                                     "Content-Type": "application/json", "Accept": "application/json"})
    for attempt in range(2):
        try:
            with build_opener(NoRedirect()).open(request, timeout=5) as response:
                raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise ValueError("Oversized attendance response")
            result = json.loads(raw)
            if (not isinstance(result, dict) or result.get("action") not in ("check_in", "check_out", None)
                    or not isinstance(result.get("reservations"), list) or not isinstance(result.get("blocked"), list)):
                raise ValueError("Invalid attendance response")
            for row in result["reservations"] + result["blocked"]:
                if not isinstance(row["resource"], str) or not datetime.fromisoformat(row["endAt"]).tzinfo:
                    raise ValueError("Invalid reservation details")
            if any(not isinstance(row.get("reason"), str) for row in result["blocked"]):
                raise ValueError("Invalid attendance decision")
            if operation == "confirm" and (not result["action"] or not result["reservations"]):
                raise ValueError("Missing attendance confirmation")
            return result
        except HTTPError as error:
            if error.code < 500 or attempt or not confirmation:
                raise
        except (OSError, URLError):
            if attempt or not confirmation:
                raise


@dataclass
class Tap:
    number: int
    uid: str
    at: float
    kind: str = ""
    preview: dict | None = None
    member_id: object = None
    card_id: object = None


class Attendance:
    def __init__(self, settings, submit, clock):
        self.settings, self.submit, self.clock = settings, submit, clock
        self.online = False
        self.number = 0
        self.clear()

    def clear(self):
        self.taps = []
        self.confirming = None
        self.confirmed_taps = []
        self.notice = None
        self.after_notice = None
        self.deadline = 0
        self.notice_page = 0
        self.notice_pages = 1

    def affected_by(self, collection, doc, previous=None):
        taps = self.taps + self.confirmed_taps
        if collection == "members":
            return any(t.member_id == doc["_id"] for t in taps)
        if collection == "cards":
            uids = {str(row.get("uid", "")).upper() for row in (previous, doc) if row}
            return any(t.uid in uids or t.card_id == doc["_id"] for t in taps)
        return False

    def begin(self, uid, at):
        last = self.taps[-1:] if self.taps else []
        self.clear()
        self.number += 1
        if self.online and self.settings.reservation_token:
            if last and last[0].uid != uid and 0 <= at - last[0].at <= PAIR_SECONDS:
                self.taps = last
            self.taps.append(Tap(self.number, uid, at))

    def show(self, title, lines, until):
        self.notice = (title, tuple(lines))
        self.deadline, self.notice_page, self.notice_pages = until, 0, 1

    def identify(self, uid, at, kind, member=None):
        tap = next((t for t in self.taps if t.uid == uid and t.at == at), None)
        if tap is None or tap.kind or self.clock() > self.taps[-1].at + PAIR_SECONDS:
            return
        tap.kind = kind
        if member:
            tap.member_id, tap.card_id = member.member_id, member.card_id
        if len(self.taps) == 2 and self.taps[0].kind == self.taps[1].kind:
            self.taps = self.taps[-1:]
            if tap is not self.taps[0]:
                return
        if kind == "member":
            self.submit("attendance_preview", (tap.number,), station_request, self.settings, "preview", uid)
        self.advance()

    def advance(self):
        member = next((t for t in self.taps if t.kind == "member"), None)
        paired = member and any(t.kind == "reservations" for t in self.taps)
        # begin() enforces the interval between physical taps. Allow an
        # already-presented second card time to finish its lookup and preview.
        end = self.taps[-1].at + PAIR_SECONDS
        if self.clock() > end:
            self.clear()
        elif paired and member.preview is not None:
            preview = member.preview
            self.confirmed_taps = self.taps
            self.taps = []
            if preview.get("confirmationToken"):
                self.confirming = member.number
                self.notice = None
                self.submit("attendance_confirm", (member.number,), station_request, self.settings, "confirm",
                            member.uid, preview["confirmationToken"])
            else:
                self.show("No reservation to check in or out", self.blocked(preview), self.clock() + 8)
        else:
            latest = self.taps[-1]
            if latest.kind == "reservations":
                self.show("Reservations", ["Scan your member fob to check in or out."], latest.at + PAIR_SECONDS)
            elif latest is member and member.preview and member.preview.get("action"):
                verb = "check out" if member.preview["action"] == "check_out" else "check in"
                self.show(f"Scan the Reservations card to {verb}",
                          [r["resource"] for r in member.preview["reservations"]] + self.blocked(member.preview), end)
            elif latest is member and member.preview and member.preview.get("blocked"):
                self.show("Reservation check-in unavailable", self.blocked(member.preview), end)

    @staticmethod
    def blocked(result):
        return [f"{r['resource']} — {r['reason']}" for r in result.get("blocked", [])]

    def result(self, name, number, value):
        if name == "attendance_preview":
            member = next((t for t in self.taps if t.number == number), None)
            if member is None:
                return
            if value is not None:
                member.preview = value
                self.advance()
                return
        elif self.confirming != number:
            return
        if name == "attendance_confirm" and value and value.get("reservations"):
            participants = self.confirmed_taps
            self.clear()
            self.confirmed_taps = participants
            checking_in = value["action"] == "check_in"
            lines = [f"{r['resource']} — {'Ends' if checking_in else 'Ended'} "
                     f"{local_datetime(datetime.fromisoformat(r['endAt'].replace('Z', '+00:00')))}"
                     for r in value["reservations"]]
            self.show("You have Checked In" if checking_in else "You have Checked Out", lines, self.clock() + 8)
            if value.get("blocked"):
                self.after_notice = ("Bookings still waiting", self.blocked(value))
        else:
            self.clear()
            self.show("Reservation scan could not be confirmed", ["Check the reservation and scan again."],
                      self.clock() + 8)

    def tick(self, at):
        if self.taps and at > self.taps[-1].at + PAIR_SECONDS:
            self.clear()
            return True
        if self.notice and at >= self.deadline:
            if self.notice_page + 1 < self.notice_pages and not self.taps:
                self.notice_page += 1
                self.deadline = at + 8
            elif self.after_notice:
                title, lines = self.after_notice
                self.after_notice = None
                self.show(title, lines, at + 8)
            else:
                self.notice = None
                self.confirmed_taps = []
            return True
        return False
