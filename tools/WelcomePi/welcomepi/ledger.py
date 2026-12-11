"""Read the Ledger's character sheet, delivered kudos and current private artwork."""
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import Message
from http.client import HTTPException
from io import BytesIO
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from PIL import Image
from pymongo.errors import PyMongoError

from . import polling
from .impact import Metric
from .logs import AVATAR_LOG, driver_detail


AVATAR_DOWNLOAD_LIMIT = 2_000_000
HTML_LOG_PART_SIZE = 1024  # Leave room for the syslog header in each UDP datagram.


@dataclass(frozen=True)
class Avatar:
    file_id: str
    revision: str
    full_file_id: str = ""


@dataclass(frozen=True)
class Suggestion:
    paragraph: str
    expiration: datetime


@dataclass
class Details:
    sections: list
    rank: int | None = None
    avatar: Avatar | None = None
    suggestion: Suggestion | None = None


def deepest_skill(tools, cleared):
    """Ledger ranks cleared tools by depth in the enabled prerequisite graph."""
    pending = {str(row["_id"]): row for row in tools}
    depths, candidates = {}, []
    while pending:
        resolved = []
        for key, tool in pending.items():
            prerequisites = [str(p) for p in tool.get("prerequisite_ids", [])]
            if not all(p in depths for p in prerequisites):
                continue
            depth = 1 + max((depths[p] for p in prerequisites), default=-1)
            depths[key] = depth
            if key in cleared and not tool.get("open") and tool.get("name"):
                candidates.append((-depth, tool["name"].casefold(), key, tool["name"]))
            resolved.append(key)
        if not resolved:  # Cycles and missing prerequisites cannot establish a depth.
            break
        for key in resolved:
            del pending[key]
    return min(candidates)[3] if candidates else "No recorded clearance"


class LedgerData:
    def __init__(self, database, rails, excluded, slack_token):
        self.database = database
        self.rails = rails
        self.excluded = excluded
        self.token = slack_token

    def slack_id(self, member):
        links = self.rails.db.slack_users
        rows = list(links.find({"member_id": member.member_id, "invalidated_at": None}, ["slack_id"]).limit(2))
        uid = rows[0].get("slack_id") if len(rows) == 1 else None
        if not isinstance(uid, str) or not re.fullmatch("[UW][A-Z0-9]+", uid) or uid in self.excluded:
            return None
        if links.count_documents({"slack_id": uid, "invalidated_at": None}, limit=2) != 1:
            return None
        return uid

    def participant(self, member):
        db = self.database()
        key = str(member.member_id)
        record = db.ledger_participants.find_one({"_id": key, "opted_in": True},
            ["rank", "xp", "metrics", "import_pending", "preferences.avatars"])
        if not record:
            return None, None
        uid = self.slack_id(member)
        identity = db.ledger_catalog.find_one({"_id": "identity:" + key}, ["deactivated", "bot"]) or {}
        if not uid or identity.get("deactivated") or identity.get("bot"):
            return None, None
        return record, uid

    def paused(self):
        control = self.database().ledger_catalog.find_one({"_id": "control"}, ["paused"])
        return bool(control and control.get("paused"))

    def impact_counts(self, start, end):
        # There is one group completion receipt per quest and one kudos receipt
        # per accepted submission. Aggregate on the server, including private kudos.
        rows = self.database().ledger_evidence.aggregate([
            {"$match": {"kind": {"$in": ["quest_group_completion", "kudos"]}, "at": {"$gte": start, "$lte": end}}},
            {"$group": {"_id": "$kind", "total": {"$sum": 1}}},
        ])
        counts = {row["_id"]: row["total"] for row in rows}
        return {Metric.GROUP_QUESTS: counts.get("quest_group_completion", 0), Metric.KUDOS: counts.get("kudos", 0)}

    def artwork(self, member, participant, uid):
        if not participant or not participant.get("preferences", {}).get("avatars", True):
            return None
        try:
            current = self.database().ledger_avatars.find_one(
                {"_id": "current:" + str(member.member_id), "kind": "current",
                 "rank": participant["rank"], "slack_id": uid},
                ["avatar.file_id", "avatar512.file_id", "revision"])
        except PyMongoError as error:
            AVATAR_LOG.error("Custom Ledger avatar lookup for member %s failed: %s",
                             member.member_id, driver_detail(error))
            return None
        if not current:
            return None
        small, full = current.get("avatar512"), current.get("avatar")
        if (not isinstance(small, dict) or not small.get("file_id") or not current.get("revision")
                or not isinstance(full, dict) or not full.get("file_id")):
            AVATAR_LOG.error("Custom Ledger avatar for member %s is missing a file reference or revision", member.member_id)
            return None
        return Avatar(small["file_id"], current["revision"], full["file_id"])

    def suggestion(self, member, now):
        try:
            if not member.valid(now) or self.paused():
                return None
            row = self.database().ledger_checkout_suggestions.find_one(
                {"_id": str(member.member_id), "expiration": {"$gt": now}}, ["paragraph", "expiration"]) or {}
        except PyMongoError:
            return None  # The suggestion is optional on both personal screens.
        text, end = row.get("paragraph"), row.get("expiration")
        if not isinstance(text, str) or not text.strip() or len(text) > 500 or not isinstance(end, datetime):
            return None
        end = end if end.tzinfo else end.replace(tzinfo=timezone.utc)
        return Suggestion(text.strip(), end) if end > now else None

    def details(self, member, now):
        db = self.database()
        key = str(member.member_id)
        participant, uid = self.participant(member)
        if not participant:
            kudos = db.ledger_evidence.find(
                {"kind": "kudos", "recipient": key, "deliveries.recipient.status": "delivered"},
                ["message", "at"]).sort([("at", -1), ("_id", -1)])
            rows = [(r["message"], "") for r in kudos if r.get("message")]
            if not rows:
                rows = [("Want to thank a user for their help? Type /kudos in Slack to send a thank you!", "")]
            return Details([("Kudos received", rows),
                            ("Current checkouts", self.rails.checkouts(member, now))], suggestion=self.suggestion(member, now))
        if self.paused():
            return Details([("Character sheet", [("The Ledger is paused.", "")])])
        rank = participant["rank"]
        display = db.ledger_catalog.find_one({"_id": "rank_display"}, ["ranks.name", "ranks.slot"]) or {}
        title = "Participant" if not rank else next(
            (r["name"] for i, r in enumerate(display.get("ranks", []), 1) if r.get("slot", i) == rank),
            f"Rank {rank}")
        shops = self.rails.db.shops.distinct("_id", {"disabled": {"$ne": True}})
        tools = self.rails.db.tools.find({"disabled": {"$ne": True}, "shop_id": {"$in": shops}},
                                         ["name", "open", "prerequisite_ids"])
        cleared = self.rails.db.tool_checkouts.distinct("tool_id", {"member_id": member.member_id, "revoked_at": None})
        skill = deepest_skill(tools, {str(t) for t in cleared})
        achievements = db.ledger_awards.count_documents({"member_id": key})
        rows = [(title, f"{participant.get('xp', '0')} XP"), ("Deepest cleared skill", skill),
                ("Recorded achievements", str(achievements))]
        metrics = [(k.replace("_", " ").title(), str(v)) for k, v in sorted(participant.get("metrics", {}).items())]
        if participant.get("import_pending"):
            metrics.append(("Verified history import pending", ""))
        return Details([("Character sheet", rows), ("Progress", metrics)], rank,
                       self.artwork(member, participant, uid), self.suggestion(member, now))

    def download(self, member, ref):
        image = fetch_avatar(self.token, ref)
        if image is None:
            return None
        # The file/consent can change during the network round trip.
        participant, uid = self.participant(member)
        if self.paused() or self.artwork(member, participant, uid) != ref:
            return None
        return image


class PrivateFileRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A redirect is not permission to forward a bearer token to another host.
        if urlsplit(newurl).scheme != "https" or urlsplit(newurl).netloc != urlsplit(req.full_url).netloc:
            return None
        polling.check()
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class AvatarFileError(Exception):
    """An operator-facing reason containing no private URL or response body."""


def avatar_file_info(opener, headers, file_id):
    url = "https://slack.com/api/files.info?" + urlencode({"file": file_id})
    polling.check()
    with opener.open(Request(url, headers=headers), timeout=4) as response:
        info = json.loads(response.read(128 * 1024))
    if not isinstance(info, dict):
        raise AvatarFileError("invalid file metadata")
    if not info.get("ok"):
        code = info.get("error")
        raise AvatarFileError(code if isinstance(code, str) and re.fullmatch(r"[a-z0-9_]{1,64}", code) else "request refused")
    file = info.get("file")
    if not isinstance(file, dict) or file.get("id") != file_id:
        raise AvatarFileError("file ID missing or mismatched")
    if file.get("mimetype") != "image/jpeg":
        raise AvatarFileError("file is not marked as image/jpeg")
    if file.get("is_external") or file.get("mode") == "external" or file.get("filetype") == "remote":
        raise AvatarFileError("file is externally hosted")
    urls = []
    for key in ("url_private_download", "url_private"):
        url = file.get(key)
        if isinstance(url, str) and url not in urls:
            parts = urlsplit(url)
            if parts.scheme == "https" and parts.netloc == "files.slack.com":
                urls.append(url)
    if not urls:
        raise AvatarFileError("missing or untrusted private download URL")
    return urls, file.get("size")


def log_avatar_html(file_id, request, response, data):
    if data.startswith(b"\xff\xd8\xff"):
        return False
    content_type = Message()
    content_type["Content-Type"] = response.headers.get("Content-Type", "")
    prefix = data[:512].removeprefix(b"\xef\xbb\xbf").lstrip().lower()
    if (content_type.get_content_type() not in ("text/html", "application/xhtml+xml")
            and not prefix.startswith((b"<!doctype html", b"<html", b"<head", b"<body"))):
        return False

    body = data[:AVATAR_DOWNLOAD_LIMIT]
    try:
        source = body.decode(content_type.get_content_charset() or "utf-8", errors="replace")
    except LookupError:
        source = body.decode("utf-8", errors="replace")
    # Slack error pages can echo the request. Redact before splitting across records.
    token = request.get_header("Authorization").removeprefix("Bearer ")
    source = source.replace(token, "[redacted]")
    source = re.sub(r"""(?i)https?:(?:\\?/){2}files\.slack\.com\\?/[^\s<>"']+""", "[private Slack URL]", source)
    # JSON quoting preserves line breaks and control characters in single-line records.
    source = json.dumps(source, ensure_ascii=True)
    count = (len(source) + HTML_LOG_PART_SIZE - 1) // HTML_LOG_PART_SIZE
    limit = f", truncated at {AVATAR_DOWNLOAD_LIMIT} bytes" if len(data) > AVATAR_DOWNLOAD_LIMIT else ""
    for part in range(count):
        start = part * HTML_LOG_PART_SIZE
        AVATAR_LOG.error("Custom Ledger avatar %s: Slack returned HTML (HTTP %s%s), body %d/%d: %s",
                         file_id, response.getcode(), limit, part + 1, count, source[start:start + HTML_LOG_PART_SIZE])
    return True


def read_avatar_jpeg(opener, request, file_id, side, file_size):
    try:
        polling.check()
        response = opener.open(request, timeout=4)
    except HTTPError as error:
        response = error  # urllib exposes the server's error page as a readable response.
    with response:
        data = response.read(AVATAR_DOWNLOAD_LIMIT + 1)
        html = log_avatar_html(file_id, request, response, data)
        if isinstance(response, HTTPError):
            raise response
    if html:
        raise AvatarFileError("Slack returned HTML; check the token's access to the private file")
    if len(data) > AVATAR_DOWNLOAD_LIMIT:
        raise AvatarFileError("file exceeds 2,000,000 bytes")
    if not data.startswith(b"\xff\xd8\xff"):
        raise AvatarFileError(f"image decoding: expected JPEG data, received {len(data)} bytes")
    # Slack can re-encode the upload. files.info describes the hosted JPEG.
    if type(file_size) is not int or file_size <= 0:
        raise AvatarFileError("Slack supplied no valid byte count for this file")
    if len(data) != file_size:
        raise AvatarFileError(f"file size mismatch (received {len(data)} bytes, Slack reports {file_size})")
    try:
        with Image.open(BytesIO(data)) as image:
            if image.format != "JPEG" or image.size != (side, side):
                raise AvatarFileError(f"image decoding: expected a {side} × {side} JPEG")
            rgb = image.convert("RGB")
            return rgb if side == 512 else rgb.resize((512, 512), Image.Resampling.LANCZOS)
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise AvatarFileError(f"image decoding: {type(error).__name__}") from None


def fetch_avatar(token, ref):
    stage = "Slack files.info"
    file_id = ref.file_id

    def failed(reason):
        AVATAR_LOG.error("Custom Ledger avatar %s failed during %s: %s", file_id, stage, reason)
        return None

    if not token:
        return failed("WELCOMEPI_SLACK_TOKEN is unset")
    opener = build_opener(PrivateFileRedirect())
    headers = {"Authorization": "Bearer " + token}
    variants = [(ref.file_id, 512)]
    if ref.full_file_id:
        variants.append((ref.full_file_id, 1254))
    try:
        for file_id, side in variants:
            stage = "Slack files.info"
            urls, file_size = avatar_file_info(opener, headers, file_id)
            stage = "Slack file download"
            reasons = []
            for url in urls:
                try:
                    return read_avatar_jpeg(opener, Request(url, headers=headers), file_id, side, file_size)
                except AvatarFileError as error:
                    reasons.append(str(error))
            reason = "; ".join(dict.fromkeys(reasons))
            if side == 512 and len(variants) > 1:
                AVATAR_LOG.warning("Custom Ledger avatar %s: %s; trying full-size file %s",
                                   file_id, reason, ref.full_file_id)
            else:
                return failed(reason)
    except AvatarFileError as error:
        return failed(str(error))
    except HTTPError as error:
        return failed(f"HTTP {error.code}")
    except URLError as error:
        return failed(f"connection failed ({type(error.reason).__name__})")
    except (HTTPException, OSError, ValueError, Image.DecompressionBombError) as error:
        # Raw transport and decoder exceptions can echo private URLs or file contents.
        return failed(type(error).__name__)
