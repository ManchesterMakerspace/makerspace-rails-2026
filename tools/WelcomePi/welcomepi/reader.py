"""PN532 discovery, Type A card scans and read-only NDEF commands on I2C or UART."""
from contextlib import closing
import errno
import logging
from pathlib import Path
import re
from threading import Event
import time

from .state import INFORMATION_TITLES


LOG = logging.getLogger(__name__)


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


def ndef_command(octets):
    """Choose the first matching URI, or the first matching text on a text-only tag."""
    import ndef

    uris, texts = [], []
    types = {"urn:nfc:wkt:U": ndef.UriRecord, "urn:nfc:wkt:T": ndef.TextRecord}
    for record in ndef.message_decoder(octets, known_types=types):
        if isinstance(record, ndef.UriRecord):
            uris.append(record.iri)
        elif isinstance(record, ndef.TextRecord):
            texts.append(record.text)
        elif (not record.type.startswith(("urn:nfc:wkt:", "urn:nfc:ext:"))
              and re.match(r"^[A-Za-z][A-Za-z0-9+.\-]*:", record.type)):
            # In an absolute-URI (TNF 3) record the URI is the type field.
            uris.append(record.type)
    for value in uris or texts:
        folded = value.casefold()
        for command in (*INFORMATION_TITLES, "wild"):
            if folded.endswith(command):
                return command
    return None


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


class NdefReader:
    def read_uid(self):
        import nfc

        try:
            return target_uid(self.frontend.sense(nfc.clf.RemoteTarget("106A")))
        except IndexError:
            # A truncated target can be rejected inside nfcpy before sense returns.
            LOG.info("Incomplete Type A target response at %s", self.source)
            return None

    def read_command(self, uid):
        import ndef
        import nfc
        from struct import error as StructError

        # Identity lookup runs concurrently. Select the original UID again so
        # a quick card swap cannot lend another tag's records to this tap.
        try:
            target = self.frontend.sense(nfc.clf.RemoteTarget("106A", sel_req=uid))
            if target_uid(target) != uid:
                return None
            tag = nfc.tag.activate(self.frontend, target)
            message = tag.ndef if tag is not None else None
            if message is not None and message.is_readable:
                return ndef_command(message.octets)
        except (ndef.DecodeError, nfc.tag.TagCommandError, nfc.clf.CommunicationError,
                ValueError, IndexError, StructError) as error:
            LOG.info("Unreadable NDEF at %s (%s)", self.source, type(error).__name__)
        return None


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
                        raw = reader.read_uid()
                        at = time.monotonic()
                        uid = raw.hex().upper() if raw else None
                        if presence.observe(uid, at):
                            request = Event()
                            emit("local_card", uid, at, reader.source, request)
                        if uid and request is not None:
                            if request.wait(0.08):
                                command = reader.read_command(raw)
                                if command:
                                    emit("card_command", uid, request, command)
                                request = None
                        else:
                            if presence.held is None:
                                request = None
                            stop.wait(0.08)
            except (OSError, Error, Chipset.Error) as error:
                LOG.warning("%s disconnected (%s). Probing again.", reader.source, error)
                previous = None
            finally:
                emit("reader_connected", False)
        stop.wait(3)
