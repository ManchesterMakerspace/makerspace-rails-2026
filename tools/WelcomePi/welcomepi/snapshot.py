"""Bounded HTTP snapshot retrieval. The subprocess owns all network resources."""
from base64 import b64encode
from dataclasses import dataclass
import http.client
from io import BytesIO
from pathlib import Path
import re
import ssl
import subprocess
import sys
import time
from typing import TYPE_CHECKING
import warnings
from urllib.parse import unquote_to_bytes, urljoin, urlsplit

if TYPE_CHECKING:
    from PIL import Image

URL_CHAR = r"A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-"
DEADLINE = 8
# One full-HD frame is under 8 MiB at four bytes per pixel. Leave room on the
# 512 MB Pi for orientation, alpha compositing, and the active display buffers.
MAX_SNAPSHOT_PIXELS = 1920 * 1080


@dataclass(frozen=True, eq=False)
class Snapshot:
    image: "Image.Image"
    caption: str
    camera: str = ""


def camera_name(topic):
    # The final two levels of a camera event are <camera>/<event>.
    levels = topic.strip("/").rsplit("/", 2)
    if len(levels) >= 2:
        first = re.match(r"[^\W\d_]+", levels[-2])
        if first:
            return first.group()
    return ""


def validate(url):
    if not url:
        raise ValueError("Missing snapshot URL")
    if not re.fullmatch(f"[{URL_CHAR}]+", url):
        raise ValueError("Illegal character in snapshot URL")
    if re.search(r"%(?![0-9a-fA-F]{2})", url):
        raise ValueError("Invalid percent escape in snapshot URL")
    try:
        parts = urlsplit(url)
    except ValueError:
        raise ValueError("Invalid host in snapshot URL") from None
    if parts.scheme not in ("http", "https"):
        raise ValueError("Snapshot URL scheme must be HTTP or HTTPS")
    if not parts.hostname:
        raise ValueError("Missing host in snapshot URL")
    credentials, _, host = parts.netloc.rpartition("@")
    if "@" in credentials:
        raise ValueError("Unescaped @ in snapshot URL credentials")
    if not re.fullmatch(r"(?:\[[0-9a-fA-F:.%\w-]+\]|[A-Za-z0-9._~-]+)(?::[0-9]+)?", host):
        raise ValueError("Invalid host or port in snapshot URL")
    if parts.port == 0:
        raise ValueError("Invalid port in snapshot URL")
    return parts


def parse(payload, when):
    from .state import EASTERN

    value = payload.decode("utf-8", errors="replace")
    fields = re.split("[, ]", value, maxsplit=1)
    url = fields[0] if len(fields) == 2 else re.sub(f"[^{URL_CHAR}]+$", "", value)
    validate(url)
    caption = fields[1].strip() if len(fields) == 2 else ""
    if not caption:
        return url, when.astimezone(EASTERN).strftime("%m-%d %H:%M %Z")
    caption = re.sub(r"(?<!\w)\d{4}-(?=\d{1,2}-\d{1,2}(?!\d))", "", caption, count=1)
    caption = re.sub(r"(?<![\d:])(\d{1,2}:[0-5]\d):[0-5]\d(?:[.,]\d+)?(?![\d:])", r"\1", caption, count=1)
    return url, caption


def get(url, limit, *, insecure=False):
    context = None
    if insecure:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    for _ in range(11):
        parts = validate(url)
        if parts.scheme == "https":
            conn = http.client.HTTPSConnection(parts.hostname, parts.port, timeout=DEADLINE, context=context)
        else:
            conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=DEADLINE)
        try:
            target = parts.path or "/"
            if parts.query:
                target += "?" + parts.query
            headers = {"Accept": "image/*"}
            if parts.username is not None:
                credentials = unquote_to_bytes(parts.username) + b":" + unquote_to_bytes(parts.password or "")
                headers["Authorization"] = "Basic " + b64encode(credentials).decode("ascii")
            conn.request("GET", target, headers=headers)
            try:
                response = conn.getresponse()
            except http.client.RemoteDisconnected:
                raise
            except (http.client.BadStatusLine, http.client.UnknownProtocol):
                # A broken camera may echo the request target, including a signed query.
                raise ValueError("Invalid HTTP response status line") from None
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader("Location")
                if not location or not re.fullmatch(f"[{URL_CHAR}]+", location):
                    raise ValueError("Invalid snapshot redirect location")
                try:
                    scheme = urlsplit(location).scheme
                except ValueError:
                    raise ValueError("Invalid host in snapshot redirect location") from None
                if scheme:
                    validate(location)
                elif location.startswith("//"):
                    validate(parts.scheme + ":" + location)
                url = urljoin(url, location)
                continue
            if not 200 <= response.status < 300:
                reason = http.client.responses.get(response.status, "unsuccessful response")
                raise ValueError(f"HTTP {response.status} {reason}")
            length = response.getheader("Content-Length")
            if length is not None:
                if not re.fullmatch(r"[0-9]+", length):
                    raise ValueError("Invalid Content-Length")
                if int(length) > limit:
                    raise ValueError(f"Content-Length exceeds {limit} bytes")
            body = bytearray()
            while chunk := response.read(min(65536, limit + 1 - len(body))):
                body.extend(chunk)
                if len(body) > limit:
                    raise ValueError(f"Snapshot body exceeds {limit} bytes")
            if length is not None and len(body) != int(length):
                raise ValueError("Incomplete snapshot body")
            return body
        finally:
            conn.close()
    raise ValueError("Too many snapshot redirects")


def download(url, limit, *, insecure=False):
    # Socket timeouts reset on progress and do not cover DNS. Kill and reap
    # the network process even when libc or a trickling server never returns.
    deadline = time.monotonic() + DEADLINE
    command = [sys.executable, "-B", str(Path(__file__).resolve()), str(limit)]
    if insecure:
        command.append("--insecure")
    with subprocess.Popen(command,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        try:
            data, error = process.communicate(url.encode("ascii"), timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise TimeoutError("Snapshot HTTP request exceeded 8 seconds") from None
        if process.returncode:
            raise ValueError(error.decode("utf-8", errors="replace").strip())
    return data


def decode_image(data):
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data)) as image:
                if image.width * image.height > MAX_SNAPSHOT_PIXELS:
                    raise ValueError(f"{image.width}x{image.height} exceeds the {MAX_SNAPSHOT_PIXELS:,}-pixel limit")
                image.verify()
        with Image.open(BytesIO(data)) as image:
            photo = ImageOps.exif_transpose(image)
            if "A" in photo.getbands() or "transparency" in photo.info:
                rgba = photo.convert("RGBA")
                photo = Image.new("RGB", rgba.size, "black")
                photo.paste(rgba, mask=rgba.getchannel("A"))
            if photo.mode != "RGB":
                photo = photo.convert("RGB")
            return photo
    except UnidentifiedImageError:
        raise ValueError("Invalid snapshot image: unrecognized image format") from None
    except (OSError, ValueError, SyntaxError) as error:
        raise ValueError(f"Invalid snapshot image: {error}") from error


def load_snapshot(payload, when, limit, source="Snapshot", *, insecure=False):
    # The HTTP subprocess runs this file directly. Only the kiosk configures logging.
    from .logs import SNAPSHOT_LOG

    failure = "is unparsable"
    try:
        url, caption = parse(payload, when)
        failure = "parsed, fetch failed"
        data = download(url, limit, insecure=insecure)
        SNAPSHOT_LOG.info("%s parsed and fetched %d bytes", source, len(data))
        failure = "was fetched but cannot be displayed"
        return decode_image(data), caption
    except Exception as error:
        SNAPSHOT_LOG.warning("%s %s (%s)", source, failure, str(error) or type(error).__name__)
        raise


if __name__ == "__main__":
    try:
        sys.stdout.buffer.write(get(sys.stdin.buffer.read().decode("ascii"), int(sys.argv[1]),
                                    insecure=sys.argv[2:] == ["--insecure"]))
    except Exception as error:
        sys.stderr.buffer.write(f"{type(error).__name__}: {error}".encode("utf-8", errors="replace"))
        sys.exit(1)
