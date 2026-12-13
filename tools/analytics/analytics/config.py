"""Service configuration and safe diagnostics."""
import logging
import logging.handlers
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")
DATA = Path(os.environ.get("ANALYTICS_DATA", "/data"))
SOCKET = os.environ.get("ANALYTICS_SOCKET", "/run/analytics/requests.sock")
_SECRETS = set()


def now():
    return datetime.now(UTC)


def secret(name):
    path = os.environ.get(name + "_FILE")
    raw = Path(path).read_text(encoding="utf-8").strip() if path else os.environ.get(name, "")
    if raw:
        _SECRETS.add(raw)
    return raw


def required(name):
    value = secret(name)
    if not value:
        raise ValueError(f"{name} is required")
    return value


def environment():
    value = os.environ.get("ANALYTICS_ENV", "sandbox")
    if value not in ("sandbox", "production"):
        raise ValueError("Invalid ANALYTICS_ENV")
    return value


def safe_text(value):
    text = str(value).replace("\n", " ").replace("\r", " ")
    for token in _SECRETS.copy():
        text = text.replace(token, "[redacted]")
    text = re.sub(r"(?i)(?:\w+(?:\+srv)?://|x(?:ox[bp]|app)-|access-(?:sandbox|production)-)\S+"
                  r"|\S+@\S+|[\w-]{28,}|\d{8,}", "[redacted]", text)
    return re.sub(r"(?i)(?:authorization|cookie|bearer|password|secret|api[_-]?key|token)\b.*",
                  "[redacted]", text)[:512]


class SafeFormatter(logging.Formatter):
    def format(self, record):
        return f"analytics {record.levelname} {safe_text(record.getMessage())}"


def setup_logging():
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.INFO)
    logging.raiseExceptions = False
    stream = logging.StreamHandler(sys.stderr)
    stream.setFormatter(SafeFormatter())
    root.addHandler(stream)
    for name in ("slack_sdk", "urllib3", "requests", "apscheduler", "weasyprint",
                 "pymongo", "paypalserversdk", "plaid", "fontTools", "httpx", "httpcore", "apimatic_core"):
        # SDK debug traces may contain headers, request bodies or search terms.
        logger = logging.getLogger(name)
        logger.propagate = False
        logger.handlers[:] = [logging.NullHandler()]
    target = os.environ.get("SYSLOG_ADDRESS", "/dev/log")
    if not target:
        return
    try:
        if not target.startswith("/"):
            host, port = target.rsplit(":", 1)
            target = (host, int(port))
        sink = logging.handlers.SysLogHandler(address=target)
        sink.setFormatter(SafeFormatter())
        root.addHandler(sink)
    except (ValueError, OSError, AttributeError):
        logging.error("Cannot connect to syslog. Check SYSLOG_ADDRESS")
