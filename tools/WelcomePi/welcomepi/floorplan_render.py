"""HDMI-only room masks, floor outlines and camera overlays."""
from dataclasses import dataclass
from functools import lru_cache
from subprocess import SubprocessError

from PIL import Image, ImageColor, ImageDraw, ImageOps

from .occupancy import raster
from .render import drawable_size
from .typography import font


INK = "#163542"
PAPER = "#e4eeed"


@dataclass
class Zone:
    points: list
    box: tuple
    mask: Image.Image


def layout(artwork, width, height):
    view = artwork.portrait if height > width else artwork.landscape
    return render_layout(view, width, height)


@lru_cache(maxsize=1)
def render_layout(view, width, height):
    left, top, w, h = view.bounds
    scale = min(width / w, height / h) * .96

    def px(units):
        return round(units * scale)

    def position(x, y):
        return px(x - left), px(y - top)

    size = (max(1, px(w)), max(1, px(h)))
    base = Image.new("RGB", size, PAPER)
    ink = Image.new("RGBA", size)
    drawing = ImageDraw.Draw(ink)
    zones, labels = {}, []
    for room in view.rooms:
        points = [position(x, y) for x, y in room.points]
        xs, ys = zip(*points)
        x, y = min(xs), min(ys)
        box = (x, y, max(xs) + 1, max(ys) + 1)
        mask = Image.new("L", (box[2] - x, box[3] - y))
        ImageDraw.Draw(mask).polygon([(u - x, v - y) for u, v in points], 255)
        zones[room.name] = Zone(points, box, mask)
        base.paste("white", box, mask)
        if room.label:
            point = max(9, px(room.font_size) if room.font_size else round(min(width, height) * .03))
            point = min(point, mask.height)
            while point > 8 and font(point, True).getlength(room.label) > mask.width * .90:
                point -= 1
            labels.append((position(*room.center), room.label, font(point, True)))

    # The SVG tree was captured at boot, including walls and annotations.
    try:
        ink.alpha_composite(raster(view.svg, *size))
    except (OSError, SubprocessError):
        for zone in zones.values():
            drawing.polygon(zone.points, outline=INK, width=max(1, round(min(size) * .002)))
    for center, label, face in labels:
        drawing.text(center, label, fill=INK, font=face, anchor="mm",
                     stroke_width=max(1, round(face.size / 12)), stroke_fill="white")

    return base, ink, zones, scale, position(*view.hint) if view.hint else None


def draw_floorplan(size, insets, plan, photos, at):
    width, height = drawable_size(size, insets)
    base, ink, zones, scale, hint = layout(plan.artwork, width, height)
    colors = base.copy()
    active = {}
    for room, lamp in plan.lamps.items():
        if lamp.color:
            zone = zones[room]
            color = tuple(round(255 + (v - 255) * lamp.opacity / 100) for v in ImageColor.getrgb(lamp.color))
            colors.paste(color, zone.box, zone.mask)
            active[room] = color
    frame = colors.copy()
    if photos:
        layers = sorted(plan.layers.values(), key=lambda layer: layer[0].key)
        for shot, image in layers:
            zone = zones[shot.room]
            if image is None:
                tile = colors.crop(zone.box)
            else:
                tile = ImageOps.fit(image, zone.mask.size, method=Image.Resampling.BILINEAR)
                age = min(1, max(0, (at - shot.tick) / plan.fade))
                tile = Image.blend(tile, Image.new("RGB", tile.size, "white"), age)
            frame.paste(tile, zone.box, zone.mask)
    drawing = ImageDraw.Draw(frame)
    for room, color in active.items():
        drawing.polygon(zones[room].points, outline=color, width=max(2, round(min(width, height) * .007)))
    frame.paste(ink, mask=ink.getchannel("A"))
    if hint:
        drawing.text(hint, "Photos fade with age" if photos else "Activity colors only",
                     font=font(max(8, round(scale * 5.7))), fill=INK)
    output = Image.new("RGB", size, PAPER)
    output.paste(frame, (insets[0] + (width - frame.width) // 2, insets[1] + (height - frame.height) // 2))
    return output
