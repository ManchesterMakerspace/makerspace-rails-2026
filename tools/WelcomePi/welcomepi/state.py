"""Display transitions and the in-memory index of door credentials."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from enum import Enum, auto
from zoneinfo import ZoneInfo

from .config import DEFAULT_RESERVATION_HOURS


EASTERN = ZoneInfo("America/New_York")
UTC = timezone.utc
HOME = "HTTPS://MEMBERS.MANCHESTERMAKERSPACE.ORG/HOME"
PERSONAL_SECONDS = 120
INFORMATION_SECONDS = 15 * 60
RESERVATION_SCAN_PROMPT = "Your reservation? Scan your keyfob to check in/out!"
INFORMATION_TITLES = {
    "eventbrite": "Upcoming Eventbrite events",
    "tasks": "Available volunteer tasks",
    "checkins": "Check-ins in the past 24 hours",
    "rates": "Membership Options",
    "reservations": f"Reservations in the next {DEFAULT_RESERVATION_HOURS} hours",
    "impact": "This Week at the Makerspace",
    "skills": "What Makers Are Learning",
    "busytimes": "Busy Times",
    "workshopactivity": "Workshop Activity",
    "tool": "Tool Discovery",
}
HANDOFF_SECONDS = 30
SLEEP_SECONDS = 4 * 3600
MEMBER_FIELDS = ("_id", "firstname", "lastname", "status", "role", "expirationTime", "merged_at",
                 "resource_manager_shop_ids", "member_contract_signed_date")
CARD_FIELDS = ("_id", "uid", "member_id", "validity")


def uid_key(uid):
    if isinstance(uid, str) and uid and all(c in "0123456789ABCDEFabcdef" for c in uid):
        return uid.upper()
    return uid


class CardMatch(Enum):
    ABSENT = auto()
    UNLINKED = auto()  # A registered UID without a unique, identifiable owner.
    LINKED = auto()


def day_bounds(now):
    today = now.astimezone(EASTERN).date()
    start = datetime.combine(today, time.min, EASTERN)
    return start.astimezone(UTC), (start + timedelta(days=1)).astimezone(UTC)


def clock_label(value):
    return value.astimezone(EASTERN).strftime("%I:%M %p").lstrip("0")


def local_datetime(value):
    local = value.astimezone(EASTERN)
    return f"{local:%a %b} {local.day}, {local:%Y} · {clock_label(local)} {local:%Z}"


def checkin_time(doc):
    for field in ("timeOf", "time"):
        value = doc.get(field)
        if isinstance(value, datetime):
            return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)
        if isinstance(value, str) and len(value) in (10, 13) and value.isascii() and value.isdecimal():
            value = int(value)
        if isinstance(value, (float, int)) and not isinstance(value, bool) and value > 0:
            try:
                return datetime.fromtimestamp(value / 1000 if value > 10**10 else value, UTC)
            except (ValueError, OverflowError, OSError):
                continue
        if isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                return (parsed if parsed.tzinfo else parsed.replace(tzinfo=EASTERN)).astimezone(UTC)
            except ValueError:
                continue
    return None


@dataclass(frozen=True)
class ApprovalScope:
    shops: frozenset = frozenset()
    tools: frozenset = frozenset()
    assignment_verified: bool = True

    def __bool__(self):
        return bool(self.shops or self.tools)


@dataclass(frozen=True)
class Identity:
    member_id: object
    card_id: object
    uid: str
    first: str
    role: str
    expires_ms: int
    last: str = ""
    managed_shops: frozenset = frozenset()
    signed: bool = False

    @property
    def reads_approver_assignment(self):
        return self.signed or self.role in ("admin", "board_member")

    def valid(self, now):
        return self.expires_ms > now.timestamp() * 1000


def identify(card, member, now):
    if not card or not member or card.get("validity") != "activeMember" or card.get("member_id") != member["_id"]:
        return None
    if member.get("merged_at") is not None or member.get("status") != "activeMember":
        return None
    expiry = member.get("expirationTime")
    if not isinstance(expiry, int) or expiry <= now.timestamp() * 1000:
        return None
    role = member.get("role") or "member"
    shops = member.get("resource_manager_shop_ids") if role in ("resource_manager", "admin", "board_member") else ()
    return Identity(member["_id"], card["_id"], card["uid"], member.get("firstname") or "member", role, expiry,
                    member.get("lastname") or "", frozenset(shops or ()), bool(member.get("member_contract_signed_date")))


class Directory:
    def __init__(self):
        self.members = {}
        self.cards = {}
        self.by_uid = defaultdict(set)

    def update(self, collection, operation, doc):
        key = doc["_id"]
        if collection == "members":
            if operation == "delete" or doc.get("merged_at") is not None:
                self.members.pop(key, None)
            else:
                self.members[key] = doc
            return
        previous = self.cards.pop(key, None)
        if previous:
            key_uid = uid_key(previous["uid"])
            ids = self.by_uid[key_uid]
            ids.discard(key)
            if not ids:
                del self.by_uid[key_uid]
        if operation != "delete" and isinstance(doc.get("uid"), str) and doc["uid"]:
            self.cards[key] = doc
            self.by_uid[uid_key(doc["uid"])].add(key)

    def card_for_uid(self, uid):
        ids = self.by_uid.get(uid_key(uid))
        if not ids or len(ids) != 1:
            return None
        return self.cards[next(iter(ids))]

    def lookup(self, uid, now):
        card = self.card_for_uid(uid)
        if card:
            return identify(card, self.members.get(card.get("member_id")), now)


class SkillsSession:
    """Live approvals survive retaps, but never a change of visit."""

    def __init__(self):
        self.seen = set()
        self.candidates = []
        self.revision = self.reading = self.loaded = 0

    def change(self, operation, checkout):
        if operation == "insert" and checkout is not None:
            if checkout in self.seen:
                return False
            self.seen.add(checkout)
            self.candidates.append(checkout)
        self.revision += 1
        return True

    def accept(self, rows):
        # Only the current winner can carry forward. Revocation must not revive a prior winner.
        self.candidates = [row.promoted_by for row in rows if row.promoted_by is not None]
        self.loaded = self.reading


class Screen:
    """A door greeting can show a first name. Personal pages require an identity."""

    def __init__(self, started):
        self.page = "board"
        self.reservation_heading = INFORMATION_TITLES["reservations"]
        self.greeting = False
        self.record_first = ""
        self.info_uid = None
        self.wild = False
        self.skills = None
        self.member = None
        self.local = False
        self.scope = None
        self.waiting_taps = 0
        self.pending = None
        self.generation = 0
        self.visit = 0  # Stable across data invalidation and greeting enrichment.
        self.welcome_presented_at = None
        self.dated_welcome_presented = False
        self.entered = self.last_activity = started

    def show(self, page, at, member=None, *, record_first="", local=False, scope=None):
        self.page, self.member, self.entered = page, member, at
        self.record_first = record_first
        self.local, self.scope, self.waiting_taps = local, scope, 0
        if local and scope is None and not member.reads_approver_assignment:
            self.scope = ApprovalScope(member.managed_shops)
        self.info_uid = None
        self.wild = False
        self.skills = SkillsSession() if page == "skills" else None
        self.greeting = page == "agenda"
        self.pending = None
        self.generation += 1
        self.visit += 1
        self.welcome_presented_at = None
        self.dated_welcome_presented = False

    def show_information(self, command, uid, at):
        self.show(command, at)
        self.info_uid = uid
        self.skills_days = 1
        self.last_activity = max(self.last_activity, at)

    @property
    def next_skills_days(self):
        return next((days for days in (3, 30, 60, 90) if days > self.skills_days), None)

    def greet_record(self, name, at):
        first = name.split()[0]
        if self.page in ("checkouts", "details"):
            return False
        self.last_activity = max(at, self.last_activity)
        if self.page != "welcome" or self.record_first != first:
            self.show("welcome", at, record_first=first)
        return True

    def enrich_greeting(self, member):
        """Keep the first frame and its activity clock while the agenda loads."""
        self.page, self.member, self.greeting = "agenda", member, True

    def scan(self, member, local, at):
        self.last_activity = max(at, self.last_activity)
        same = self.member is not None and member.member_id == self.member.member_id
        if same and not local:
            return
        if local and self.local and same and uid_key(member.uid) == uid_key(self.member.uid):
            if member != self.member:
                visit = self.visit
                self.update_member(member, at)
                if visit != self.visit:
                    return
            if self.sequence:
                self.advance(at)
            else:
                self.waiting_taps += 1
            return
        if not local and self.page in ("checkouts", "details") and at < self.entered + HANDOFF_SECONDS:
            self.pending = member
            return
        self.show("agenda", at, member, local=local)

    @property
    def sequence(self):
        if not self.local:
            return ()
        if self.member.role in ("admin", "resource_manager") or self.member.managed_shops or self.scope:
            return ("agenda", "details")
        if self.scope is None:
            return ()  # Await the scoped read before choosing a second screen.
        if not self.scope.assignment_verified:
            return ("agenda", "details")  # Keep the existing private details available during a read failure.
        return ("agenda", "checkouts", "details")

    def advance(self, at):
        sequence = self.sequence
        index = sequence.index(self.page) + 1
        if index == len(sequence):
            self.show("board", at)
        else:
            waiting, entered = self.pending, self.entered
            self.show(sequence[index], at, self.member, local=True, scope=self.scope)
            if waiting:
                # Turning another personal page does not restart a waiting door arrival's deadline.
                self.pending, self.entered = waiting, entered

    def set_scope(self, scope, at):
        previous, self.scope = self.scope, scope
        if self.page not in self.sequence:
            self.show("agenda", at, self.member, local=True, scope=scope)
        elif previous is not None and previous != scope:
            self.generation += 1  # Discard rows fetched with the old grants.
        taps, self.waiting_taps = self.waiting_taps, 0
        for _ in range(taps):
            if self.local:
                self.advance(at)

    def tick(self, at, now):
        idle = at - self.last_activity
        if idle >= SLEEP_SECONDS:
            if self.page != "sleep":
                self.show("sleep", at)
        elif ((self.page in ("welcome", "agenda", "checkouts", "details") and idle >= PERSONAL_SECONDS)
              or (self.info_uid is not None and self.page not in ("tool", "floorplan")
                  and at - self.entered >= INFORMATION_SECONDS)
              or (self.member and not self.member.valid(now))):
            self.show("board", at)
        elif self.pending and at >= self.entered + HANDOFF_SECONDS:
            arrival, self.pending = self.pending, None
            if arrival.valid(now):
                self.show("agenda", at, arrival)

    def reconcile(self, directory, now, at):
        if self.pending:
            current = directory.lookup(self.pending.uid, now)
            self.pending = current if current and current.member_id == self.pending.member_id else None
        if self.member:
            current = directory.lookup(self.member.uid, now)
            if not current or current.member_id != self.member.member_id:
                self.show("board", at)
            elif current != self.member:
                self.update_member(current, at)

    def update_member(self, current, at):
        old = self.member
        if self.local and (old.role, old.managed_shops, old.signed) != (current.role, current.managed_shops, current.signed):
            self.show("agenda", at, current, local=True)
        else:
            self.member = current
            self.generation += 1
