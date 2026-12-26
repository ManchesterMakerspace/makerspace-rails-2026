"""PN532 discovery, Type A card scans and read-only NDEF commands on I2C or UART."""
from contextlib import closing
import errno
import logging
from pathlib import Path
import re
from threading import Event
import time

from .classic import read_classic_ndef
from .logs import NDEF_LOG
from .state import INFORMATION_TITLES


LOG = logging.getLogger(__name__)
UID_POLL_SECONDS = 0.160
# The explicit floorplan card can reveal photos. Keep it out of the wildcard pool.
NDEF_COMMANDS = (*INFORMATION_TITLES, "wild", "floorplan")
# None means a completed inspection with no command. A failed read cannot
# establish that the original tag was blank or unrelated.
NDEF_INCOMPLETE = object()
NDEF_RECORD_LOG_LIMIT = 16


class I2cTransport:
    """Expose the PN532's status-prefixed I2C frames to nfcpy's chipset driver."""
    TYPE = "I2C"

    def __init__(self, device):
        self.device = device
        self.expect_ack = True
        self.response_size = 64

    def write(self, frame):
        if self.device.write(frame) != len(frame):
            raise OSError("Short PN532 I2C write")
        self.expect_ack = True
        # RFConfiguration, InListPassiveTarget and a single-register read
        # all have short replies. These are the frequent polling transactions.
        short = frame[5:7] in (b"\xd4\x32", b"\xd4\x4a") or (frame[5:7] == b"\xd4\x06" and len(frame) == 11)
        self.response_size = 64 if short else 275

    def close(self):
        self.device.close()

    def read(self, timeout):
        deadline = time.monotonic() + timeout / 1000
        # A STOP can discard unread bytes. Read status and the entire frame
        # in one transaction, including extended frames used for tag data.
        length = 6 if self.expect_ack else self.response_size
        while True:
            packet = self.device.read(1 + length)
            if len(packet) != 1 + length:
                raise OSError("Short PN532 I2C read")
            if packet[0] & 1:
                frame = bytearray(packet[1:])
                if self.expect_ack:
                    if frame != b"\x00\x00\xff\x00\xff\x00":
                        raise OSError("Invalid PN532 I2C acknowledgment")
                    self.expect_ack = False
                    return frame
                size = (int.from_bytes(frame[5:7], "big") + 10
                        if frame[3:5] == b"\xff\xff" else frame[3] + 7)
                if frame[:3] != b"\x00\x00\xff" or size > length:
                    raise OSError("Invalid PN532 I2C response header")
                return frame[:size]
            if time.monotonic() >= deadline:
                raise TimeoutError(errno.ETIMEDOUT, "PN532 I2C ready timeout")
            time.sleep(0.005)


def ndef_preview(value):
    """Limit the decoded content by UTF-8 bytes, even for a UTF-16 Text record."""
    return value[:80].encode("utf-8")[:80].decode("utf-8", errors="backslashreplace")


def decode_record(record):
    """Run ndeflib's typed decoder after inspecting the original payload."""
    import ndef

    encoded = next(ndef.message_encoder([record]))
    return next(ndef.message_decoder(encoded))


def ndef_text(record):
    """Decode a well-known T payload, including writers that supply just the command."""
    data = record.data
    # Every ASCII command starts with a letter, setting the reserved status bit.
    # Treat the whole payload as text in that case, never a suffix of it.
    if data and data[0] & 0x40:
        return data.decode("ascii"), "raw ASCII (no status or language)"
    if data and data[0] == 0:
        return data[1:].decode("utf-8"), "language='' encoding=UTF-8"
    text = decode_record(record)
    return text.text, f"language={text.language!r} encoding={text.encoding}"


def ndef_command(octets):
    """Prefer a matching URI suffix, then an exact Text command in record order."""
    import ndef

    if not octets:
        NDEF_LOG.info("No records found, empty NDEF message")
        return None
    uri_match = text_match = None
    saw_uri = saw_text = False
    # Typed decoding can reject a T without a language header or recompress a URI,
    # losing the original payload length. Inspect the generic records first.
    for index, record in enumerate(ndef.message_decoder(octets, known_types={}), 1):
        absolute = (not record.type.startswith(("urn:nfc:wkt:", "urn:nfc:ext:"))
                    and re.match(r"^[A-Za-z][A-Za-z0-9+.\-]*:", record.type))
        if index <= NDEF_RECORD_LOG_LIMIT:
            # An absolute URI is itself the type field. Respect the preview policy below.
            kind = "absolute URI" if absolute else ndef_preview(record.type)
            NDEF_LOG.info("NDEF record %d type=%r id_bytes=%d payload_bytes=%d",
                          index, kind, len(record.name), len(record.data))
        elif index == NDEF_RECORD_LOG_LIMIT + 1:
            NDEF_LOG.info("NDEF record log limit reached, scanning remaining records")
        if record.type == "urn:nfc:wkt:T":
            text, fields = ndef_text(record)
            if not saw_text:
                NDEF_LOG.info("NDEF TEXT record found, %s, first 80 bytes %r", fields, ndef_preview(text))
                saw_text = True
            if text_match is None:
                folded = text.casefold()
                if folded in NDEF_COMMANDS:
                    text_match = folded
            continue
        if record.type == "urn:nfc:wkt:U":
            uri = decode_record(record).iri
        elif absolute:
            # In an absolute-URI (TNF 3) record the URI is the type field.
            uri = record.type
        else:
            continue
        if uri_match is None:
            folded = uri.casefold()
            uri_match = next((name for name in NDEF_COMMANDS if folded.endswith(name)), None)
            if not saw_uri and uri_match is None:
                NDEF_LOG.info("NDEF URI/URL record found, no match for first URI, first 80 bytes %r", ndef_preview(uri))
            saw_uri = True
    command = uri_match or text_match
    if command:
        NDEF_LOG.info("NDEF %s matched command %r", "URI/URL" if uri_match else "TEXT", command)
    else:
        NDEF_LOG.info("NDEF scan complete, no matching command")
    return command


def target_uid(target):
    if target is None:
        return None
    if target.sdd_res is not None:
        return target.sdd_res if len(target.sdd_res) in (4, 7, 10) else None
    # Type 1 (Topaz/Jewel) returns two Header ROM bytes followed by its UID.
    rid = target.rid_res
    if rid and len(rid) == 6 and rid[0] >> 4 == 1:
        return rid[2:6]
    return None


def retry_type2(tag):
    """Distinguish an unreadable Type 2 header from an absent NDEF mapping."""
    from nfc.tag import TagCommandError

    # nfcpy returns None both for failed READs and for missing NDEF mappings.
    try:
        # Never log the manufacturer pages, which include the card UID.
        magic, version, size, access = tag.read(0)[12:16]
    except TagCommandError as error:
        NDEF_LOG.info("NDEF Type 2 header read failed (code %d)", error.errno)
        return NDEF_INCOMPLETE
    if magic != 0xe1:
        NDEF_LOG.info("Type 2 tag missing NDEF capability container")
    elif version >> 4 != 1:
        NDEF_LOG.info("NDEF Type 2 unsupported mapping version 0x%02x", version)
        return NDEF_INCOMPLETE
    elif not size:
        NDEF_LOG.info("NDEF Type 2 mapping declares zero capacity")
    elif access >> 4:
        NDEF_LOG.info("NDEF Type 2 mapping does not permit public reads")
        return NDEF_INCOMPLETE
    else:
        message = tag.ndef
        if message is None:
            NDEF_LOG.info("NDEF Type 2 retry found no readable message in the %d-byte data area", size * 8)
            return NDEF_INCOMPLETE
        return message
    return None


class NdefReader:
    def read_uid(self):
        import nfc

        try:
            return target_uid(self.frontend.sense(nfc.clf.RemoteTarget("106A")))
        except IndexError:
            # A truncated target can be rejected inside nfcpy before sense returns.
            LOG.info("Incomplete Type A target response at %s", self.source)
            return None

    def _ndef_target(self, uid, *, retry=False):
        import nfc

        # Identity lookup runs concurrently. Select the original UID again so
        # a quick card swap cannot lend another tag's records to this tap.
        # For a retry, repeat the original poll without a UID filter, but
        # still require an exact UID match before using the new selection.
        target = self.frontend.sense(nfc.clf.RemoteTarget("106A", sel_req=None if retry else uid))
        selected = target_uid(target)
        if selected != uid:
            NDEF_LOG.info("NDEF skipped at %s (%s)", self.source,
                          "different card" if selected else "card no longer present or incomplete response")
            return None
        sak, atqa = target.sel_res, target.sens_res
        NDEF_LOG.info("NDEF %starget SAK=%s ATQA=%s UID length=%d", "retry " if retry else "",
                      "0x" + sak.hex() if sak and len(sak) == 1 else "unavailable",
                      "0x" + atqa[::-1].hex() if atqa and len(atqa) == 2 else "unavailable", len(uid))
        return target

    def read_command(self, uid):
        import ndef
        import nfc
        from nfc.tag.tt2 import Type2Tag
        from struct import error as StructError

        try:
            for retry in (False, True):
                target = self._ndef_target(uid, retry=retry)
                if target is None:
                    return NDEF_INCOMPLETE
                # nfcpy would classify Classic cards as Type2Tag. Check the
                # fresh selection every time, including after a failed read.
                if target.sel_res in (b"\x08", b"\x18", b"\x88") and len(uid) in (4, 7):
                    octets = read_classic_ndef(self.frontend.device.chipset, uid, target.sel_res[0])
                    return ndef_command(octets) if octets is not None else NDEF_INCOMPLETE
                if retry:
                    if target.sel_res != b"\x00":
                        NDEF_LOG.info("NDEF Type 2 retry skipped, tag type changed")
                        return NDEF_INCOMPLETE
                    # Skip optional vendor probes on the second pass.
                    tag = Type2Tag(self.frontend, target)
                    message = retry_type2(tag)
                    if message is None or message is NDEF_INCOMPLETE:
                        return message
                else:
                    tag = nfc.tag.activate(self.frontend, target)
                    if tag is None:
                        NDEF_LOG.info("NDEF unavailable at %s (tag activation failed)", self.source)
                        return NDEF_INCOMPLETE
                    message = tag.ndef
                    if message is None and target.sel_res == b"\x00":
                        NDEF_LOG.info("NDEF unavailable on %s, polling again once", type(tag).__name__)
                        continue
                    if message is None:
                        NDEF_LOG.info("Found no NDEF data on %s", type(tag).__name__)
                        return None
                if not message.is_readable:
                    NDEF_LOG.info("NDEF data on %s is not readable", type(tag).__name__)
                    return NDEF_INCOMPLETE
                return ndef_command(message.octets)
        except (ndef.DecodeError, nfc.tag.TagCommandError, nfc.clf.CommunicationError,
                ValueError, IndexError, StructError) as error:
            NDEF_LOG.info("Unreadable NDEF at %s (%s)", self.source, type(error).__name__)
        return NDEF_INCOMPLETE


class I2cReader(NdefReader):
    def __init__(self, bus, address):
        import fcntl
        from nfc import ContactlessFrontend
        from nfc.clf.pn532 import Chipset, Device

        self.source = f"local PN532 I2C {bus}@0x{address:02x}"
        self.device = open(bus, "r+b", buffering=0)
        try:
            fcntl.ioctl(self.device.fileno(), 0x0703, address)  # Linux I2C_SLAVE, 7-bit address
            # Addressing the chip wakes it. Some breakouts NACK the first transaction.
            try:
                self.device.read(1)
            except OSError:
                time.sleep(0.01)
                self.device.read(1)
            self.chip = Chipset(I2cTransport(self.device), LOG)
            self.chip.sam_configuration("normal")
            version = self.chip.get_firmware_version()
            if len(version) != 4 or version[0] != 0x32:
                raise OSError("Firmware did not identify a PN532")
            self.frontend = ContactlessFrontend()
            self.frontend.device = Device(self.chip, LOG)
            self.frontend.device._path = self.source  # nfcpy's built-in transport discovery supplies this
        except Exception:
            self.device.close()
            raise

    def read_uid(self):
        self.chip.rf_configuration(0x01, b"\x02")  # cycle the field to sense a held card again
        response = self.chip.in_list_passive_target(1, 0, b"")
        if response is None:
            # A REQA left in the FIFO means an empty field. If the card
            # answered without anticollision, use nfcpy's Jewel/RID polling.
            return None if self.chip.read_register("CIU_FIFOData") == 0x26 else super().read_uid()
        if len(response) < 4 or response[3] not in (4, 7, 10) or len(response) < 4 + response[3]:
            raise OSError("Invalid PN532 Type A UID length")
        return response[4:4 + response[3]]

    def close(self):
        try:
            self.frontend.close()
        finally:
            self.device.close()


class SerialReader(NdefReader):
    def __init__(self, port):
        import nfc

        tty = Path(port).resolve(strict=True).name
        if not tty.startswith("tty"):
            raise OSError(f"{port} does not resolve to a UART")
        self.source = f"local PN532 UART {port}"
        self.frontend = nfc.ContactlessFrontend("tty:" + tty[3:] + ":pn532")

    def close(self):
        self.frontend.close()


def discover_reader(settings):
    """Return an open reader and the provisioning result for the operator log."""
    from nfc.clf import Error
    from nfc.clf.pn532 import Chipset

    failures = []
    if Path(settings.i2c_bus).exists():
        for address in settings.i2c_addresses:
            try:
                reader = I2cReader(settings.i2c_bus, address)
            except (OSError, Chipset.Error) as error:
                failures.append(f"{settings.i2c_bus}@0x{address:02x} ({error})")
            else:
                return reader, f"PN532 ready on {reader.source}"
    else:
        failures.append(f"I2C adapter {settings.i2c_bus} unavailable")
    try:
        reader = SerialReader(settings.nfc_port)
    except (OSError, Error, Chipset.Error) as error:
        failures.append(f"UART {settings.nfc_port} ({error})")
        return None, "No PN532 found. Running MQTT-only. " + ", ".join(failures)
    return reader, f"PN532 ready on {reader.source} after I2C probe: " + ", ".join(failures)


class CardPresence:
    """Require an observed removal so a stationary card cannot cycle the display."""
    def __init__(self):
        self.held = None
        self.last_seen = 0

    def observe(self, uid, at):
        if uid is None:
            if at - self.last_seen >= 0.25:
                self.held = None
            return None
        self.last_seen = at
        if uid == self.held:
            return None
        self.held = uid
        return uid


def read_nfc(settings, emit, stop):
    from nfc.clf import Error
    from nfc.clf.pn532 import Chipset

    presence = CardPresence()
    previous = None
    while not stop.is_set():
        reader, report = discover_reader(settings)
        if report != previous:
            LOG.log(logging.INFO if reader else logging.WARNING, "%s", report)
            previous = report
        if reader:
            try:
                with closing(reader):
                    emit("reader_connected", True)
                    request = None
                    while not stop.is_set():
                        next_poll = time.monotonic() + UID_POLL_SECONDS
                        raw = reader.read_uid()
                        at = time.monotonic()
                        uid = raw.hex().upper() if raw else None
                        if presence.observe(uid, at):
                            request = Event()
                            emit("local_card", uid, at, reader.source, request)
                        if presence.held is None and request is not None:
                            emit("card_removed", request)
                            request = None
                        if uid and request is not None:
                            # Read authorized NDEF immediately, within the same polling period.
                            if request.wait(max(0, next_poll - time.monotonic())):
                                command = reader.read_command(raw)
                                # A blank or unreadable tag is a completed, rejected tap.
                                emit("card_command", uid, request, command)
                                request = None
                        stop.wait(max(0, next_poll - time.monotonic()))
            except (OSError, Error, Chipset.Error) as error:
                LOG.warning("%s disconnected (%s). Probing again.", reader.source, error)
                previous = None
            finally:
                emit("reader_connected", False)
        stop.wait(3)
