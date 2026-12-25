from collections import deque
from contextlib import ExitStack, redirect_stderr
import errno
from io import BytesIO, StringIO
import sys
import unittest
from unittest.mock import Mock, call, patch

import ndef
import nfc
from nfc.clf.device import Device

from welcomepi.config import Settings
from welcomepi import reader
from welcomepi.logs import kiosk_logging


# Public NFC Forum read keys and independent MAD fixtures (NXP AN1305 and AN10787).
MAD_KEY = bytes.fromhex("a0a1a2a3a4a5")
NDEF_KEY = bytes.fromhex("d3f7d3f7d3f7")
MAD1_SECTOR_2 = bytes.fromhex("fd 00 0000 03e1") + bytes(26)


def classic_wild_replies(uid):
    # Sector 1 is unrelated. An ordinary Text record fits in the first block of sector 2.
    return {
        b"\x60\x01" + MAD_KEY + uid: b"\x00",
        b"\x30\x01": b"\x00" + MAD1_SECTOR_2[:16],
        b"\x30\x02": b"\x00" + MAD1_SECTOR_2[16:],
        b"\x60\x08" + NDEF_KEY + uid: b"\x00",
        b"\x30\x08": b"\x00" + b"\x03\x0b\xd1\x01\x07T\x02enwild\xfe".ljust(16, b"\x00"),
    }


class ChipOnBus:
    """Emulate i2c-dev transactions, with real PN532 ACK, status, frames and checksums."""
    def __init__(self, chip_id=0x32):
        self.chip_id = chip_id
        self.replies = deque()
        self.targets = deque()
        self.commands = []
        self.tag_memory = b""
        self.classic = {}
        self.type1_rid = b""
        self.closed = False

    def fileno(self):
        return 7

    def read(self, count):
        if count == 1:
            return b"\0"  # addressed for wake-up
        return self.replies.popleft().ljust(count, b"\xff")

    def write(self, frame):
        if frame == b"\x00\x00\xff\x00\xff\x00":
            return len(frame)  # cancel, including during frontend close
        assert frame[:3] == b"\x00\x00\xff"
        if frame[3:5] == b"\xff\xff":
            assert sum(frame[5:8]) % 256 == 0
            assert int.from_bytes(frame[5:7], "big") == len(frame) - 10
            start = 8
        else:
            assert sum(frame[3:5]) % 256 == 0 and frame[3] == len(frame) - 7
            start = 5
        assert frame[start] == 0xd4 and sum(frame[start:-1]) % 256 == 0
        command, args = frame[start + 1], bytes(frame[start + 2:-2])
        self.commands.append((command, args))
        if command == 0x00:  # nfcpy's extended frame line test
            data = args
        elif command == 0x02:
            data = bytes((self.chip_id, 1, 6, 7))
        elif command == 0x4a:
            data = self.targets.popleft()
        elif command == 0x06:  # CIU registers
            data = b"\x26" if args == b"\x63\x39" and not self.type1_rid else bytes(len(args) // 2)
        elif command == 0x40 and self.classic:  # InDataExchange, target 1
            assert args[0] == 1
            data = self.classic[args[1:]]  # Reject any unlisted auth, read or write.
        elif command == 0x40:  # Type 1 RID or UID-addressed read of all static memory
            assert self.type1_rid and args[0] == 1
            if args[1:] == bytes.fromhex("78 0000 00000000"):
                data = b"\x00" + self.type1_rid
            else:
                assert args[1:] == bytes(3) + self.type1_rid[2:]
                data = b"\x00" + self.type1_rid[:2] + self.tag_memory
        elif command == 0x42:  # ISO 14443-A exchange with CRC on responses
            assert len(args) == 2 and args[0] == 0x30  # Type 2 READ
            offset = args[1] * 4
            data = b"\x00" + Device.add_crc_a(bytearray(self.tag_memory[offset:offset + 16]))
        elif command == 0x16:  # power down
            data = b"\x00"
        else:
            assert command in (0x08, 0x12, 0x14, 0x32)  # register, parameter, SAM and RF settings
            data = b""
        body = bytes((0xd5, command + 1)) + data
        if len(body) > 255:
            size = len(body).to_bytes(2, "big")
            head = b"\x00\x00\xff\xff\xff" + size + bytes([-sum(size) % 256])
        else:
            head = bytes((0, 0, 255, len(body), -len(body) % 256))
        self.replies.extend((b"\x00", b"\x01\x00\x00\xff\x00\xff\x00", b"\x00",
                             b"\x01" + head + body + bytes((-sum(body) % 256, 0))))
        return len(frame)

    def close(self):
        self.closed = True


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings.load({"MLAB_URI": "test", "LEDGER_URI": "test", "MQTT_HOST": "broker",
                                       "WELCOMEPI_I2C_ADDRESSES": "0x24,0x25"})
        self.stack = self.enterContext(ExitStack())

    def bus(self, *chips):
        fcntl = Mock()
        self.stack.enter_context(patch.dict(sys.modules, fcntl=fcntl))
        self.stack.enter_context(patch("welcomepi.reader.Path.exists", return_value=True))
        self.stack.enter_context(patch("welcomepi.reader.open", side_effect=chips))
        return fcntl

    def test_firmware_probes_in_order_and_type_a_passes_real_nfcpy_decoder(self):
        other, chip = ChipOnBus(0x33), ChipOnBus()
        fcntl = self.bus(other, chip)
        with patch("welcomepi.reader.SerialReader") as uart:
            device, report = reader.discover_reader(self.settings)
        self.assertIn("I2C /dev/i2c-1@0x25", report)
        self.assertEqual(fcntl.ioctl.call_args_list, [call(7, 0x0703, 0x24), call(7, 0x0703, 0x25)])
        uart.assert_not_called()
        self.assertTrue(other.closed)
        for length in (4, 7, 10):
            uid = bytes(range(length))
            chip.targets.append(b"\x01\x01\x04\x00\x08" + bytes((length,)) + uid)
            self.assertEqual(device.read_uid(), uid)
        chip.targets.append(b"\0")
        self.assertIsNone(device.read_uid())
        chip.targets.append(b"\x01\x01\x04\x00\x08\x07\x00\x01")
        with self.assertRaisesRegex(OSError, "UID length"):
            device.read_uid()
        device.close()
        self.assertTrue(chip.closed)

    def test_enabled_bus_with_no_chip_or_disabled_bus_falls_back_to_uart(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled), patch("welcomepi.reader.Path.exists", return_value=enabled), \
                    patch("welcomepi.reader.I2cReader", side_effect=OSError("no ACK")) as probe, \
                    patch("welcomepi.reader.SerialReader") as serial:
                serial.return_value.source = "local PN532 UART /dev/serial0"
                device, report = reader.discover_reader(self.settings)
                self.assertIs(device, serial.return_value)
                self.assertIn("UART /dev/serial0", report)
                self.assertIn("no ACK" if enabled else "adapter /dev/i2c-1 unavailable", report)
                self.assertEqual(probe.call_count, 2 if enabled else 0)

    def test_uart_resolves_alias_and_preserves_bytes(self):
        with patch("welcomepi.reader.Path.resolve", return_value=reader.Path("/dev/ttyAMA0")), \
                patch("nfc.ContactlessFrontend") as frontend:
            device = reader.SerialReader("/dev/serial0")
            frontend.assert_called_once_with("tty:AMA0:pn532")
            frontend.return_value.sense.return_value.sdd_res = b"\x00\xab\x00\xde"
            self.assertEqual(device.read_uid(), b"\x00\xab\x00\xde")
            device.close()
            frontend.return_value.close.assert_called_once()

    def test_uri_suffix_priority_and_exact_text_fallback_in_record_order(self):
        text, uri = ndef.TextRecord, ndef.UriRecord
        cases = [
            ([text("SKILLS")], "skills"),
            ([text("ToOl")], "tool"),
            ([uri("https://example.org/TOOL")], "tool"),
            ([text("Discover-WiLd")], None),
            ([text("WiLd")], "wild"),
            ([uri("https://example.org/WILD")], "wild"),
            ([uri("https://example.org/kiosk/BusyTimes")], "busytimes"),
            ([text("workshopactivity")], "workshopactivity"),
            ([text("FloorPlan")], "floorplan"),
            ([text("checkins"), uri("https://example.org/home"), uri("https://example.org/TaSks"),
              uri("urn:rates")], "tasks"),
            ([text("checkins"), uri("https://example.org/tasks/")], "checkins"),
            ([uri("https://example.org/home"), text("rAtEs")], "rates"),
            ([text("prefix-rAtEs", encoding="UTF-16"), text("checkins")], "checkins"),
            ([text("rAtEs", encoding="UTF-16"), text("checkins")], "rates"),
            ([text(" tasks")], None),
            ([text("kiosk/tasks")], None),
            ([ndef.Record("https://example.org/eVeNtBrItE"), text("rates")], "eventbrite"),
            ([ndef.Record("text/plain", data=b"tasks"), ndef.Record("urn:nfc:ext:example.org:rates")], None),
            ([text("tasks ")], None),
            ([text("reservations")], "reservations"),
            ([uri("https://example.org/checkins")], "checkins"),
            ([text("tasks"), uri("https://example.org/ImPaCt")], "impact"),
            ([text("IMPACT")], "impact"),
        ]
        for records, expected in cases:
            with self.subTest(records=records):
                self.assertEqual(reader.ndef_command(b"".join(ndef.message_encoder(records))), expected)

    def test_ndef_stderr_limits_first_records_by_byte_and_scans_complete_values(self):
        uri = "https://example.org/".ljust(80, "x")
        text = "é" * 40
        records = [ndef.UriRecord(uri + "beyond-uri"), ndef.UriRecord("urn:second"),
                   ndef.TextRecord(text + "beyond-text", encoding="UTF-16"), ndef.TextRecord("TaSkS")]
        with redirect_stderr(StringIO()) as stderr, patch("welcomepi.logs.LOCAL_SYSLOG") as local, \
                patch("welcomepi.logs.SysLogHandler") as syslog:
            local.is_socket.return_value = True
            with kiosk_logging(self.settings):
                self.assertEqual(reader.ndef_command(b"".join(ndef.message_encoder(records))), "tasks")
        output = stderr.getvalue()
        self.assertIn("NDEF URI/URL record found, no match", output)
        self.assertIn(repr(uri), output)
        self.assertIn(repr(text), output)
        self.assertNotIn("beyond-", output)
        self.assertNotIn("urn:second", output)
        self.assertEqual(output.count("NDEF TEXT record found"), 1)
        self.assertEqual(output.count("NDEF URI/URL record found"), 1)
        self.assertIn("NDEF TEXT matched command 'tasks'", output)
        self.assertFalse(any("NDEF" in c.args[0].getMessage() for c in syslog.return_value.handle.call_args_list))

    def test_type_t_wild_with_and_without_a_language_header(self):
        # Wire bytes from a standard Text writer and writers supplying the T data directly.
        for message, detail in ((b"\xd1\x01\x07T\x02enwild", "language='en' encoding=UTF-8"),
                                (b"\xd1\x01\x04Twild", "raw ASCII"),
                                (b"\xd1\x01\x05T\x00WiLd", "language='' encoding=UTF-8")):
            with self.subTest(message=message), self.assertLogs("welcomepi.reader.ndef", "INFO") as log:
                self.assertEqual(reader.ndef_command(message), "wild")
            output = "\n".join(log.output)
            self.assertIn("type='urn:nfc:wkt:T'", output)
            self.assertIn(detail, output)
            self.assertIn("first 80 bytes 'wild'", output.lower())
            self.assertIn("NDEF TEXT matched command 'wild'", output)

    def test_raw_type_t_still_requires_a_whole_command_and_yields_to_uri(self):
        def raw(data):
            return ndef.Record("urn:nfc:wkt:T", data=data)

        for value in (b"wild ", b"wild\x00", b"prefix-wild", b"ABwild"):
            with self.subTest(value=value):
                self.assertIsNone(reader.ndef_command(b"".join(ndef.message_encoder([raw(value)]))))
        message = b"".join(ndef.message_encoder([raw(b"WILD"), ndef.UriRecord("urn:tasks")]))
        self.assertEqual(reader.ndef_command(message), "tasks")

    def test_unsupported_records_and_empty_message_report_fields_only_on_stderr(self):
        records = [ndef.Record("text/plain", "private-id", b"wild"), ndef.Record("urn:nfc:ext:example.org:x")]
        with redirect_stderr(StringIO()) as stderr, patch("welcomepi.logs.LOCAL_SYSLOG") as local, \
                patch("welcomepi.logs.SysLogHandler") as syslog:
            local.is_socket.return_value = True
            with kiosk_logging(self.settings):
                self.assertIsNone(reader.ndef_command(b""))
                self.assertIsNone(reader.ndef_command(b"".join(ndef.message_encoder(records))))
        output = stderr.getvalue()
        self.assertIn("empty NDEF message", output)
        self.assertIn("record 1 type='text/plain' id_bytes=10 payload_bytes=4", output)
        self.assertIn("record 2 type='urn:nfc:ext:example.org:x'", output)
        self.assertIn("no matching command", output)
        self.assertNotIn("private-id", output)
        self.assertNotIn("wild", output)
        self.assertFalse(any("NDEF" in c.args[0].getMessage() for c in syslog.return_value.handle.call_args_list))

    def test_record_log_limit_does_not_hide_a_later_command(self):
        records = [ndef.Record("text/plain")] * reader.NDEF_RECORD_LOG_LIMIT + [ndef.TextRecord("wild")]
        with self.assertLogs("welcomepi.reader.ndef", "INFO") as log:
            self.assertEqual(reader.ndef_command(b"".join(ndef.message_encoder(records))), "wild")
        self.assertEqual(sum(" id_bytes=" in line for line in log.output), reader.NDEF_RECORD_LOG_LIMIT)
        self.assertIn("scanning remaining records", "\n".join(log.output))

    def test_uri_diagnostic_counts_original_bytes_without_exposing_matched_uri(self):
        # Prefix code zero means the URL was stored in full, even though it could be compressed.
        with self.assertLogs("welcomepi.reader.ndef", "INFO") as log:
            self.assertEqual(reader.ndef_command(b"\xd1\x01\x12U\x00https://test/wild"), "wild")
        output = "\n".join(log.output)
        self.assertIn("type='urn:nfc:wkt:U' id_bytes=0 payload_bytes=18", output)
        self.assertNotIn("https://test", output)

    def test_uri_match_logs_first_text_even_when_uri_wins_and_escapes_controls(self):
        records = [ndef.UriRecord("https://example.org/" + "x" * 90 + "/RaTeS"),
                   ndef.TextRecord("tasks\nforged\x1b"), ndef.TextRecord("skills")]
        with redirect_stderr(StringIO()) as stderr, patch("welcomepi.logs.LOCAL_SYSLOG") as local:
            local.is_socket.return_value = False
            with kiosk_logging(self.settings):
                self.assertEqual(reader.ndef_command(b"".join(ndef.message_encoder(records))), "rates")
        output = stderr.getvalue()
        self.assertIn(r"tasks\nforged\x1b", output)
        self.assertNotIn("example.org", output)
        self.assertNotIn("skills", output)
        self.assertIn("NDEF URI/URL matched command 'rates'", output)
        self.assertNotIn("NDEF TEXT matched", output)

    def test_i2c_reads_real_type_2_ndef_memory_for_selected_uid(self):
        chip = ChipOnBus()
        self.bus(chip)
        uid = bytes.fromhex("00ab00de")
        # UID, static lock bytes, capability container, then the NDEF TLV.
        message = b"".join(ndef.message_encoder([
            ndef.TextRecord("checkins"), ndef.UriRecord("https://example.org/kiosk/rAtEs")]))
        chip.tag_memory = (bytes(12) + b"\xe1\x10\x12\x00" + bytes([3, len(message)])
                           + message + b"\xfe").ljust(160, b"\x00")
        target = b"\x01\x01\x00\x04\x00\x04" + uid
        chip.targets.extend((target, target))
        device = reader.I2cReader("/dev/i2c-1", 0x24)
        self.addCleanup(device.close)
        self.assertEqual(device.read_uid(), uid)
        self.assertFalse(any(command == 0x42 for command, _ in chip.commands))
        self.assertEqual(device.read_command(uid), "rates")
        self.assertIn((0x4a, b"\x01\x00" + uid), chip.commands)
        self.assertIn((0x42, b"\x30\x04"), chip.commands)

    def test_i2c_type_2_tag_with_raw_wild_text_payload(self):
        chip = ChipOnBus()
        self.bus(chip)
        uid = bytes.fromhex("03112233445566")
        target = b"\x01\x01\x00\x44\x00\x07" + uid
        chip.targets.extend((target, target))
        # Capability container, NDEF TLV, one short well-known T record, terminator.
        chip.tag_memory = (bytes(12) + b"\xe1\x10\x12\x00\x03\x08\xd1\x01\x04Twild\xfe").ljust(160, b"\x00")
        device = reader.I2cReader("/dev/i2c-1", 0x24)
        self.addCleanup(device.close)
        self.assertEqual(device.read_uid(), uid)
        with redirect_stderr(StringIO()) as stderr, kiosk_logging(self.settings):
            self.assertEqual(device.read_command(uid), "wild")
        self.assertIn("type='urn:nfc:wkt:T' id_bytes=0 payload_bytes=4", stderr.getvalue())
        self.assertIn("NDEF TEXT matched command 'wild'", stderr.getvalue())
        self.assertNotIn(uid.hex(), stderr.getvalue())

    def test_classic_i2c_reads_only_mad_and_the_declared_ndef_sector(self):
        chip = ChipOnBus()
        self.bus(chip)
        uid = bytes.fromhex("00ab00de")
        chip.classic = classic_wild_replies(uid)
        device = reader.I2cReader("/dev/i2c-1", 0x24)
        self.addCleanup(device.close)
        with redirect_stderr(StringIO()) as stderr, patch("welcomepi.logs.LOCAL_SYSLOG") as local, \
                patch("welcomepi.logs.SysLogHandler") as syslog:
            local.is_socket.return_value = True
            with kiosk_logging(self.settings):
                for atqa, sak in ((0x04, 0x08), (0x02, 0x18), (0x04, 0x88)):
                    target = b"\x01\x01\x00" + bytes([atqa, sak, 4]) + uid
                    chip.targets.extend((target, target))
                    chip.commands.clear()
                    self.assertEqual(device.read_uid(), uid)
                    self.assertFalse(any(cmd == 0x40 for cmd, _ in chip.commands))
                    self.assertEqual(device.read_command(uid), "wild")
                    self.assertIn((0x08, b"\x63\x03\x80"), chip.commands)  # CIU_RxMode CRC restored
                    self.assertEqual([data[1:] for cmd, data in chip.commands if cmd == 0x40], list(chip.classic))
        output = stderr.getvalue()
        self.assertIn("SAK=0x88 ATQA=0x0004 UID length=4", output)
        self.assertIn("Classic", output)
        self.assertIn("NDEF TEXT matched command 'wild'", output)
        for value in (uid, MAD_KEY, NDEF_KEY):
            self.assertNotIn(value.hex(), output.lower())
        for entry in syslog.return_value.handle.call_args_list:
            self.assertNotRegex(entry.args[0].getMessage(), "wild|Classic|SAK=|ATQA=|UID length")

    def test_classic_i2c_recovers_from_denial_and_rejects_a_bad_directory_crc(self):
        chip = ChipOnBus()
        self.bus(chip)
        uid = bytes.fromhex("00ab00de")
        chip.targets.extend([b"\x01\x01\x00\x04\x08\x04" + uid] * 2)
        device = reader.I2cReader("/dev/i2c-1", 0x24)
        self.addCleanup(device.close)
        auth = b"\x60\x01" + MAD_KEY + uid
        chip.classic = {auth: b"\x14"}  # PN532 reports a sector authentication error.
        with self.assertLogs("welcomepi.reader.ndef", "INFO"):
            self.assertIs(device.read_command(uid), reader.NDEF_INCOMPLETE)
        self.assertEqual([data[1:] for cmd, data in chip.commands if cmd == 0x40], [auth])
        chip.classic = {auth: b"\x00", b"\x30\x01": b"\x00\xff" + MAD1_SECTOR_2[1:16],
                        b"\x30\x02": b"\x00" + MAD1_SECTOR_2[16:]}
        with self.assertLogs("welcomepi.reader.ndef", "INFO") as log:
            self.assertIs(device.read_command(uid), reader.NDEF_INCOMPLETE)
        self.assertIn("CRC", "\n".join(log.output))

    def test_classic_uart_rejects_uid_swap_then_reads_mad2_and_a_large_sector(self):
        uid = bytes.fromhex("04112233445566")
        card = nfc.clf.RemoteTarget("106A", sens_res=b"\x42\x00", sel_res=b"\x18", sdd_res=uid)
        other = nfc.clf.RemoteTarget("106A", sens_res=b"\x42\x00", sel_res=b"\x18",
                                     sdd_res=b"\x04\xaa\xbb" + uid[-4:])
        # Empty MAD1. MAD2 points to sector 33 (16 blocks per sector from sector 32 onward).
        mad2 = b"\x91\x00" + bytes(32) + b"\x03\xe1" + bytes(12)
        replies = {
            b"\x60\x01" + MAD_KEY + uid[-4:]: b"",
            b"\x30\x01": b"\xce" + bytes(15), b"\x30\x02": bytes(16),
            b"\x60\x40" + MAD_KEY + uid[-4:]: b"",
            b"\x30\x40": mad2[:16], b"\x30\x41": mad2[16:32], b"\x30\x42": mad2[32:],
            b"\x60\x90" + NDEF_KEY + uid[-4:]: b"",
            b"\x30\x90": b"\x03\x08\xd1\x01\x04Twild\xfe".ljust(16, b"\x00"),
        }
        with patch("welcomepi.reader.Path.resolve", return_value=reader.Path("/dev/ttyAMA0")), \
                patch("nfc.ContactlessFrontend") as frontend, patch("nfc.tag.activate", return_value=None) as activate:
            device = reader.SerialReader("/dev/serial0")
            frontend.return_value.sense.side_effect = [card, other, card]
            chip = frontend.return_value.device.chipset
            chip.read_register.return_value = 0x11
            chip.in_data_exchange.side_effect = lambda data, timeout: (bytearray(replies[bytes(data)]), False)
            self.assertEqual(device.read_uid(), uid)
            self.assertIs(device.read_command(uid), reader.NDEF_INCOMPLETE)
            chip.in_data_exchange.assert_not_called()
            self.assertEqual(device.read_command(uid), "wild")
            activate.assert_not_called()
            chip.write_register.assert_any_call("CIU_RxMode", 0x91)
            self.assertEqual([bytes(c.args[0]) for c in chip.in_data_exchange.call_args_list], list(replies))

    def test_classic_uart_1k_rechecks_sak_after_failed_type2_selection(self):
        from nfc.clf import pn532, transport

        bus = ChipOnBus()
        uid = bytes.fromhex("00ab00de")
        classic = b"\x01\x01\x00\x04\x08\x04" + uid
        type2 = b"\x01\x01\x00\x04\x00\x04" + uid
        bus.tag_memory = bytes(16)  # No Type 2 mapping.
        bus.classic = classic_wild_replies(uid)
        with patch("serial.Serial") as serial:
            def write(frame):
                bus.write(frame)
                # UART carries the same frames without the I2C status bytes.
                serial.return_value.read.side_effect = BytesIO(b"".join(r[1:] for r in bus.replies)).read
                bus.replies.clear()

            serial.return_value.write.side_effect = write
            frontend = nfc.ContactlessFrontend()
            chipset = pn532.Chipset(transport.TTY("/dev/ttyAMA0"), reader.LOG)
            frontend.device = pn532.Device(chipset, reader.LOG)
            with patch("welcomepi.reader.Path.resolve", return_value=reader.Path("/dev/ttyAMA0")), \
                    patch("nfc.ContactlessFrontend", return_value=frontend):
                device = reader.SerialReader("/dev/serial0")
            for replies in ((classic, classic), (classic, type2, classic)):
                bus.targets.extend(replies)
                bus.commands.clear()
                with self.subTest(polls=len(replies)), self.assertLogs("welcomepi.reader.ndef", "INFO") as log:
                    self.assertEqual(device.read_uid(), uid)
                    self.assertEqual(device.read_command(uid), "wild")
                    output = "\n".join(log.output)
                    self.assertIn("SAK=0x08 ATQA=0x0004 UID length=4", output)
                    self.assertNotIn(uid.hex(), output.lower())
                    self.assertEqual("retry target" in output, len(replies) == 3)
                    self.assertEqual([data[1:] for cmd, data in bus.commands if cmd == 0x40], list(bus.classic))

    def test_topaz_on_i2c_reads_ndef_only_after_rid_uid_matches(self):
        chip = ChipOnBus()
        self.bus(chip)
        uid = bytes.fromhex("0010ab00")
        chip.type1_rid = b"\x11\x48" + uid
        message = b"".join(ndef.message_encoder([ndef.TextRecord("TASKS")]))
        chip.tag_memory = (uid.ljust(8, b"\x00") + b"\xe1\x10\x0e\x00" + bytes([3, len(message)])
                           + message + b"\xfe").ljust(120, b"\x00")
        # A Topaz answers the Jewel poll (ATQA 0x0c00), not the anticollision poll.
        jewel = b"\x01\x01\x0c\x00"
        chip.targets.extend([b"\0", b"\0", jewel])
        device = reader.I2cReader("/dev/i2c-1", 0x24)
        self.addCleanup(device.close)
        self.assertEqual(device.read_uid(), uid)
        chip.targets.extend([b"\0", jewel])
        self.assertEqual(device.read_command(uid), "tasks")
        read_all = (0x40, b"\x01\x00\x00\x00" + uid)
        self.assertEqual(chip.commands.count(read_all), 1)
        chip.type1_rid = b"\x11\x48\x09\x08\x07\x06"
        chip.targets.extend([b"\0", jewel])
        self.assertIs(device.read_command(uid), reader.NDEF_INCOMPLETE)
        self.assertEqual(chip.commands.count(read_all), 1)

    def test_uart_uses_type_1_rid_and_rejects_incomplete_targets(self):
        uid = b"\x00\x10\xab\x00"

        def jewel(rid):
            return nfc.clf.RemoteTarget("106A", sens_res=b"\x00\x0c", rid_res=rid)

        original = jewel(b"\x11\x48" + uid)
        with patch("welcomepi.reader.Path.resolve", return_value=reader.Path("/dev/ttyAMA0")), \
                patch("nfc.ContactlessFrontend") as frontend, patch("nfc.tag.activate") as activate:
            device = reader.SerialReader("/dev/serial0")
            frontend.return_value.sense.side_effect = [jewel(b"\x11\x48\x00"), IndexError(), original,
                                                       jewel(b"\x11\x48\x09\x08\x07\x06"), original]
            self.assertIsNone(device.read_uid())
            self.assertIsNone(device.read_uid())
            self.assertEqual(device.read_uid(), uid)
            self.assertIs(device.read_command(uid), reader.NDEF_INCOMPLETE)
            activate.assert_not_called()
            activate.return_value.ndef.octets = b"".join(ndef.message_encoder([ndef.TextRecord("rates")]))
            self.assertEqual(device.read_command(uid), "rates")
            activate.assert_called_once_with(frontend.return_value, original)

    def test_uart_reselects_original_uid_and_survives_invalid_ndef(self):
        uid = bytearray.fromhex("00ab00de")
        card = nfc.clf.RemoteTarget("106A", sdd_res=uid)
        other = nfc.clf.RemoteTarget("106A", sdd_res=b"\x09\x01\x02\x03")
        with patch("welcomepi.reader.Path.resolve", return_value=reader.Path("/dev/ttyAMA0")), \
                patch("nfc.ContactlessFrontend") as frontend, patch("nfc.tag.activate") as activate:
            device = reader.SerialReader("/dev/serial0")
            frontend.return_value.sense.side_effect = [other, None, card, card]
            self.assertIs(device.read_command(uid), reader.NDEF_INCOMPLETE)
            self.assertIs(device.read_command(uid), reader.NDEF_INCOMPLETE)
            activate.assert_not_called()
            activate.return_value.ndef.octets = b"\xd1\x01\x40U"  # declared payload is missing
            self.assertIs(device.read_command(uid), reader.NDEF_INCOMPLETE)
            activate.return_value.ndef.octets = b"".join(ndef.message_encoder([ndef.TextRecord("CHECKINS")]))
            self.assertEqual(device.read_command(uid), "checkins")
            self.assertTrue(all(args[0].sel_req == uid for args, _ in frontend.return_value.sense.call_args_list))

    def test_type2_retry_handles_transient_read_failure_only_on_the_original_card(self):
        uid = bytearray.fromhex("03112233445566")
        card = nfc.clf.RemoteTarget("106A", sens_res=b"\x44\x00", sel_res=b"\x00", sdd_res=uid)
        other = nfc.clf.RemoteTarget("106A", sens_res=b"\x44\x00", sel_res=b"\x08", sdd_res=bytes(7))
        type4 = nfc.clf.RemoteTarget("106A", sens_res=b"\x44\x00", sel_res=b"\x20", sdd_res=uid)
        header = bytes(12) + b"\xe1\x10\x12\x00"
        page = b"\x03\x0b\xd1\x01\x07T\x02enwild\xfe".ljust(16, b"\x00")
        for replacement in (other, None, type4, card):
            with self.subTest(replacement=replacement):
                device = reader.NdefReader()
                device.source = "local PN532 UART"
                device.frontend = Mock()
                device.frontend.sense.side_effect = [card, replacement]

                def exchange(command, timeout):
                    if device.frontend.sense.call_count == 1:
                        raise nfc.clf.TimeoutError()
                    self.assertIs(replacement, card)
                    return {0: header, 4: page}[command[1]]

                device.frontend.exchange.side_effect = exchange
                with self.assertLogs("welcomepi.reader.ndef", "INFO") as log:
                    expected = "wild" if replacement is card else reader.NDEF_INCOMPLETE
                    self.assertEqual(device.read_command(uid), expected)
                output = "\n".join(log.output)
                self.assertIn("SAK=0x00 ATQA=0x0044 UID length=7", output)
                self.assertNotIn(uid.hex(), output.lower())
                self.assertEqual(device.frontend.sense.call_count, 2)
                self.assertEqual([c.args[0].sel_req for c in device.frontend.sense.call_args_list], [uid, None])
                device.frontend.device.chipset.in_data_exchange.assert_not_called()

    def test_type2_failure_distinguishes_missing_mapping_and_unreadable_memory(self):
        uid = bytes.fromhex("deadbeef")
        card = nfc.clf.RemoteTarget("106A", sens_res=b"\x04\x00", sel_res=b"\x00", sdd_res=uid)
        for header, reason, expected in [
                (bytes(16), "missing NDEF capability container", None),
                (bytes(12) + b"\xe1\x20\x12\x00", "unsupported mapping", reader.NDEF_INCOMPLETE),
                (bytes(12) + b"\xe1\x10\x00\x00", "zero capacity", None),
                (bytes(12) + b"\xe1\x10\x12\xf0", "does not permit public reads", reader.NDEF_INCOMPLETE),
                (nfc.clf.TimeoutError(), "header read failed", reader.NDEF_INCOMPLETE)]:
            device = reader.NdefReader()
            device.source = "local PN532 UART"
            device.frontend = Mock()
            device.frontend.sense.return_value = card
            if isinstance(header, Exception):
                device.frontend.exchange.side_effect = header
            else:
                device.frontend.exchange.return_value = header
            with self.subTest(reason=reason), self.assertLogs("welcomepi.reader.ndef", "INFO") as log:
                self.assertIs(device.read_command(uid), expected)
                self.assertIn(reason, "\n".join(log.output))
                # On retry we must stop at the header for an invalid mapping.
                self.assertEqual(device.frontend.exchange.call_args.args[0], b"\x30\x00")

    def test_ndef_read_failures_explain_missing_fields_without_card_identifiers(self):
        uid = bytes.fromhex("deadbeef")
        card = nfc.clf.RemoteTarget("106A", sdd_res=uid)
        other = nfc.clf.RemoteTarget("106A", sdd_res=bytes(4))
        device = reader.NdefReader()
        device.source = "test reader"
        device.frontend = Mock()
        with patch("nfc.tag.activate") as activate:
            for target, tag, reason in (
                    (None, None, "card no longer present"),
                    (other, None, "different card"),
                    (card, None, "activation failed"),
                    (card, Mock(ndef=None), "no NDEF data"),
                    (card, Mock(ndef=Mock(is_readable=False)), "not readable"),
                    (card, Mock(ndef=Mock(octets=b"\xd1\x01\x40U")), "DecodeError")):
                device.frontend.sense.return_value = target
                activate.return_value = tag
                with self.subTest(reason=reason), self.assertLogs("welcomepi.reader.ndef", "INFO") as log:
                    expected = None if reason == "no NDEF data" else reader.NDEF_INCOMPLETE
                    self.assertIs(device.read_command(uid), expected)
                output = "\n".join(log.output)
                self.assertIn(reason, output)
                self.assertNotIn(uid.hex(), output.lower())

    def test_mqtt_only_warning_once_and_hotplug_recovers_with_one_event_for_held_card(self):
        stop, emit = Mock(), Mock()
        found = Mock(source="local PN532 UART /dev/serial0")
        found.read_uid.return_value = b"\x00\xab\x00\xde"
        stop.is_set.side_effect = (False, False, False, False, False, True, True)
        with patch("welcomepi.reader.Path.exists", return_value=False), \
                patch("welcomepi.reader.SerialReader", side_effect=[OSError("missing"), OSError("missing"), found]), \
                self.assertLogs("welcomepi.reader", level="INFO") as log:
            reader.read_nfc(self.settings, emit, stop)
        self.assertEqual([r.levelname for r in log.records], ["WARNING", "INFO"])
        self.assertIn("No PN532 found. Running MQTT-only", log.records[0].getMessage())
        self.assertIn("UART /dev/serial0", log.records[1].getMessage())
        connected, tap, disconnected = emit.call_args_list
        self.assertEqual(connected.args, ("reader_connected", True))
        self.assertEqual(disconnected.args, ("reader_connected", False))
        kind, uid, _, source, request = tap.args
        self.assertEqual((kind, uid, source), ("local_card", "00AB00DE", found.source))
        self.assertFalse(request.is_set())
        found.read_command.assert_not_called()
        found.close.assert_called_once()

    def test_uid_polling_uses_160ms_period_with_immediate_ndef_and_real_removal(self):
        device, stop = Mock(), Mock()
        uid = b"\x01\x02\x03\x04"
        samples = deque([None, uid, uid, None, None, uid])
        clock, starts, commands = 0, [], []

        def advance(delay):
            nonlocal clock
            clock += delay

        def read():
            starts.append(clock)
            advance(0.03)  # Include transport time in the polling period.
            return samples.popleft()

        def emit(kind, *args):
            if kind == "local_card":
                args[-1].set()
            elif kind == "card_command":
                commands.append((round(clock, 3), args[-1]))

        device.read_uid.side_effect = read
        device.read_command.side_effect = ["rates", None]
        stop.is_set.side_effect = lambda: not samples
        stop.wait.side_effect = advance
        with patch("welcomepi.reader.discover_reader", return_value=(device, "ready")), \
                patch("welcomepi.reader.time.monotonic", side_effect=lambda: clock):
            reader.read_nfc(self.settings, emit, stop)
        self.assertEqual([round(t, 3) for t in starts], [0, .16, .32, .48, .64, .80])
        self.assertEqual(commands, [(.19, "rates"), (.83, None)])

    def test_late_permission_for_first_card_cannot_read_replacement(self):
        first, second = b"\x01\x02\x03\x04", b"\x05\x06\x07\x08"
        found, stop = Mock(), Mock()
        found.read_uid.side_effect = [first, second, second, second]
        found.read_command.return_value = "rates"
        stop.is_set.side_effect = (False, False, False, False, False, True, True)
        taps, commands = [], []

        def emit(kind, *args):
            if kind == "local_card":
                taps.append(args)
                if len(taps) == 2:
                    for tap in taps:
                        tap[-1].set()
            elif kind == "card_command":
                commands.append(args)

        with patch("welcomepi.reader.discover_reader", return_value=(found, "ready")):
            reader.read_nfc(self.settings, emit, stop)
        self.assertEqual([tap[0] for tap in taps], ["01020304", "05060708"])
        found.read_command.assert_called_once_with(second)
        self.assertEqual(commands, [("05060708", taps[1][-1], "rates")])

    def test_busy_chip_times_out_and_aborted_probe_closes_adapter(self):
        chip = Mock()
        chip.read.side_effect = lambda size: bytes(size)
        chip.write.side_effect = len
        self.bus(chip)
        with patch("welcomepi.reader.time.monotonic", side_effect=[0, 1]), \
                self.assertLogs("welcomepi.reader", level="ERROR"), self.assertRaises(OSError):
            reader.I2cReader("/dev/i2c-1", 0x24)
        chip.close.assert_called_once()
        with self.assertRaises(TimeoutError) as failure:
            reader.I2cTransport(chip).read(0)
        self.assertEqual(failure.exception.errno, errno.ETIMEDOUT)
