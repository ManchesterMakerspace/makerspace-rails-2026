#!/usr/bin/python3 -EsB
"""Report the selected WelcomePi HDMI display and optionally change its next boot mode."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

if __package__:
    from . import configure_boot as boot
else:
    import configure_boot as boot


ENV = Path("/etc/welcomepi.env")
DRM = Path("/sys/class/drm")
FIRMWARE = Path("/boot/firmware")
LOCK = Path("/run/lock/welcomepi-setup.lock")
PORTS = {"0": "HDMI-A-1", "1": "HDMI-A-2"}


class SelectionError(ValueError):
    """No unambiguous HDMI port to inspect or configure."""


def warn(message):
    print(f"WARNING: {message}", file=sys.stderr)


def configured_port():
    # Never source the service environment or include its contents in diagnostics.
    try:
        lines = ENV.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        warn(f"Cannot read {ENV}. Automatic selection requires exactly one connected HDMI display.")
        return None
    port = "auto"
    for line in lines:
        name, equals, value = line.partition("=")
        if equals and name.strip() == "WELCOMEPI_HDMI_PORT":
            port = value.strip()
            if len(port) >= 2 and port[0] in ("'", '"') and port[-1] == port[0]:
                port = port[1:-1]
    if port != "auto" and port not in PORTS:
        raise SelectionError("WELCOMEPI_HDMI_PORT must be auto, 0 or 1.")
    return port


def select_display(board, override):
    port = override if override is not None else configured_port()
    ports = {"0": PORTS["0"]} if board == "pi0w" else PORTS
    if port in PORTS and port not in ports:
        raise SelectionError("The Pi Zero W has only HDMI0.")
    connected = []
    for number, name in ports.items():
        if port in PORTS and number != port:
            continue
        for path in sorted(DRM.glob(f"card*-{name}")):
            try:
                if (path / "status").read_text().strip() == "connected":
                    connected.append((number, path))
            except OSError:
                warn(f"Cannot read {path.name} status.")
    if port is None and len(connected) != 1:
        raise SelectionError("Cannot determine the HDMI display. Specify --hdmi-port 0 or 1.")
    if connected:
        return connected[0]
    # A fixed socket or the Zero's only output is known even before KMS starts.
    if port in ports or board == "pi0w":
        return ("0" if board == "pi0w" else port), None
    raise SelectionError("No connected HDMI display. Connect a monitor or specify --hdmi-port 0 or 1.")


def parse_edid(report):
    # Only the -n and -p summaries describe native/preferred dimensions. The long
    # list of supported timings may include resolutions larger than the panel.
    native, preferred = set(), set()
    section = None
    for line in report.splitlines():
        if line.startswith("Native Video Resolution"):
            section = native
        elif line.startswith("Preferred Video Timing"):
            section = preferred
        elif not line.startswith(" "):
            section = None
        elif section is not None:
            match = re.search(r"\b([1-9]\d*)x([1-9]\d*)\b", line)
            if match:
                section.add((int(match[1]), int(match[2])))
    if len(native) == 1:
        return native.pop(), "Native"
    if len(preferred) == 1 and (not native or preferred <= native):
        return preferred.pop(), "EDID preferred"
    raise ValueError("No unambiguous progressive native or preferred resolution in EDID.")


def panel_resolution(path):
    report = subprocess.run(["/usr/bin/edid-decode", "-n", "-p", str(path / "edid")],
                            capture_output=True, check=True, timeout=5, encoding="utf-8", errors="replace")
    return parse_edid(report.stdout)


def current_resolution(path):
    import pykms
    device, name = path.name.split("-", 1)
    card = pykms.Card("/dev/dri/" + device)
    connector = next((c for c in card.connectors if c.fullname == name), None)
    crtc = connector.get_current_crtc() if connector else None
    mode = crtc.mode if crtc else None
    if mode and mode.hdisplay and mode.vdisplay:
        return mode.hdisplay, mode.vdisplay
    return None


def report_display(port, path):
    print(f"HDMI{port} ({PORTS[port]})")
    if path is None:
        warn("No connected monitor detected on the selected output. Display resolutions unavailable.")
        return None, None
    panel = current = None
    try:
        panel, label = panel_resolution(path)
        if label != "Native":
            warn("No unique native resolution. Showing the monitor's preferred timing.")
        print(f"{label} resolution: {panel[0]}x{panel[1]}")
    except (OSError, ValueError, subprocess.SubprocessError):
        warn("Cannot determine native resolution. Check the monitor's EDID and edid-decode.")
    try:
        current = current_resolution(path)
    except (ImportError, OSError, RuntimeError, ValueError):
        pass
    if not current:
        warn("Cannot read the active HDMI mode. Check KMS access and whether the monitor is awake.")
    elif panel and current != panel:
        print(f"Current resolution: {current[0]}x{current[1]}")
    return panel, current


def run(board, action=None, override=None, *, install=False):
    try:
        port, path = select_display(board, override)
        panel, current = report_display(port, path)
        if not action:
            return 0 if panel and current else 1
        force_720 = action == "preferred" and board == "pi0w"
        mode = "1280x720@60" if force_720 else None
        changed = boot.configure(FIRMWARE, board, connector=PORTS[port], mode=mode, install=install)
    except (boot.ModeConflict, SelectionError) as error:
        warn(str(error))
        if not action:
            return 1
        warn("HDMI boot setting left unchanged.")
        if not install:
            return 1
        boot.configure(FIRMWARE, board)
        return 0
    print(f"Next boot on {PORTS[port]}: {mode or 'automatic (KMS)'}")
    target = (1280, 720) if force_720 else panel
    if target and current and target != current:
        warn("A reboot is required for the resolution change to take effect.")
    elif changed and (not target or not current):
        warn("Reboot to apply the boot configuration. The resolution change could not be verified.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--hdmi-port", choices=PORTS, help="select HDMI0 or HDMI1 for this invocation")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--use-welcomepi-preferred", dest="action", action="store_const", const="preferred",
                         help="use 720p60 on Zero W, automatic KMS selection on Pi 4B/5")
    actions.add_argument("--reset-to-native", dest="action", action="store_const", const="native",
                         help="remove the selected port's resolution override for automatic KMS selection")
    args = parser.parse_args(argv)
    try:
        board = boot.detect_board()
        if not args.action:
            return run(board, override=args.hdmi_port)
        if os.geteuid() != 0:
            parser.exit(1, "Run with sudo to change the boot resolution.\n")
        import fcntl
        with LOCK.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return run(board, args.action, args.hdmi_port)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    sys.exit(main())
