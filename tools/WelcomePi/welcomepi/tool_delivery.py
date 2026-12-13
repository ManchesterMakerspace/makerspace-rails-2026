"""Worker-only access to public Rails artwork and a verified member's own Slack DM."""
from html import escape
from html.parser import HTMLParser
from io import BytesIO
import json
import logging
import re
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener
from xml.etree import ElementTree

from PIL import Image, ImageOps
import qrcode

from .occupancy import raster
from .portal import NoRedirect, rails_request


LOG = logging.getLogger(__name__)


def fetch(request, limit=512 * 1024):
    with build_opener(NoRedirect()).open(request, timeout=5) as response:
        data = response.read(limit + 1)
        if response.status != 200 or len(data) > limit:
            raise ValueError("Unexpected response")
        return data


class PublicPhoto(HTMLParser):
    path = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "img" and "tool-photo" in (attrs.get("class") or "").split():
            self.path = attrs.get("src")


def illustration(base, key, custom_headers=()):
    # Rails owns the date-seeded gallery selection and private file references.
    prefix = "/api/tool/" + key + "/public"
    try:
        page = PublicPhoto()
        page.feed(fetch(rails_request(base + prefix + ".html", custom_headers)).decode("utf-8"))
        if page.path and re.fullmatch(re.escape(prefix) + "/photo/[0-9a-f-]{36}", page.path):
            raw = fetch(rails_request(base + page.path, custom_headers), 10 * 1024 * 1024)
            with Image.open(BytesIO(raw), formats=("JPEG",)) as photo:
                if max(photo.size) <= 1920:
                    photo.thumbnail((800, 800))
                    return ImageOps.autocontrast(photo.convert("RGB")), False
    except Exception as error:
        LOG.warning("Public tool illustration unavailable (%s)", type(error).__name__)
    return public_code(base, key, custom_headers)


def public_code(base, key, custom_headers=()):
    prefix = "/api/tool/" + key + "/public"
    try:
        # Rails allocates the canonical shortcode. Do not guess its domain or slug.
        svg = ElementTree.fromstring(fetch(rails_request(base + prefix + ".svg", custom_headers)))
        code = raster(svg, 640, 640)
        return code.convert("RGB"), True
    except Exception as error:
        LOG.warning("Tool shortcode unavailable (%s), using the public page", type(error).__name__)
        return qrcode.make(base + prefix + ".html").convert("RGB"), True


def slack(token, method, **fields):
    request = Request("https://slack.com/api/" + method, data=urlencode(fields).encode(),
                      headers={"Authorization": "Bearer " + token})
    result = json.loads(fetch(request))
    if not result.get("ok"):
        raise ValueError("Slack rejected the request")
    return result


def deliver(rails, ledger, base, member, tool, image, now, cancelled):
    def owner():
        current = rails.identity(member.uid, now())
        return (current and current.member_id == member.member_id and current.card_id == member.card_id
                and ledger.slack_id(current))

    token = ledger.token
    if not token or cancelled.is_set() or not (user := owner()):
        return False
    text = escape(f"{tool.shop} • {tool.name}", quote=False)
    if not tool.open and not rails.checked_out(member.member_id, tool.key, now()):
        text += (f"\nOpen <{base}/tools/{tool.key}/request-checkout|the checkout page> for "
                 f"{escape(tool.name, quote=False)}, sign in, select *Request checkout* and follow the prompts.")
    channel = slack(token, "conversations.open", users=user)["channel"]["id"]
    if not re.fullmatch("D[A-Z0-9]+", channel):
        return False
    buffer = BytesIO()
    image.save(buffer, "PNG", compress_level=2)
    data = buffer.getvalue()
    slot = slack(token, "files.getUploadURLExternal", filename="tool-card.png", length=len(data))
    url, file_id = slot["upload_url"], slot["file_id"]
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.netloc not in ("files.slack.com", "uploads.slack.com")
            or not re.fullmatch("F[A-Z0-9]+", file_id) or cancelled.is_set()):
        return False
    # No Authorization header on the signed URL. Only completing the upload shares the image.
    fetch(Request(url, data=data, headers={"Content-Type": "application/octet-stream"}))
    if cancelled.is_set() or owner() != user or cancelled.is_set():
        return False
    receipt = slack(token, "files.completeUploadExternal", channel_id=channel, initial_comment=text,
                    files=json.dumps([{"id": file_id, "title": tool.name}]))
    return any(row.get("id") == file_id for row in receipt.get("files", ()))
