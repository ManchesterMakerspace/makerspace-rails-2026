"""Read the public NFC application on a selected MIFARE Classic card via PN532."""
from itertools import islice

from .logs import NDEF_LOG


# NXP AN10787 (MAD) and AN1305 (NFC sectors). Only use the published read
# keys, and only read application data in sectors assigned to NFC by the MAD.
MAD_KEY_A = bytes.fromhex("A0 A1 A2 A3 A4 A5")
NFC_KEY_A = bytes.fromhex("D3 F7 D3 F7 D3 F7")
NFC_AID = b"\x03\xe1"


class ClassicReadError(Exception):
    """Operator-safe diagnostics without card identifiers or memory contents."""


def _blocks(chip, uid, key, start, stop):
    """Authenticate once per sector and fetch 16-byte blocks only as needed."""
    from nfc.clf.pn532 import Chipset

    operation = "directory" if key == MAD_KEY_A else "NDEF"
    block = start
    try:
        # InDataExchange handles Classic authentication and encrypted reads.
        # The PN532 uses the last four UID bytes, even for a double-size UID.
        auth = bytes((0x60, start)) + key + uid[-4:]
        reply, more = chip.in_data_exchange(auth, timeout=0.2)
        if more or reply:
            raise ClassicReadError(f"unexpected {operation} authentication response at block {start}")
        for block in range(start, stop):
            data, more = chip.in_data_exchange(bytes((0x30, block)), timeout=0.2)
            if more or len(data) != 16:
                raise ClassicReadError(f"incomplete {operation} block {block}")
            yield data
    except Chipset.Error as error:
        raise ClassicReadError(f"{operation} unavailable at block {block} (PN532 status 0x{error.errno:02x})") from error


def _mad_crc(data):
    # CRC-8/MIFARE-MAD shifts MSB first. The 0xE3 preset in AN10787
    # is bit-reversed for this shift direction (Table 11 check byte 0x89).
    crc = 0xc7
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc << 1) ^ (0x11d if crc & 0x80 else 0)
    return crc


def _nfc_bytes(chip, uid, four_k):
    # MAD1 covers sectors 1–15. On a 4K card MAD2 occupies sector 16
    # and covers sectors 17–39. A message can span the directory boundary.
    started = False
    for start, stop, first_sector in ((1, 3, 1), (64, 67, 17)):
        directory = b"".join(_blocks(chip, uid, MAD_KEY_A, start, stop))
        if _mad_crc(directory[1:]) != directory[0]:
            raise ClassicReadError(f"directory CRC failed at block {start}")
        for sector, offset in enumerate(range(2, len(directory), 2), first_sector):
            if directory[offset:offset + 2] != NFC_AID:
                if started:
                    return  # Never join a partial message across an unrelated application.
                continue
            if not started:
                NDEF_LOG.info("MIFARE Classic NDEF application starts at sector %d", sector)
                started = True
            # The last block in each sector is a trailer, never application data.
            first = 4 * sector if sector < 32 else 128 + 16 * (sector - 32)
            count = 3 if sector < 32 else 15
            for block in _blocks(chip, uid, NFC_KEY_A, first, first + count):
                yield from block
        if not four_k:
            break
    if not started:
        NDEF_LOG.info("MIFARE Classic has no NFC application in the directory")


def _message(data):
    """Return the first complete NDEF TLV. Never search arbitrary bytes for commands."""
    for kind in data:
        if kind == 0x00:  # Padding
            continue
        if kind == 0xfe:  # Terminator
            break
        if kind not in (0x03, 0xfd):
            raise ClassicReadError("unexpected TLV in NFC application")
        try:
            length = next(data)
            if length == 0xff:
                length = (next(data) << 8) | next(data)
        except StopIteration:
            raise ClassicReadError("truncated TLV length") from None
        value = bytes(islice(data, length))
        if len(value) != length:
            raise ClassicReadError("truncated TLV value")
        if kind == 0x03:
            return value
        # Skip the entire proprietary TLV, including any embedded NDEF-like bytes.
    return b""  # A completed inspection with no message, distinct from a read error.


def read_classic_ndef(chip, uid, sak):
    NDEF_LOG.info("Reading MIFARE Classic %s NDEF (SAK 0x%02x)", "4K" if sak == 0x18 else "1K", sak)
    # nfcpy's Type A selection disabled receive CRC for its Type 2 software
    # decoder. Let the PN532 check CRC during its native Classic exchanges.
    rxmode = chip.read_register("CIU_RxMode")
    chip.write_register("CIU_RxMode", rxmode | 0x80)
    try:
        return _message(_nfc_bytes(chip, uid, four_k=sak == 0x18))
    except ClassicReadError as error:
        NDEF_LOG.info("MIFARE Classic NDEF read failed (%s)", error)
        return None
    finally:
        chip.write_register("CIU_RxMode", rxmode)
