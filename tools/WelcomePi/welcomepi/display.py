"""One HDMI connector, two XRGB scanout buffers, and real KMS power control."""
import logging
import mmap
from pathlib import Path

from PIL import Image

from .config import HDMI_CONNECTORS, hdmi_connector
from .logs import HDMI_CABLE_LOG


LOG = logging.getLogger(__name__)
DRM_CLASS = Path("/sys/class/drm")
TRANSPOSE = {90: Image.Transpose.ROTATE_90, 180: Image.Transpose.ROTATE_180,
             270: Image.Transpose.ROTATE_270}


def orientation(setting, connector_name, panel, plane, cmdline, console):
    if setting != "auto":
        return {"normal": 0, "left": 90, "right": 270}[setting]
    # Linux DRM uses counterclockwise angles and adds the connector's boot
    # setting to its mounting property. fbcon, in contrast, counts clockwise.
    panel_angle = {0: 0, 1: 180, 2: 90, 3: 270}.get(panel, 0)
    for arg in cmdline.split():
        prefix = f"video={connector_name}:"
        if arg.startswith(prefix):
            for option in arg[len(prefix):].split(","):
                if option in ("rotate=0", "rotate=90", "rotate=180", "rotate=270"):
                    return (panel_angle + int(option.split("=")[1])) % 360
    if plane & 14:
        return {2: 90, 4: 180, 8: 270}.get(plane & 15, 0)
    return panel_angle or {"1": 270, "2": 180, "3": 90}.get(console, 0)


def read_text(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ""


def connected_outputs(port):
    connector = hdmi_connector(port) or "HDMI-*"
    statuses = sorted(DRM_CLASS.glob(f"card*-{connector}/status"))
    return (p.parent.name for p in statuses if read_text(p) == "connected")


def connected_hdmi(port):
    """Find the first connected sysfs output (cardN-connector) matching the setting."""
    return next(connected_outputs(port), None)


def scanout(card, connector, active):
    # A boot console can clone two connectors onto one CRTC. Move the kiosk
    # to its own CRTC before presenting or switching that CRTC into standby.
    occupied = {c.get_prop_value("CRTC_ID") for c in card.connectors if c.id != connector.id}
    candidates = ([active] if active else []) + connector.get_possible_crtcs()
    for crtc in candidates:
        if crtc.id in occupied:
            continue
        planes = {p.get_prop_value("CRTC_ID"): p for p in card.planes
                  if p.supports_crtc(crtc) and p.get_prop_value("type") == 1}
        plane = planes.get(crtc.id) or planes.get(0)
        if plane is not None:
            return crtc, plane
    raise OSError(f"No independent HDMI scanout available for {connector.fullname}")


class Output:
    def __init__(self, kms, card_path, name, setting):
        self.kms = kms
        self.card = kms.Card(card_path)
        self.conn = next((c for c in self.card.connectors if c.fullname == name and c.connected()), None)
        if self.conn is None:
            raise OSError("HDMI connector unavailable")
        active = self.conn.get_current_crtc()
        self.crtc, self.plane = scanout(self.card, self.conn, active)
        mode = active.mode if active else None
        if not mode or not mode.hdisplay or not mode.vdisplay:
            # DRM_MODE_TYPE_PREFERRED is bit 3. Older panels may mark no mode.
            mode = next((m for m in self.conn.get_modes() if m.type & 8), self.conn.get_default_mode())
        if not mode.hdisplay or not mode.vdisplay:
            raise OSError("HDMI has no usable mode")
        self.blob = mode.to_blob(self.card)
        panel = self.conn.get_prop_value("panel orientation") if self.conn.has_prop("panel orientation") else None
        self.has_rotation = self.plane.has_prop("rotation")
        plane_rotation = self.plane.get_prop_value("rotation") if self.has_rotation else 1
        self.angle = orientation(setting, name, panel, plane_rotation, read_text("/proc/cmdline"),
                                 read_text("/sys/class/graphics/fbcon/rotate"))
        w, h = mode.hdisplay, mode.vdisplay
        self.size = (h, w) if self.angle in (90, 270) else (w, h)
        self.frames = [kms.DumbFramebuffer(self.card, w, h, "XR24") for _ in range(2)]
        self.maps = [mmap.mmap(fb.fd(0), fb.stride(0) * h, access=mmap.ACCESS_WRITE) for fb in self.frames]
        self.back = 0
        self.active = False
        LOG.info("HDMI %s: %dx%d, rotation %d degrees CCW", name, w, h, self.angle)

    def present(self, image):
        if self.angle:
            image = image.transpose(TRANSPOSE[self.angle])
        fb = self.frames[self.back]
        self.maps[self.back][:] = image.tobytes("raw", "BGRX", fb.stride(0), 1)
        self.flip()
        self.last_patch = None

    def present_strip(self, image, position):
        x, y = position
        w, h = self.size
        if self.angle == 90:
            x, y = y, w - x - image.width
        elif self.angle == 180:
            x, y = w - x - image.width, h - y - image.height
        elif self.angle == 270:
            x, y = h - y - image.height, x
        if self.angle:
            image = image.transpose(TRANSPOSE[self.angle])
        dest = self.maps[self.back]
        region = (x, y, image.size)
        if self.last_patch != region:
            # The back buffer may still have a different page or the previous
            # marker, viewport or countdown. Seed it whenever the region changes.
            dest[:] = memoryview(self.maps[1 - self.back])
        stride = self.frames[self.back].stride(0)
        row_bytes = image.width * 4
        pixels = memoryview(image.tobytes("raw", "BGRX"))
        for row in range(image.height):
            start = (y + row) * stride + x * 4
            dest[start:start + row_bytes] = pixels[row * row_bytes:(row + 1) * row_bytes]
        self.flip()
        self.last_patch = region

    def flip(self):
        fb = self.frames[self.back]
        req = self.kms.AtomicReq(self.card)
        if not self.active:
            req.add(self.conn, "CRTC_ID", self.crtc.id)
            req.add(self.crtc, {"MODE_ID": self.blob.id, "ACTIVE": 1})
            if self.conn.has_prop("link-status"):
                req.add(self.conn, "link-status", 0)  # DRM_MODE_LINK_STATUS_GOOD
        req.add_plane(self.plane, fb, self.crtc)
        if self.has_rotation:
            req.add(self.plane, "rotation", 1)  # Pillow owns the transform.
        if req.commit_sync(allow_modeset=not self.active):
            raise OSError("Cannot present HDMI frame")
        self.active = True
        self.back = 1 - self.back

    def standby(self):
        # Atomic DPMS keeps the route and mode reserved while the CRTC sleeps.
        # Set both explicitly in case the monitor first connected during sleep.
        req = self.kms.AtomicReq(self.card)
        req.add(self.conn, "CRTC_ID", self.crtc.id)
        req.add(self.crtc, {"ACTIVE": 0, "MODE_ID": self.blob.id})
        if req.commit_sync(allow_modeset=True):
            raise OSError("Cannot put HDMI output in standby")
        self.active = False

    def disable(self):
        req = self.kms.AtomicReq(self.card)
        req.add(self.plane, {"FB_ID": 0, "CRTC_ID": 0})
        req.add(self.conn, "CRTC_ID", 0)
        req.add(self.crtc, {"ACTIVE": 0, "MODE_ID": 0})
        if req.commit_sync(allow_modeset=True):
            raise OSError("Cannot disable HDMI output")
        self.active = False

    def close(self):
        for mapping in self.maps:
            mapping.close()


class Display:
    def __init__(self, setting, hdmi_port="auto"):
        import pykms
        self.kms = pykms
        self.setting = setting
        self.hdmi_port = hdmi_port
        self.expected_connector = hdmi_connector(hdmi_port)
        self.missing_connectors = set()
        self.was_asleep = False
        self.output = self.port = None
        self.lost_signal = False
        self.next_probe = 0

    def port_label(self, name):
        prefix = "Preferred " if self.hdmi_port != "auto" else ""
        for port, connector in HDMI_CONNECTORS.items():
            if name == connector:
                return f"{prefix}HDMI{port} ({name})"
        return name

    def report_cables(self, outputs, suppress_loss):
        connected = {p.split("-", 1)[1] for p in outputs}
        for name in sorted(self.missing_connectors & connected):
            HDMI_CABLE_LOG.info("%s HDMI cable connection restored.", self.port_label(name))
            self.missing_connectors.remove(name)
        name = self.expected_connector
        if name and not suppress_loss and name not in connected and name not in self.missing_connectors:
            HDMI_CABLE_LOG.warning("%s is disconnected. Check the HDMI cable and monitor power.", self.port_label(name))
            self.missing_connectors.add(name)

    def probe(self, at, *, sleeping=False):
        if self.output and sleeping:
            self.was_asleep = True
        if at < self.next_probe:
            return False
        self.next_probe = at + 2
        outputs = list(connected_outputs(self.hdmi_port))
        # Monitors can deassert hotplug in standby. Allow one polling interval
        # on wake before reporting a loss or handing the kiosk to another port.
        keep_port = self.output is not None and (self.was_asleep or sleeping)
        self.was_asleep = sleeping
        self.report_cables(outputs, suppress_loss=keep_port)
        port = next(iter(outputs), None)
        if keep_port:
            port = self.port if self.port in outputs else None
            if port is None:
                self.lost_signal = True
                return False
        if port is None and self.lost_signal:
            # Keep the stored mode available for a monitor that is slow to wake.
            return False
        if self.port == port and not self.lost_signal:
            return False
        self.close()
        if port:
            device, name = port.split("-", 1)
            self.output = Output(self.kms, "/dev/dri/" + device, name, self.setting)
            self.port = port
            self.expected_connector = name
        return True

    def retry(self):
        if self.output and not self.output.active:
            # A sleeping sink can reject the wake frame before raising hotplug.
            # Keep its mode for another attempt, and reopen when detected again.
            self.lost_signal = True
        else:
            self.close()

    def close(self):
        if self.output:
            self.output.close()
        self.output = self.port = None
        self.lost_signal = False
