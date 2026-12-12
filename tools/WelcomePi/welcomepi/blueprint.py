"""Floor-relative camera and native Pillow map operations for the HDMI tool tour."""
from functools import lru_cache
from math import cos, pi, sin
from pathlib import Path
from xml.etree import ElementTree

from PIL import Image, ImageDraw, ImageOps

from .discovery import FLOORS, FULL
from .occupancy import raster
from .tool_card import GOLD, INK, WHITE, emblem, star, tint
from .typography import fit, font


BLUE = "#06152e"
CYAN = "#80e4ff"


def grid(size):
    w, h = size
    image = Image.new("RGB", size, BLUE)
    draw = ImageDraw.Draw(image)
    for x in range(0, w, 24):
        draw.line((x, 0, x, h), "#14375a" if x % 120 == 0 else "#0d2849")
    for y in range(0, h, 24):
        draw.line((0, y, w, y), "#14375a" if y % 120 == 0 else "#0d2849")
    return image


@lru_cache(maxsize=3)
def lines(floor):
    if floor not in FLOORS:
        raise ValueError("Unknown floor")
    root = ElementTree.parse(Path(__file__).with_name(f"floor-{floor}.svg")).getroot()
    _, _, width, height = map(float, root.attrib["viewBox"].split())
    plan = raster(root, 1800, round(1800 * height / width))
    white = Image.new("L", plan.size, 255)
    white.paste(plan.convert("L"), mask=plan.getchannel("A"))
    return ImageOps.invert(white)


def layer(tool, ink):
    base = grid(ink.size)
    base.paste("#b3ebff", (0, 0, *ink.size), ink)
    lit = grid(ink.size)
    draw = ImageDraw.Draw(lit)

    def mark(shape, color, outline):
        points = [(round(x * ink.width / 100), round(y * ink.height / 100)) for x, y in shape]
        if len(points) > 2:
            draw.polygon(points, fill=color)
            draw.line(points + points[:1], fill=outline, width=5, joint="curve")
        else:
            x, y = points[0]
            draw.ellipse((x - 18, y - 18, x + 18, y + 18), color, outline, 4)

    for shape in tool.place.areas:
        mark(shape, tint(tool.color, .32), tool.color)
    if len(tool.place.target) > 2:
        mark(tool.place.target, tint(tool.color, .68), GOLD)
    for x in range(0, ink.width, 24):
        draw.line((x, 0, x, ink.height), "#163658")
    for y in range(0, ink.height, 24):
        draw.line((0, y, ink.width, y), "#163658")
    lit.paste("#c6f2ff", (0, 0, *ink.size), ink)
    return base, lit


def ease(t):
    t = max(0, min(1, t))
    return t * t * (3 - 2 * t)


def mix(a, b, t):
    return tuple(x + (y - x) * t for x, y in zip(a, b))


def layout(size):
    w, h = size
    margin = max(5, min(w, h) // 48)
    if w >= h:
        cw = min(w - margin * 2, round((h - 2 * margin) * .77))
        ch = h - margin * 2
        split = w - cw - 2 * margin
        map_size = (split, h)
        pos = (w - margin - cw, margin)
    else:
        cw = min(w - margin * 2, round((h - 2 * margin) * .55))
        ch = round(cw / .77)
        split = h - ch - 2 * margin
        map_size = (w, split)
        pos = ((w - cw) // 2, h - ch - margin)
    if cw < 322 or split < 190:
        # The full-screen map already showed the location before the reveal.
        ch = min(h - 2 * margin, round((w - 2 * margin) / .77))
        cw = min(w - 2 * margin, round(ch * .77))
        pos = ((w - cw) // 2, (h - ch) // 2)
        map_size = size
    return map_size, (cw, ch), pos


def bar_height(size):
    return round(max(11, min(24, round(min(size) / 25))) * 2.8)


def pulse(image, center, seconds):
    x, y = center
    radius = 24 + round(5 * sin(seconds * 2 * pi))
    draw = ImageDraw.Draw(image, "RGBA")
    for r in range(radius + 6, radius - 6, -2):
        draw.ellipse((x - r, y - r, x + r, y + r), fill=(255, 209, 51, 21))
    for r, color, width in ((radius, GOLD, 2), (15, INK, 4), (13, WHITE, 3)):
        draw.ellipse((x - r, y - r, x + r, y + r), outline=color, width=width)
    draw.ellipse((x - 8, y - 8, x + 8, y + 8), "#ffcc22", WHITE, 2)
    for dx, dy in ((1, 0), (0, 1), (-1, 0), (0, -1)):
        draw.line((x + 18 * dx, y + 18 * dy, x + 33 * dx, y + 33 * dy), WHITE, 2)


class Blueprint:
    def __init__(self, tool):
        self.tool = tool
        self.start, self.lit = layer(tool, lines(tool.place.floor))
        self.shop = tool.place.shop_box
        self.end = tool.place.box
        self.located = 7.5 if tool.place.target else 6

    def camera(self, elapsed):
        if elapsed < 6:
            return mix(FULL, self.shop, ease((elapsed - 4) / 2))
        return mix(self.shop, self.end, ease((elapsed - 6) / 1.5))

    def view(self, size, box, highlighted):
        # Fit the padded box without stretching the floor. Clip before resizing,
        # so a 15% pin never allocates an entire magnified floor.
        w, h = size
        src = self.lit if highlighted else self.start
        left, top, right, bottom = box
        zoom = min(w * 100 / (src.width * (right - left)), h * 100 / (src.height * (bottom - top)))
        sx, sy = zoom * src.width / 100, zoom * src.height / 100
        ox, oy = (w - sx * (left + right)) / 2, (h - sy * (top + bottom)) / 2
        region = (max(0, -ox / zoom), max(0, -oy / zoom),
                  min(src.width, (w - ox) / zoom), min(src.height, (h - oy) / zoom))
        x, y = max(0, round(ox)), max(0, round(oy))
        extent = (min(w, round(ox + sx * 100)) - x, min(h, round(oy + sy * 100)) - y)
        part = src.resize(extent, Image.Resampling.NEAREST, box=region)
        if part.size != size:
            canvas = grid(size)
            canvas.paste(part, (x, y))
            part = canvas
        marker = self.tool.place.marker
        center = (round(ox + marker[0] * sx), round(oy + marker[1] * sy)) if marker and highlighted else None
        return part, center

    def frame(self, size, box, highlighted=True, explore=False):
        w, h = size
        base = grid(size)
        unit = max(11, min(24, round(min(w, h) / 25)))
        y = bar_height(size)
        footer = y + (round(unit * 1.55) if explore else 0)
        view, center = self.view((w, h - y - footer), box, highlighted)
        base.paste(view, (0, y))
        if center:
            center = (center[0], center[1] + y)
        label = FLOORS.get(self.tool.place.floor, "Floor unavailable")
        draw = ImageDraw.Draw(base)
        draw.line((0, y - 1, w, y - 1), "#347397", 2)
        draw.line((0, h - footer, w, h - footer), "#347397", 2)
        draw.text((unit, y // 2), label, WHITE, font(unit + 3, True), anchor="lm")
        caption = self.tool.shop if highlighted else "Tool Discovery"
        available = w - round(font(unit + 3, True).getlength(label)) - unit * 3
        draw.text((w - unit, y // 2), fit(caption, font(unit, True), available),
                  GOLD, font(unit, True), anchor="rm")
        line = self.tool.place.status if highlighted else "Finding your next tool"
        draw.text((w // 2, h - footer + y // 2), line, CYAN, font(unit, True), anchor="mm")
        if explore and box != FULL and min(w, h) >= 300:
            # Keep an overview in the corner furthest from the target.
            iw = min(w // 3, (h - footer - y) // 2, 220)
            ih = round(iw * self.lit.height / self.lit.width)
            ox = 12 if center and center[0] > w / 2 else w - iw - 12
            oy = y + 12 if center and center[1] > (h - footer + y) / 2 else h - footer - ih - 12
            draw.rectangle((ox - 3, oy - 3, ox + iw + 2, oy + ih + 2), BLUE, CYAN, 1)
            base.paste(self.lit.resize((iw, ih), Image.Resampling.BOX), (ox, oy))
            a, b, c, d = box
            draw.rectangle((ox + iw * a / 100, oy + ih * b / 100, ox + iw * c / 100, oy + ih * d / 100),
                           outline=GOLD, width=2)
        if explore:
            draw.text((w // 2, h - unit), "Tap your member fob for a copy in Slack",
                      WHITE, font(round(unit * .86)), anchor="mm")
        return base, center


def notice(size, label, success=False):
    w, h = size
    side = min(w, h)
    base = grid(size)
    draw = ImageDraw.Draw(base)
    cx, cy = w // 2, round(h * .42)
    if success:
        for i in range(24):
            a = i * pi / 12
            draw.polygon([(cx, cy)] + [(cx + side * .29 * cos(a + offset), cy + side * .29 * sin(a + offset))
                                       for offset in (-.052, .052)], "#194574")
            if i % 2 == 0:
                star(draw, cx + side * .23 * cos(a), cy + side * .23 * sin(a),
                     side * .024, GOLD if i % 4 else WHITE)
    emblem(draw, cx, cy, side * (.15 if success else .11), "#32c3c6")
    draw.text((cx, round(h * (.88 if success else .8))), label, GOLD if success else WHITE,
              font(max(10, min(side // 14, w // 17)), True), anchor="mm")
    return base
