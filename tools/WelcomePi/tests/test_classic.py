import unittest
from unittest.mock import Mock

import ndef

from welcomepi.classic import _mad_crc, read_classic_ndef
from welcomepi.reader import ndef_command


class ClassicMessages(unittest.TestCase):
    def test_mad_checksum_matches_published_vectors(self):
        # NXP AN10787 Table 11, bytes in card read order, excluding the CRC.
        sample = bytes.fromhex("01 0108 0108 0108 0000 0000 0000 0400 0310 0310 0210 0210 0000 0000 0000 1130")
        self.assertEqual(_mad_crc(sample), 0x89)
        self.assertEqual(_mad_crc(b"123456789"), 0x99)  # CRC-8/MIFARE-MAD check value
        self.assertEqual(_mad_crc(b"\x01" + b"\x03\xe1" * 15), 0x14)

    def read(self, blocks, sak=0x18):
        chip = Mock()
        chip.read_register.return_value = 0x10
        self.reads = []

        def exchange(data, timeout):
            if data[0] == 0x60:
                return b"", False
            self.assertEqual(data[0], 0x30)
            self.reads.append(data[1])
            return blocks[data[1]], False

        chip.in_data_exchange.side_effect = exchange
        message = read_classic_ndef(chip, bytes(4), sak)
        chip.write_register.assert_called_with("CIU_RxMode", 0x10)
        return message

    def test_message_spans_sector_15_and_17_without_reading_trailers(self):
        # An NDEF message spanning the MAD2 directory and two 48-byte data areas.
        message = b"\xd1\x01\x07T\x02enwild"
        directory = b"\xb5" + bytes(29) + b"\x03\xe1"
        blocks = {1: directory[:16], 2: directory[16:],
                  60: bytes(16), 61: bytes(16), 62: bytes(13) + b"\x03\x0b" + message[:1],
                  64: b"\x05\x00\x03\xe1" + bytes(12), 65: bytes(16), 66: bytes(16),
                  68: message[1:].ljust(16, b"\x00")}
        self.assertEqual(self.read(blocks), message)
        self.assertEqual(self.reads, list(blocks))

    def test_extended_length_and_uri_priority_across_large_sectors(self):
        # MAD2 assigns sectors 32 and 33. Their trailers are blocks 143 and 159.
        directory = b"\xa1\x00" + bytes(30) + b"\x03\xe1" * 2 + bytes(12)
        blocks = {1: b"\xce" + bytes(15), 2: bytes(16),
                  64: directory[:16], 65: directory[16:32], 66: directory[32:]}
        message = b"".join(ndef.message_encoder([ndef.TextRecord("rates"),
                                                ndef.UriRecord("https://example.org/" + "x" * 255 + "/wild")]))
        data = b"\x03\xff" + len(message).to_bytes(2, "big") + message
        for index in range(0, len(data), 16):
            block = 128 + index // 16 + (index >= 240)
            blocks[block] = data[index:index + 16].ljust(16, b"\x00")
        self.assertEqual(ndef_command(self.read(blocks)), "wild")
        self.assertEqual(self.reads, list(blocks))

    def test_truncated_message_cannot_continue_through_an_unrelated_sector(self):
        # MAD1 lists sectors 1 and 3. A TLV in sector 1 cannot extend into sector 3.
        directory = bytes.fromhex("66 00 03e1 0000 03e1") + bytes(24)
        blocks = {1: directory[:16], 2: directory[16:],
                  4: b"\x03\x30\xd1\x01\x04Twild" + bytes(6), 5: bytes(16), 6: bytes(16)}
        with self.assertLogs("welcomepi.reader.ndef", "INFO") as log:
            self.assertIsNone(self.read(blocks, sak=0x08))
        self.assertIn("truncated", "\n".join(log.output))
        self.assertEqual(self.reads, list(blocks))

    def test_ignore_embedded_or_stale_commands(self):
        directory = bytes.fromhex("db 00 03e1") + bytes(28)
        command = b"\x03\x08\xd1\x01\x04Twild"
        for value, expected in [(b"\xfd\x0a" + command + b"\xfe", None),
                                (b"\xfe" + command, None),
                                (b"\x03\x00" + command, b"")]:
            with self.subTest(value=value):
                blocks = {1: directory[:16], 2: directory[16:], 4: value.ljust(16, b"\x00")}
                self.assertEqual(self.read(blocks, sak=0x08), expected)
