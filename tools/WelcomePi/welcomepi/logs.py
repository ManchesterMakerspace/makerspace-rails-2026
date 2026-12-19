"""Kiosk syslog delivery. Only the listener thread writes to the logging socket."""
from contextlib import contextmanager
import logging
from logging.handlers import QueueHandler, QueueListener, SysLogHandler
from pathlib import Path
from queue import SimpleQueue
import re
import socket
from urllib.parse import unquote_plus

from pymongo import errors, monitoring
from pymongo.errors import OperationFailure


LOCAL_SYSLOG = Path("/dev/log")
CONFIG_LOG = logging.getLogger("welcomepi.config")
HDMI_CABLE_LOG = logging.getLogger("welcomepi.display.cable")
MQTT_SUBSCRIPTION_LOG = logging.getLogger("welcomepi.inputs.subscription")
AVATAR_LOG = logging.getLogger("welcomepi.ledger.avatar")
FLOORPLAN_MESSAGE_LOG = logging.getLogger("welcomepi.occupancy.message")
FLOORPLAN_ART_LOG = logging.getLogger("welcomepi.occupancy.artwork")
SNAPSHOT_LOG = logging.getLogger("welcomepi.snapshot")
FEED_LOG = logging.getLogger("welcomepi.feeds")
NDEF_LOG = logging.getLogger("welcomepi.reader.ndef")


def driver_detail(error):
    if isinstance(error, OperationFailure) and error.details and error.details.get("errmsg"):
        # The full reply may contain the original command and private documents.
        return f"{type(error).__name__}: {driver_detail(error.details)}"
    if isinstance(error, dict):
        reason = error.get("errmsg") or error.get("codeName") or "Driver supplied no error message"
        reason = re.sub(r"(?is)(to execute command)\s+\{.*", r"\1 [redacted]", str(reason))
        code = error.get("code")
        return f"{reason} (code {code})" if code is not None else str(reason)
    return f"{type(error).__name__}: {error}"


class MongoFailures(monitoring.CommandListener, monitoring.ServerHeartbeatListener):
    """Include failures that a later driver retry may hide from the caller."""

    def __init__(self):
        self.closing = False
    def started(self, event):
        pass

    def succeeded(self, event):
        pass

    def failed(self, event):
        if isinstance(event, monitoring.CommandFailedEvent):
            operation, failure = event.command_name, event.failure
        else:
            operation, failure = "heartbeat", event.reply
            # An in-flight heartbeat can report cancellation after MongoClient.close() returns.
            if self.closing and isinstance(failure, getattr(errors, "_OperationCancelled", ())):
                return
        logging.getLogger(__name__).error("MongoDB %s failed on %s: %s", operation,
                                          event.connection_id, driver_detail(failure))


class KioskFormatter(logging.Formatter):
    def __init__(self, settings):
        prefix = "%(asctime)s " + socket.gethostname() + " " if settings.syslog_server else ""
        super().__init__(prefix + "welcomepi[%(process)d]: %(levelname)s %(message)s", "%b %d %H:%M:%S")
        secrets = {settings.mqtt_password, settings.slack_token, settings.reservation_token,
                   settings.iotplotter_api_key}
        secrets.update(value for _, value in settings.rails_http_headers)
        for uri in (settings.mlab_uri, settings.ledger_uri):
            authority = uri.partition("://")[2].split("/", 1)[0]
            credentials, _, _ = authority.rpartition("@")
            password = credentials.partition(":")[2]
            secrets.update((password, unquote_plus(password)))
        self.secrets = sorted(filter(None, secrets), key=len, reverse=True)

    def format(self, record):
        message = super().format(record)
        # Strip URI userinfo and options while retaining the server, driver reason and error code.
        message = re.sub(r"(?i)((?:mongodb(?:\+srv)?|mqtts?)://)[^/\s@]+@", r"\1[redacted]@", message)
        message = re.sub(r"(?i)((?:mongodb(?:\+srv)?|mqtts?)://[^\s?]*)\?[^\s]+", r"\1?[redacted]", message)
        for secret in self.secrets:
            message = message.replace(secret, "[redacted]")
        return "".join(c if c.isprintable() else " " for c in message)


@contextmanager
def kiosk_logging(settings):
    stderr = logging.StreamHandler()
    if settings.syslog_server:
        sink = SysLogHandler(address=settings.syslog_server, socktype=socket.SOCK_DGRAM,
                             facility=SysLogHandler.LOG_DAEMON)
        sink.append_nul = False
    elif LOCAL_SYSLOG.is_socket():
        sink = SysLogHandler(address=str(LOCAL_SYSLOG), facility=SysLogHandler.LOG_DAEMON)
    else:
        sink = stderr  # Local journal/console on hosts without a syslog socket.
    formatter = KioskFormatter(settings)
    sink.setFormatter(formatter)
    queue = SimpleQueue()
    handler = QueueHandler(queue)
    stderr_loggers = (CONFIG_LOG, HDMI_CABLE_LOG, MQTT_SUBSCRIPTION_LOG, FLOORPLAN_MESSAGE_LOG, FLOORPLAN_ART_LOG,
                      SNAPSHOT_LOG, AVATAR_LOG, FEED_LOG, NDEF_LOG)
    if sink is not stderr:
        # Keep sensor, snapshot and untrusted card contents on the Pi.
        local_only = (FLOORPLAN_MESSAGE_LOG.name, SNAPSHOT_LOG.name, NDEF_LOG.name)
        handler.addFilter(lambda record: record.name not in local_only)
    listener = QueueListener(queue, sink)
    root = logging.getLogger()
    old_handlers, old_level, old_raise = root.handlers[:], root.level, logging.raiseExceptions
    libraries = [logging.getLogger(name) for name in ("nfc", "pymongo", "paho")]
    levels = [logger.level for logger in libraries]
    for logger in libraries:
        logger.setLevel(logging.WARNING)
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    checkins = logging.getLogger("welcomepi.inputs.checkin")
    old_checkin_level = checkins.level
    checkins.setLevel(logging.DEBUG)
    logging.raiseExceptions = False  # A failed remote send must not echo the record to local stderr.
    listener.start()
    if sink is not stderr:
        stderr.setFormatter(formatter)
        for logger in stderr_loggers:
            logger.addHandler(stderr)
    try:
        # Log after both sinks are ready, once per setting at kiosk or commissioning startup.
        for name, value, enabled in (("MQTT_INSECURE", settings.mqtt_insecure_value, settings.mqtt_insecure),
                                     ("SNAPSHOT_INSECURE", settings.snapshot_insecure_value, settings.snapshot_insecure)):
            if not enabled:
                CONFIG_LOG.info("%s=%s interpreted as false", name, "<unset>" if value is None else repr(value))
        yield
    finally:
        if sink is not stderr:
            for logger in stderr_loggers:
                logger.removeHandler(stderr)
            stderr.close()
        root.handlers[:] = old_handlers
        root.setLevel(old_level)
        checkins.setLevel(old_checkin_level)
        listener.stop()
        sink.close()
        handler.close()
        logging.raiseExceptions = old_raise
        for logger, level in zip(libraries, levels):
            logger.setLevel(level)
