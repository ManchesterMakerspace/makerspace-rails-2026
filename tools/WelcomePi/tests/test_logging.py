from contextlib import redirect_stderr
from io import BytesIO, StringIO
import json
import logging
from pathlib import Path
import socket
import ssl
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch
from urllib.error import HTTPError
from urllib.response import addinfourl

import paho.mqtt.client as mqtt
from pymongo import MongoClient
from pymongo.errors import NetworkTimeout, OperationFailure, ServerSelectionTimeoutError
from pymongo.monitoring import CommandFailedEvent

from welcomepi.config import Settings
from welcomepi.inputs import listen_mqtt, start_mqtt, subscriptions
from welcomepi.ledger import Avatar, fetch_avatar
from welcomepi.logs import HDMI_CABLE_LOG, MongoFailures, driver_detail, kiosk_logging
from welcomepi.occupancy import Artwork, DEFAULT_SVG, Occupancy


def settings(**extra):
    return Settings.load({"MLAB_URI": "mongodb://app:p%40ss@db.example/test",
                          "LEDGER_URI": "mongodb://localhost/ledger", "MQTT_HOST": "localhost",
                          "MQTT_TLS": "false", **extra})


class LocationSettings(unittest.TestCase):
    def test_location_welcome_defaults_and_patterns(self):
        self.assertTrue(settings().welcomes_location("blank:"))
        self.assertFalse(settings(WELCOMEPI_LOCATION_PATTERNS="[]").welcomes_location("Main door"))
        config = settings(WELCOMEPI_LOCATION_PATTERNS='["^main door$", "lobby", "^blank:$"]')
        for place in ("MAIN DOOR", "North Lobby Reader", "blank:"):
            self.assertTrue(config.welcomes_location(place))
        self.assertFalse(config.welcomes_location("main doors"))
        self.assertFalse(config.welcomes_location("workshop"))

    def test_malformed_location_patterns_are_configuration_errors(self):
        for value in ("", "not JSON", '"literal"', "null", "[1]", '["("]'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "WELCOMEPI_LOCATION_PATTERNS"):
                settings(WELCOMEPI_LOCATION_PATTERNS=value)


class SyslogTests(unittest.TestCase):
    def test_iotplotter_key_is_private_in_settings_and_both_log_destinations(self):
        config = settings(IOTPLOTTER_API_KEY="  private-key  ", WELCOMEPI_SYSLOG_HOST="192.0.2.1",
                          WELCOMEPI_SYSLOG_PORT="514")
        self.assertNotIn("private-key", repr(config))
        output = StringIO()
        with patch("welcomepi.logs.SysLogHandler") as syslog, redirect_stderr(output), kiosk_logging(config):
            logging.getLogger("welcomepi.config").warning("credential private-key")
            formatter = syslog.return_value.setFormatter.call_args.args[0]
        self.assertIn("credential [redacted]", output.getvalue())
        lines = [formatter.format(c.args[0]) for c in syslog.return_value.handle.call_args_list]
        self.assertIn("credential [redacted]", "\n".join(lines))
        self.assertNotIn("private-key", output.getvalue() + str(lines))

    def test_rails_header_values_are_redacted_from_logs(self):
        config = settings(WELCOMEPI_RAILS_HTTP_HEADERS="X-Access-Secret:client-secret,X-Id:client-id")
        output = StringIO()
        with patch("welcomepi.logs.LOCAL_SYSLOG", Mock(is_socket=lambda: False)), redirect_stderr(output), \
                kiosk_logging(config):
            logging.getLogger("welcomepi").warning("client-secret and client-id")
        self.assertIn("[redacted] and [redacted]", output.getvalue())
        self.assertNotIn("client-secret", output.getvalue())

    def test_false_insecure_values_reach_each_log_destination_once_at_startup(self):
        for destination in ("local syslog", "remote syslog", "stderr"):
            remote = {"WELCOMEPI_SYSLOG_HOST": "192.0.2.1", "WELCOMEPI_SYSLOG_PORT": "514"}
            for broker, camera in [(None, None), ("  nO  ", ""), ("0", "TrUe"), ("1", "off\nline"), ("YeS", "1")]:
                with self.subTest(destination=destination, broker=broker, camera=camera):
                    values = {"MQTT_INSECURE": broker, "SNAPSHOT_INSECURE": camera}
                    options = {name: value for name, value in values.items() if value is not None}
                    config = settings(**options, **(remote if destination == "remote syslog" else {}))
                    expected = [f"{name}={repr(value) if value is not None else '<unset>'} interpreted as false"
                                for name, value in values.items() if value not in ("1", "TrUe", "YeS")]
                    stderr = StringIO()
                    with redirect_stderr(stderr), patch("welcomepi.logs.LOCAL_SYSLOG") as local, \
                            patch("welcomepi.logs.SysLogHandler") as syslog:
                        local.is_socket.return_value = destination == "local syslog"
                        with kiosk_logging(config):
                            pass
                    lines = [line.split("INFO ", 1)[1] for line in stderr.getvalue().splitlines()
                             if " interpreted as false" in line]
                    self.assertEqual(lines, expected)
                    if destination == "stderr":
                        syslog.assert_not_called()
                    else:
                        records = [c.args[0].getMessage() for c in syslog.return_value.handle.call_args_list
                                   if c.args[0].name == "welcomepi.config"]
                        self.assertEqual(records, expected)

    def test_custom_avatar_errors_reach_syslog_and_stderr_without_private_urls(self):
        remote = settings(WELCOMEPI_SYSLOG_HOST="192.0.2.1", WELCOMEPI_SYSLOG_PORT="514")
        ref = Avatar("F123", "r1")
        url = "https://files.slack.com/private?signature=test-private-signature"
        metadata = json.dumps({"ok": True, "file": {"id": "F123", "mimetype": "image/jpeg",
                                                    "url_private_download": url}}).encode()
        for destination, config in (("local", settings()), ("remote", remote), ("stderr", settings())):
            stderr = StringIO()
            with self.subTest(destination=destination), redirect_stderr(stderr), \
                    patch("welcomepi.logs.LOCAL_SYSLOG") as local, patch("welcomepi.logs.SysLogHandler") as syslog, \
                    patch("welcomepi.ledger.build_opener") as opener:
                local.is_socket.return_value = destination == "local"
                opener.return_value.open.side_effect = [BytesIO(b'{"ok":false,"error":"missing_scope"}'),
                    BytesIO(metadata), HTTPError(url, 403, url, {}, None), BytesIO(metadata),
                    addinfourl(BytesIO(b"invalid"), {}, url)]
                with kiosk_logging(config):
                    for token in ("", "test-bearer-token", "test-bearer-token", "test-bearer-token"):
                        self.assertIsNone(fetch_avatar(token, ref))
                messages = stderr.getvalue()
                for reason in ("WELCOMEPI_SLACK_TOKEN is unset", "missing_scope", "HTTP 403", "image decoding"):
                    self.assertEqual(messages.count(reason), 1)
                self.assertEqual(messages.count("ERROR Custom Ledger avatar F123"), 4)
                if destination != "stderr":
                    records = [c.args[0].getMessage() for c in syslog.return_value.handle.call_args_list
                               if c.args[0].name == "welcomepi.ledger.avatar"]
                    self.assertEqual([line.split("ERROR ", 1)[1] for line in messages.splitlines()
                                      if "ERROR Custom Ledger avatar" in line], records)
                self.assertNotIn("test-private-signature", messages)
                self.assertNotIn("test-bearer-token", messages)

    def test_slack_html_status_and_complete_body_reach_stderr_and_configured_syslog(self):
        file_id = "F123"
        token = "test-bearer-token"
        url = "https://files.slack.com/private?signature=test-private-signature"
        metadata = json.dumps({"ok": True, "file": {"id": file_id, "mimetype": "image/jpeg",
                                                     "url_private_download": url}}).encode()
        escaped_url = url.replace("/", r"\/")
        source = f'<html>\r\n<p>Accès refusé</p><a href="{url}">Help</a><script>file="{escaped_url}"</script>'
        source += "x" * 980 + token + "</html>"
        headers = {"Content-Type": "text/html; charset=iso-8859-1", "Set-Cookie": "test-session-cookie"}
        expected = source.replace(url, "[private Slack URL]").replace(escaped_url, "[private Slack URL]").replace(token, "[redacted]")
        for destination in ("local", "remote", "stderr"):
            options = {"WELCOMEPI_SYSLOG_HOST": "192.0.2.1", "WELCOMEPI_SYSLOG_PORT": "514"} if destination == "remote" else {}
            with self.subTest(destination=destination), redirect_stderr(StringIO()) as stderr, \
                    patch("welcomepi.logs.LOCAL_SYSLOG") as local, patch("welcomepi.logs.SysLogHandler") as syslog, \
                    patch("welcomepi.ledger.build_opener") as build:
                local.is_socket.return_value = destination == "local"
                body = source.encode("iso-8859-1")
                build.return_value.open.side_effect = [BytesIO(metadata), addinfourl(BytesIO(body), headers, url, 200),
                                                       BytesIO(metadata), HTTPError(url, 403, "Forbidden", headers, BytesIO(body))]
                with kiosk_logging(settings(WELCOMEPI_SLACK_TOKEN=token, **options)):
                    for _ in range(2):
                        self.assertIsNone(fetch_avatar(token, Avatar(file_id, "r1")))
                lines = [line.split("ERROR ", 1)[1] for line in stderr.getvalue().splitlines() if "), body " in line]
                for code in (200, 403):
                    prefix = f"Custom Ledger avatar {file_id}: Slack returned HTML (HTTP {code}), body "
                    parts = [line.removeprefix(prefix) for line in lines if line.startswith(prefix)]
                    self.assertGreater(len(parts), 1)
                    for index, part in enumerate(parts, 1):
                        self.assertTrue(part.startswith(f"{index}/{len(parts)}: "))
                    self.assertEqual(json.loads("".join(part.split(": ", 1)[1] for part in parts)), expected)
                if destination == "stderr":
                    syslog.assert_not_called()
                else:
                    records = [c.args[0].getMessage() for c in syslog.return_value.handle.call_args_list]
                    self.assertEqual([message for message in records if "), body " in message], lines)
                self.assertNotIn("test-session-cookie", stderr.getvalue())

    def test_hdmi_cable_events_reach_stderr_once_with_every_log_destination(self):
        remote = settings(WELCOMEPI_SYSLOG_HOST="192.0.2.1", WELCOMEPI_SYSLOG_PORT="514")
        for destination, config in (("local syslog", settings()), ("remote syslog", remote), ("stderr", settings())):
            stderr = StringIO()
            with self.subTest(destination=destination), redirect_stderr(stderr), \
                    patch("welcomepi.logs.LOCAL_SYSLOG") as local, \
                    patch("welcomepi.logs.SysLogHandler") as syslog:
                local.is_socket.return_value = destination == "local syslog"
                with kiosk_logging(config):
                    HDMI_CABLE_LOG.warning("HDMI1 cable disconnected")
                    HDMI_CABLE_LOG.info("HDMI1 cable reconnected")
                    logging.getLogger("welcomepi.inputs").info("member scan")
                lines = stderr.getvalue().splitlines()
                self.assertEqual(sum("WARNING HDMI1 cable disconnected" in line for line in lines), 1)
                self.assertEqual(sum("INFO HDMI1 cable reconnected" in line for line in lines), 1)
                if destination == "stderr":
                    syslog.assert_not_called()
                else:
                    self.assertNotIn("member scan", stderr.getvalue())
                    records = [call.args[0] for call in syslog.return_value.handle.call_args_list
                               if call.args[0].name != "welcomepi.config"]
                    self.assertEqual([r.getMessage() for r in records],
                                     ["HDMI1 cable disconnected", "HDMI1 cable reconnected", "member scan"])

    def test_configuration_defaults_ipv6_and_invalid_pairs(self):
        self.assertIsNone(settings().syslog_server)
        self.assertEqual(settings().i2c_addresses, (0x24,))
        self.assertEqual(settings(WELCOMEPI_SYSLOG_HOST="::1", WELCOMEPI_SYSLOG_PORT="1514").syslog_server,
                         ("::1", 1514))
        for extra in ({"WELCOMEPI_SYSLOG_HOST": "192.0.2.1"}, {"WELCOMEPI_SYSLOG_PORT": "514"},
                      {"WELCOMEPI_SYSLOG_HOST": "host.invalid", "WELCOMEPI_SYSLOG_PORT": "514"},
                      {"WELCOMEPI_SYSLOG_HOST": "192.0.2.1", "WELCOMEPI_SYSLOG_PORT": "65536"},
                      {"WELCOMEPI_I2C_ADDRESSES": "0x80"}, {"WELCOMEPI_I2C_BUS": "/dev/mem"}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                settings(**extra)

    def test_default_uses_local_syslog(self):
        sink = Mock(level=logging.NOTSET)
        with patch("welcomepi.logs.Path.is_socket", return_value=True), \
                patch("welcomepi.logs.SysLogHandler", return_value=sink) as handler:
            with kiosk_logging(settings()):
                logging.getLogger("welcomepi").info("local only")
        self.assertEqual(Path(handler.call_args.kwargs["address"]), Path("/dev/log"))
        self.assertEqual(sink.handle.call_args.args[0].getMessage(), "local only")

    @unittest.skipIf(sys.platform == "win32", "Unix syslog socket on the Linux host")
    def test_local_unix_socket_receives_tag_and_priority(self):
        with TemporaryDirectory() as directory, socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as collector:
            path = Path(directory) / "dev-log"
            collector.bind(str(path))
            collector.settimeout(2)
            with patch("welcomepi.logs.LOCAL_SYSLOG", path), kiosk_logging(settings()):
                logging.getLogger("welcomepi").warning("No PN532 found")
            self.assertIn(b"MQTT_INSECURE=<unset> interpreted as false", collector.recv(4096))
            self.assertIn(b"SNAPSHOT_INSECURE=<unset> interpreted as false", collector.recv(4096))
            self.assertRegex(collector.recv(4096), rb"^<28>welcomepi\[\d+\]: WARNING No PN532 found")

    def test_real_udp_delivers_syslog_priorities_and_redacts_without_local_copy(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
            server.bind(("127.0.0.1", 0))
            server.settimeout(2)
            config = settings(WELCOMEPI_SYSLOG_HOST="127.0.0.1", WELCOMEPI_SYSLOG_PORT=str(server.getsockname()[1]),
                              MQTT_PASSWORD="mqtt-private", WELCOMEPI_SLACK_TOKEN="slack-private",
                              MQTT_INSECURE=" no ", SNAPSHOT_INSECURE="0")
            stderr = StringIO()
            with redirect_stderr(stderr), kiosk_logging(config):
                log = logging.getLogger("welcomepi.test")
                log.info("[udp-test] Card scan at MQTT checkins/insert (Door A), member Test Member")
                log.warning("[udp-test] No valid member found at local PN532 UART")
                log.error("[udp-test] MongoDB timeout\n%s p@ss mqtt-private slack-private",
                          config.mlab_uri + "?authMechanism=x")
                logging.getLogger("welcomepi.inputs.checkin").debug("[udp-test] Received MQTT check-in")
            # PyMongo can finish a heartbeat asynchronously after its test client closes.
            messages, false_settings = [], []
            while len(messages) < 4:
                packet = server.recv(9000).decode()
                if "[udp-test]" in packet:
                    messages.append(packet)
                elif " interpreted as false" in packet:
                    self.assertTrue(packet.startswith("<30>"), packet)
                    false_settings.append(packet.split("INFO ", 1)[1])
        self.assertEqual(false_settings, ["MQTT_INSECURE=' no ' interpreted as false",
                                          "SNAPSHOT_INSECURE='0' interpreted as false"])
        for notice in false_settings:
            self.assertEqual(stderr.getvalue().count(notice), 1)
        # Apply the same isolation to stderr as to the UDP packets above.
        self.assertNotIn("[udp-test]", stderr.getvalue())
        for line, prefix in zip(messages, ("<30>", "<28>", "<27>", "<31>")):
            self.assertTrue(line.startswith(prefix), line)
            self.assertIn("welcomepi[", line)
        self.assertIn("Door A), member Test Member", messages[0])
        self.assertIn("No valid member found", messages[1])
        self.assertIn("MongoDB timeout", messages[2])
        for value in ("p@ss", "p%40ss", "mqtt-private", "slack-private", "Mechanism", "\n"):
            self.assertNotIn(value, messages[2])

    def test_mongo_retries_heartbeat_and_server_error_without_full_reply(self):
        listener = MongoFailures()
        command = Mock(spec=CommandFailedEvent, command_name="find", connection_id=("db", 27017),
                       failure={"code": 50, "errmsg": "operation exceeded time limit", "query": "private"})
        with self.assertLogs("welcomepi.logs", level="ERROR") as log:
            listener.failed(command)
            listener.failed(SimpleNamespace(connection_id=("db", 27017), reply=NetworkTimeout("read timed out")))
        self.assertIn("operation exceeded time limit (code 50)", log.output[0])
        self.assertIn("heartbeat", log.output[1])
        self.assertIn("NetworkTimeout: read timed out", log.output[1])
        error = OperationFailure("failure", 50, command.failure)
        self.assertIn("operation exceeded time limit", driver_detail(error))
        self.assertNotIn("private", str(log.output) + driver_detail(error))

    def test_real_pymongo_reports_unavailable_loopback_in_heartbeat(self):
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
            with self.assertLogs("welcomepi.logs", level="ERROR") as log, \
                    MongoClient("127.0.0.1", port, connect=False, serverSelectionTimeoutMS=200,
                                connectTimeoutMS=200, event_listeners=[MongoFailures()]) as client:
                with self.assertRaises(ServerSelectionTimeoutError):
                    client.test.members.find_one()
        self.assertIn("MongoDB heartbeat failed", str(log.output))
        self.assertIn(str(port), str(log.output))


class MqttErrors(unittest.TestCase):
    def setUp(self):
        self.factory = self.enterContext(patch("welcomepi.inputs.mqtt.Client"))
        self.client = self.factory.return_value
        self.client.loop_start.return_value = None  # Bookworm Paho 1.6.1
        self.client.subscribe.return_value = (0, 7)
        self.timer = self.enterContext(patch("welcomepi.inputs.Timer"))
        self.emit = Mock()
        start_mqtt(settings(), self.emit)
        self.topics = subscriptions(settings())

    def test_mqtt_subscription_and_floorplan_failures_reach_the_requested_destinations(self):
        for destination in ("local syslog", "remote syslog", "stderr fallback"):
            remote = {"WELCOMEPI_SYSLOG_HOST": "192.0.2.1", "WELCOMEPI_SYSLOG_PORT": "514"}
            config = settings(FLOORPLAN_TOPICS="lab,lab/+/motion", SNAPSHOT_TOPIC="camera",
                              **(remote if destination == "remote syslog" else {}))
            state = Occupancy()
            state.install(SimpleNamespace(tiles=[SimpleNamespace(names=("metal", "weld"))]))

            def handle(kind, *args):
                if kind == "floorplan":
                    state.receive(*args)

            stderr = StringIO()
            with self.subTest(destination=destination), redirect_stderr(stderr), \
                    patch("welcomepi.logs.LOCAL_SYSLOG") as local, patch("welcomepi.logs.SysLogHandler") as syslog:
                local.is_socket.return_value = destination == "local syslog"
                with kiosk_logging(config):
                    with TemporaryDirectory() as folder:
                        missing = Path(folder, "absent.svg")
                        Artwork.load(missing)
                    client = start_mqtt(config, handle)
                    client.on_connect(client, None, {}, 0)
                    denied = ("/lab/#", "tools/update", "/camera/#", "checkins/insert")
                    grants = [128 if t in denied else 2 for t, _ in subscriptions(config)]
                    client.on_subscribe(client, None, 7, grants)
                    for topic, payload in (("lab/WELD/motion", b"lime"), ("lab/unknown", b"100"),
                                           ("/lab/WELD/motion", b"\xff\nbad"), ("other/unknown", b"unrelated")):
                        client.on_message(client, None, SimpleNamespace(topic=topic, payload=payload, retain=False))

                lines = stderr.getvalue().splitlines()
                artwork_error = f"Floorplan SVG missing: {missing}. Falling back to {DEFAULT_SVG}"
                self.assertEqual(sum("ERROR " + artwork_error in line for line in lines), 1)
                failures = [f"MQTT subscription failed for {t!r}: subscription refused (128)" for t in denied]
                for failure in failures:
                    self.assertEqual(sum(failure in line for line in lines), 1)
                self.assertEqual(sum("no matching shop name or alias" in line and
                                     "topic='lab/unknown' payload=b'100'" in line for line in lines), 1)
                self.assertEqual(sum("unparsable payload" in line and
                                     r"topic='/lab/WELD/motion' payload=b'\xff\nbad'" in line for line in lines), 1)
                self.assertNotIn("unrelated", stderr.getvalue())
                self.assertNotIn("lime", stderr.getvalue())
                self.assertEqual((state.lamps["metal"].color, state.lamps["metal"].opacity), ("lime", 100))
                if destination == "stderr fallback":
                    syslog.assert_not_called()
                else:
                    records = [call.args[0].getMessage() for call in syslog.return_value.handle.call_args_list]
                    self.assertEqual(records.count(artwork_error), 1)
                    for failure in failures:
                        self.assertEqual(records.count(failure), 1)
                    self.assertFalse(any("payload=" in record for record in records))

    def test_short_suback_identifies_refused_and_missing_floorplan_filters(self):
        self.client.on_connect(self.client, None, {}, 0)
        grants = [128 if topic == "floorplan/#" else 2 for topic, _ in self.topics[:-1]]
        with self.assertLogs("welcomepi.inputs.subscription", "ERROR") as log:
            self.client.on_subscribe(self.client, None, 7, grants)
        self.assertIn("'floorplan/#': subscription refused", log.output[0])
        self.assertIn("'/floorplan/#': missing grant", log.output[1])
        self.emit.assert_called_once_with("disconnected", ("floorplan/#", "/floorplan/#"))

    def test_surplus_acknowledgment_entries_leave_the_batch_unconfirmed(self):
        self.client.on_connect(self.client, None, {}, 0)
        grants = [2] * (len(self.topics) + 1)
        with self.assertLogs("welcomepi.inputs.subscription", "ERROR") as log:
            self.client.on_subscribe(self.client, None, 7, grants)
        self.assertIn(f"received {len(grants)} grants for {len(self.topics)} filters", log.output[0])
        self.emit.assert_called_once_with("disconnected", tuple(topic for topic, _ in self.topics))

    def test_connack_subscription_rejection_and_keepalive_driver_reasons(self):
        with self.assertLogs("welcomepi.inputs", level="ERROR") as log:
            self.client.on_connect(self.client, None, {}, 5)
            self.client.on_connect(self.client, None, {}, 0)
            self.client.on_subscribe(self.client, None, 7, [128] + [2] * (len(self.topics) - 1))
            self.client.on_disconnect(self.client, None, mqtt.MQTT_ERR_KEEPALIVE)
            self.client.on_log(self.client, None, mqtt.MQTT_LOG_ERR, "detailed Paho error")
        self.assertIn(mqtt.connack_string(5), log.output[0])
        self.assertIn("checkins/insert", log.output[1])
        self.assertIn("128", log.output[1])
        self.assertIn(mqtt.error_string(mqtt.MQTT_ERR_KEEPALIVE), log.output[2])
        self.assertIn("detailed Paho error", log.output[3])
        self.assertEqual(self.emit.call_count, 3)

    def test_information_acl_refusal_preserves_door_and_directory_subscriptions(self):
        topic = "volunteer_tasks/update"
        denied = Mock(value=135, is_failure=True)
        denied.__str__ = lambda _: "Not authorized"
        grants = [denied if name == topic else 2 for name, _ in self.topics]
        self.client.on_connect(self.client, None, {}, 0)
        with self.assertLogs("welcomepi.inputs", level="ERROR") as logs:
            self.client.on_subscribe(self.client, None, 7, grants, SimpleNamespace(ReasonString="ACL denied"))
        self.assertIn(topic, logs.output[0])
        self.assertIn("Not authorized (135) — ACL denied", logs.output[0])
        self.emit.assert_called_once_with("subscribed", (topic,))

    def test_tls_uses_configured_ca_or_system_trust(self):
        path = "/etc/welcomepi/broker-ca.pem"
        for config, expected in (({}, None), ({"MQTT_CAFILE": ""}, None), ({"MQTT_CAFILE": path}, path)):
            with self.subTest(config=config):
                self.client.tls_set.reset_mock()
                start_mqtt(settings(MQTT_TLS="true", **config), self.emit)
                self.client.tls_set.assert_called_once_with(ca_certs=expected)
        self.client.tls_insecure_set.assert_not_called()
        self.client.reset_mock()
        start_mqtt(settings(MQTT_TLS="true", MQTT_INSECURE="yEs", MQTT_CAFILE=path), self.emit)
        self.client.assert_has_calls([call.tls_set(cert_reqs=ssl.CERT_NONE), call.tls_insecure_set(True),
                                      call.reconnect_delay_set(min_delay=1, max_delay=30),
                                      call.connect_async("localhost", 8883, keepalive=30)])
        self.client.reset_mock()
        start_mqtt(settings(MQTT_TLS="false", MQTT_INSECURE="true", MQTT_CAFILE=path), self.emit)
        self.client.tls_set.assert_not_called()
        self.client.tls_insecure_set.assert_not_called()

    def test_only_1_yes_or_true_enable_each_insecure_setting(self):
        self.assertFalse(settings().mqtt_insecure)
        self.assertFalse(settings().snapshot_insecure)
        for value in ("1", " yes ", "YES", "True", "true", "0", "false", "no", "on", "typo", "2", "", " "):
            expected = value in ("1", " yes ", "YES", "True", "true")
            for name in ("MQTT_INSECURE", "SNAPSHOT_INSECURE"):
                with self.subTest(name=name, value=value):
                    config = settings(**{name: value})
                    self.assertEqual(config.mqtt_insecure, expected and name == "MQTT_INSECURE")
                    self.assertEqual(config.snapshot_insecure, expected and name == "SNAPSHOT_INSECURE")
        with self.assertRaisesRegex(ValueError, "MQTT_TLS"):
            settings(MQTT_TLS="unknown")

    def test_v2_disconnect_preserves_broker_reason(self):
        reason = Mock(value=135, is_failure=True)
        reason.__str__ = lambda _: "Not authorized"
        with self.assertLogs("welcomepi.inputs", level="ERROR") as log:
            self.client.on_disconnect(self.client, None, object(), reason, SimpleNamespace(ReasonString="ACL denied"))
        self.assertIn("Not authorized (135) — ACL denied", log.output[0])

    def test_suback_timeout_retries_and_ignores_late_ack(self):
        self.client.subscribe.side_effect = [(0, 7), (0, 8)]
        self.client.on_connect(self.client, None, {}, 0)
        timeout = self.timer.call_args.args[1]
        with self.assertLogs("welcomepi.inputs", level="ERROR") as log:
            timeout()
        self.assertIn("ACK timed out", log.output[0])
        self.assertIn("requested filters: checkins/insert", log.output[0])
        self.emit.assert_called_once_with("subscription_pending", tuple(t for t, _ in self.topics))
        self.emit.reset_mock()
        self.client.on_subscribe(self.client, None, 7, [2] * len(self.topics))
        self.emit.assert_not_called()
        self.client.on_subscribe(self.client, None, 8, [2] * len(self.topics))
        self.emit.assert_called_once_with("subscribed")

    def test_mqtt_startup_backs_off_until_success_and_waits_are_interruptible(self):
        stop = Mock()
        stop.is_set.return_value = False
        delays = [5, 10, 20, 40, 80, 160, 300, 300]
        with patch("welcomepi.inputs.start_mqtt", side_effect=[OSError()] * len(delays) + [self.client]):
            listen_mqtt(settings(), self.emit, stop)
        self.assertEqual(stop.wait.call_args_list, [call(delay) for delay in delays] + [call()])
        self.client.disconnect.assert_called_once()
        self.client.loop_stop.assert_called_once()
        stop = Event()
        with patch("welcomepi.inputs.start_mqtt", side_effect=RuntimeError()) as start, \
                patch.object(stop, "wait", side_effect=lambda delay: stop.set()):
            listen_mqtt(settings(), self.emit, stop)
        start.assert_called_once()

    def test_failed_submit_and_startup_report_driver_detail(self):
        self.client.subscribe.return_value = mqtt.MQTT_ERR_NO_CONN, None
        with self.assertLogs("welcomepi.inputs", level="ERROR") as log:
            self.client.on_connect(self.client, None, {}, 0)
            self.client.tls_set.side_effect = OSError("certificate verify failed")
            with self.assertRaises(OSError):
                start_mqtt(settings(MQTT_TLS="true"), self.emit)
        self.assertIn(mqtt.error_string(mqtt.MQTT_ERR_NO_CONN), log.output[0])
        self.assertIn("requested filters: checkins/insert", log.output[0])
        self.assertIn("certificate verify failed", log.output[1])

    def test_subscribe_exception_reports_attempted_filters(self):
        self.client.subscribe.side_effect = ValueError("Invalid subscription filter")
        with self.assertLogs("welcomepi.inputs.subscription", "ERROR") as log:
            self.client.on_connect(self.client, None, {}, 0)
        self.assertIn("Invalid subscription filter", log.output[0])
        self.assertIn("floorplan/#, /floorplan/#", log.output[0])
        self.emit.assert_called_once_with("disconnected", tuple(t for t, _ in self.topics))


class MqttSocketError(unittest.TestCase):
    def test_real_paho_reports_socket_refusal(self):
        signaled = Event()
        class Capture(logging.Handler):
            def emit(self, record):
                self.message = record.getMessage()
                signaled.set()
        handler = Capture(logging.ERROR)
        logger = logging.getLogger("welcomepi.inputs")
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))  # Reserved, with no listening broker.
            config = settings(MQTT_HOST="127.0.0.1", MQTT_PORT=str(reserved.getsockname()[1]))
            client = start_mqtt(config, Mock())
            try:
                self.assertTrue(signaled.wait(6))
                self.assertIn("ConnectionRefusedError", handler.message)
                self.assertIn("127.0.0.1", handler.message)
            finally:
                client.disconnect()
                client.loop_stop()
