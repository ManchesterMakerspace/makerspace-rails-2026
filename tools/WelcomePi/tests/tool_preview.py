"""Offline synthetic previews and an opt-in real KMS commissioning run. No production connections."""
import argparse
from dataclasses import replace
from pathlib import Path
from threading import Event
import time
from unittest.mock import patch

from PIL import Image, ImageDraw
import qrcode

from welcomepi.app import Kiosk
from welcomepi.config import Settings
from welcomepi.discovery import Tool, Place
from welcomepi.display import Display
from welcomepi.tool_tour import Tour


def example(floor="1"):
    return Tool("demo", "Pottery Wheel", "Ceramics", "#19c7b7",
                Place(floor, (((8, 5), (38, 5), (38, 36), (30, 36), (30, 43), (8, 43)),),
                      ((32, 33),)),
                "Shape clay into bowls, cups and vases on a variable-speed electric wheel. "
                "Use the foot pedal to control the speed as you throw.",
                "Bring a towel and wear clothes that can get muddy.", ("Ceramics Orientation",),
                (("Alexandra", "Bennett"),), (("Christopher", "Morgan"), ("Lee", "Tan")))


def artwork(tool):
    if tool.open:
        return qrcode.make("https://example.org/demo").convert("RGB"), True
    # A hand-drawn stand-in for the gallery photo.
    image = Image.new("RGB", (960, 384), "#f4d9a7")
    draw = ImageDraw.Draw(image)
    for i in range(0, 960, 96):
        draw.line((i, 0, i, 384), "#e7c489", 2)
    for y in (72, 168, 264):
        draw.line((0, y, 960, y), "#e7c489", 2)
    draw.rectangle((0, 267, 960, 384), "#77bcbf")
    draw.ellipse((183, 268, 782, 365), "#358498")
    draw.rounded_rectangle((245, 202, 715, 314), 38, "#115273")
    draw.rounded_rectangle((244, 172, 716, 278), 41, "#2586a0")
    for y, fill in ((153, "#092e49"), (131, "#dce7d7"), (125, "#fcfff1")):
        draw.ellipse((222, y, 738, y + 130), fill)
    for i in range(5):
        draw.ellipse((250 + i * 31, 135 + i * 7, 710 - i * 31, 242 - i * 7), outline="#a7ccca", width=3)
    for y in range(182, 34, -1):
        r = round(70 + .35 * (y - 34) - .005 * (y - 82) ** 2)
        draw.ellipse((480 - r, y - 13, 480 + r, y + 13), "#bd4a25", "#ee8d45" if y % 18 == 0 else None)
    draw.ellipse((402, 16, 558, 57), "#f89f60")
    draw.ellipse((415, 23, 545, 50), "#7d321e")
    return image, False


class Preview:
    output = None
    lost_signal = False

    def __init__(self, size):
        self.output = self
        self.size = size

    def present(self, image):
        self.image = image.copy()

    def present_strip(self, image, position):
        self.image.paste(image, position)

    def probe(self, at, sleeping=False):
        return False

    def close(self):
        pass

    def disable(self):
        pass


def simulate(directory, size, tool, filename):
    display = Preview(size)
    now = 0
    settings = Settings.load({"MLAB_URI": "unused", "LEDGER_URI": "unused", "MQTT_HOST": "unused"})
    k = Kiosk(settings, None, None, display, clock=lambda: now)
    try:
        with patch("welcomepi.tool_tour.load", return_value=[tool]), \
                patch("welcomepi.tool_tour.illustration", return_value=artwork(tool)):
            k.screen.show_information("tool", "CC", now)
            tour = k.tour = Tour(k)
            for now in (0, 0, 0, 2, 5, 6.6, 7.5, 12.5, 13, 14):
                if tour.job:
                    tour.job.result()
                tour.tick(now)
                tour.paint(display, now)
            assert tour.shown is not None
            display.image.save(directory / filename)
    finally:
        k.close()


def previews(directory):
    directory.mkdir(parents=True, exist_ok=True)
    tool = example()
    simulate(directory, (1280, 720), tool, "landscape.png")
    simulate(directory, (720, 1280), replace(tool, open=True, prerequisites=(), annotation="",
                                           approvers=(), place=replace(tool.place, approximate=True)), "portrait.png")
    simulate(directory, (800, 480), replace(tool, tool_out=True, description=(tool.description + " ") * 4),
             "crowded.png")


def memory():
    status = Path("/proc/self/status")
    if not status.exists():
        return "RSS unavailable"
    return " ".join(row.strip() for row in status.read_text().splitlines() if row.startswith(("VmRSS:", "VmHWM:")))


def benchmark(display, size, repeats):
    settings = Settings.load({"MLAB_URI": "unused", "LEDGER_URI": "unused", "MQTT_HOST": "unused"})
    k = Kiosk(settings, None, None, display)
    try:
        if isinstance(display, Display):
            display.probe(time.monotonic())
        if not display.output or display.output.size != size:
            raise RuntimeError("Connect HDMI and set the active output to 1280 by 720")
        rows = [replace(example(("1", "2", "B")[i % 3]), key=str(i)) for i in range(repeats + 1)]
        k.screen.show_information("tool", "CC", k.clock())
        with patch("welcomepi.tool_tour.load", return_value=rows), \
                patch("welcomepi.tool_tour.illustration", return_value=artwork(rows[0])):
            tour = k.tour = Tour(k)
            completed = frames = 0
            passed = True
            while True:
                at = k.clock()
                if not tour.tick(at) or tour.mode == "unavailable":
                    raise RuntimeError("Failed to prepare synthetic tour")
                if at >= tour.due:
                    tour.paint(display.output, at)
                    if tour.mode == "tour" and tour.started is not None:
                        elapsed = at - tour.started
                        if 2 <= elapsed < 7.5:
                            frames += 1
                        if completed == repeats and elapsed >= 5:
                            break
                        if tour.shown is not None:
                            fps = frames / 5.5
                            pop_fps = pop_frames / (tour.shown - tour.reveal)
                            print(f"{size} tour {completed + 1}   pulse/zoom {fps:.1f} fps   "
                                  f"reveal {pop_fps:.1f} fps   {memory()}", flush=True)
                            passed &= fps >= 8 and pop_fps >= 8
                            completed += 1
                            frames = 0
                            tour.advance(k.clock())
                        elif tour.reveal is None:
                            pop_frames = 0
                        else:
                            pop_frames += 1
                time.sleep(k.wait_seconds())
        # Interrupt the next zoom through the real warm-directory and greeting path.
        k.directory.update("members", "insert", dict(_id=1, firstname="Demo", status="activeMember",
                                                      expirationTime=round((time.time() + 60) * 1000)))
        k.directory.update("cards", "insert", dict(_id=2, member_id=1, validity="activeMember", uid="AA"))
        k.trusted, k.next_snapshot = True, k.clock() + 60
        start = k.clock()
        k.handle(("local_card", "AA", start, "simulated PN532", Event()))
        k.paint(k.clock(), k.wall())
        ms = (k.clock() - start) * 1000
        if k.screen.welcome_presented_at is None:
            raise RuntimeError("Warm greeting was not presented")
        print(f"{size} synthetic warm fob to first greeting {ms:.1f} ms", flush=True)
        return passed and ms <= 500
    finally:
        k.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--previews", type=Path)
    mode.add_argument("--hdmi", action="store_true", help="Take over the Pi's KMS display during commissioning")
    mode.add_argument("--desktop", action="store_true", help="Offscreen timing smoke test only")
    parser.add_argument("--repeats", type=int, default=6)
    args = parser.parse_args()
    if args.previews:
        previews(args.previews)
    else:
        passed = True
        for setting, size in (("normal", (1280, 720)), ("left", (720, 1280))):
            passed &= benchmark(Display(setting) if args.hdmi else Preview(size), size, max(1, args.repeats))
        raise SystemExit(0 if passed else 1)
