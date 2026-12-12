"""The collectible is also the DM attachment. Keep only one rendered detail page in RAM."""
from dataclasses import dataclass
from math import cos, pi, sin

from PIL import Image, ImageColor, ImageDraw, ImageOps

from .typography import fit, font, wrap


INK = "#081933"
GOLD = "#ffda76"
WHITE = "#f4fbff"


def tint(color, strength, base=INK):
    return tuple(round(x * strength + y * (1 - strength))
                 for x, y in zip(ImageColor.getrgb(color), ImageColor.getrgb(base)))


def star(draw, x, y, radius, color):
    draw.polygon([(x + cos(i * pi / 4) * radius * (0.28 if i % 2 else 1),
                   y + sin(i * pi / 4) * radius * (0.28 if i % 2 else 1)) for i in range(8)], color)


def emblem(draw, x, y, r, color):
    # A hexagonal nut and a four-point glint.
    for ratio, fill in ((1, GOLD), (.89, INK), (.76, color)):
        draw.regular_polygon((x, y, r * ratio), 6, rotation=30, fill=fill)
    draw.ellipse(
        (x - r * .49, y - r * .49, x + r * .49, y + r * .49), fill=INK)
    star(draw, x, y, r * .43, WHITE)


def names(people, shorten):
    def label(first, last):
        if not first or not last:
            return first or last
        if shorten == 2:
            return first
        return first + " " + (last[0] + "." if shorten else last)
    return "  •  ".join(label(*p) for p in people) or "None listed"


@dataclass(frozen=True)
class Detail:
    size: int
    step: int
    pages: tuple


def paginate(tool, width, height, size):
    # Prioritize the description. It stays in place on every secondary page
    # unless it needs continuation pages of its own.
    for level in range(4):
        point = max(11, round(size * (.84 if level == 3 else 1)))
        step = round(point * (1.16 if level == 3 else 1.22))
        capacity = max(2, height // step)
        face = font(point)
        description = [(False, line) for line in wrap(tool.description, face, width)]
        details = []
        for label, value in (("Annotations for requestors", tool.annotation),
                             ("Prerequisites", "  •  ".join(tool.prerequisites)),
                             ("Resource Managers", names(tool.managers, int(level >= 1))),
                             ("Checkout Approvers", names(tool.approvers, 2 if level >= 2 else 0))):
            if value:
                details.extend((True, s) for s in wrap(label, font(point, True), width))
                details.extend((False, s) for s in wrap(value, face, width))
        if len(description) + len(details) <= capacity:
            return Detail(point, step, (description + details,))
    fixed = description if len(description) <= capacity - 3 else []
    remaining = details if fixed else description + details
    pages = []
    while remaining:
        n = capacity - len(fixed)
        if n < len(remaining) and remaining[n - 1][0] and n > 1:
            n -= 1  # avoid stranding a section heading at the foot of a page
        pages.append(fixed + remaining[:n])
        remaining = remaining[n:]
    return Detail(point, step, tuple(pages))


def frame(size, color):
    w, h = size
    image = Image.new("RGB", size, INK)
    draw = ImageDraw.Draw(image)
    for n, fill in enumerate(("#ad722b", "#ffe6a0", "#fff7c6", "#eab440", "#a45c1d", "#f6d269",
                              "#05102a", "#10263d", "#e4bd62", tint(color, .26))):
        draw.rounded_rectangle((n, n, w - 1 - n, h - 1 - n), radius=max(4, w // 18 - n), fill=fill)
    # Fine engraved diagonal lines inside the colored enamel.
    for x in range(21, w - 21, 8):
        length = min(x - 13, h - 40)
        draw.line((x, 14, x - length, 14 + length), fill=tint(color, .32))
    for y in range(20, h - 25, 8):
        length = min(w - 28, h - 14 - y)
        draw.line((w - 14, y, w - 14 - length, y + length), fill=tint(color, .32))
    return image


class Card:
    def __init__(self, tool, media, size):
        self.size = size
        # Lay out tiny legacy displays at a legible design resolution, then scale as one unit.
        w, h = size
        scale = max(1, 340 / w, 455 / h)
        w, h = round(w * scale), round(h * scale)
        self.base = frame((w, h), tool.color)
        draw = ImageDraw.Draw(self.base)
        self.pad = pad = round(w * .055)
        self.small = small = round(w * .032)
        self.footer = h - pad - round(w * .063)
        mid = w // 2
        r = round(w * .057)
        emblem(draw, pad + r, pad + r, r, tool.color)
        start = pad + r * 2 + small
        draw.text((start, pad), fit(tool.shop.upper(), font(small, True), w - pad - start),
                  GOLD, font(small, True), anchor="lt")
        title_size = round(w * .071)
        while title_size > small + 2 and font(title_size, True).getlength(tool.name) > w - pad - start:
            title_size -= 1
        title = font(title_size, True)
        lines = wrap(tool.name, title, w - pad - start)
        top = pad + round(small * 1.35)
        for line in lines:
            draw.text((start, top), line, WHITE, title, anchor="lt")
            top += round(title_size * 1.14)
        top = max(pad + 2 * r, top) + small
        bottom = top + round(h * .26)
        photo, is_code = media
        draw.rounded_rectangle((pad - 3, top - 3, w - pad + 3, bottom + 3), 6, GOLD)
        draw.rectangle((pad, top, w - pad, bottom), INK)
        if is_code:
            side = bottom - top - 6
            pic = photo.resize((side, side), Image.Resampling.NEAREST)
            for x in (pad + (mid - pad - side // 2) // 2, w - pad - (mid - pad - side // 2) // 2):
                y = (top + bottom) // 2
                for dy in (-2 * small, 0, 2 * small):
                    star(draw, x, y + dy, small if dy == 0 else small * .46, GOLD if dy == 0 else tool.color)
        else:
            pic = ImageOps.contain(photo, (w - 2 * pad, bottom - top), Image.Resampling.LANCZOS)
        self.base.paste(pic, (mid - pic.width // 2, (top + bottom - pic.height) // 2))
        badge = font(small + 1, True)
        y = bottom + round(1.7 * small)
        half = round(badge.getlength(tool.badge) / 2) + 2 * small
        draw.rounded_rectangle((mid - half, y - small, mid + half, y + small), small,
                               "#8af0ca" if tool.open else GOLD)
        draw.text((mid, y), tool.badge, INK, badge, anchor="mm")
        if tool.outage:
            y += round(small * 2.5)
            draw.rounded_rectangle((pad, y - small, w - pad, y + small), 5, "#a22237")
            draw.text((mid, y), tool.outage, WHITE, badge, anchor="mm")
        self.y = y + 2 * small
        draw.rounded_rectangle((pad - 6, self.y - small // 2, w - pad + 6, self.footer - 5), 8, INK)
        self.detail = paginate(tool, w - 2 * pad - 8, self.footer - self.y - 7, round(w * .034))
        self.clock_box = (w - pad - 3 * small, self.footer + 1, w - pad, h - 15)
        title = "Tap again to discover another tool"
        foot = font(small, True)
        draw.text((pad, self.footer + small), title, WHITE, foot, anchor="lm")
        self.counter_x = pad + round(foot.getlength(title)) + small

    def countdown(self, seconds):
        left, top, right, bottom = self.clock_box
        strip = self.base.crop(self.clock_box)
        ImageDraw.Draw(strip).text((strip.width, self.footer + self.small - top), f"{seconds}s",
                                   GOLD, font(self.small, True), anchor="rm")
        if self.base.size == self.size:
            return self.clock_box, strip
        sx, sy = self.size[0] / self.base.width, self.size[1] / self.base.height
        box = round(left * sx), round(top * sy), round(right * sx), round(bottom * sy)
        return box, strip.resize((box[2] - box[0], box[3] - box[1]))

    def page(self, index, seconds):
        page = self.base.copy()
        draw = ImageDraw.Draw(page)
        rows = self.detail.pages[index]
        spare = self.footer - self.y - 7 - len(rows) * self.detail.step
        gap = min(self.small, max(0, spare // max(1, sum(heading for heading, _ in rows))))
        y = self.y
        for i, (heading, text) in enumerate(rows):
            if heading and i:
                y += gap
            draw.text((self.pad + 4, y + i * self.detail.step), text, GOLD if heading else WHITE,
                      font(self.detail.size, heading), anchor="lt")
        if len(self.detail.pages) > 1:
            draw.text((self.counter_x, self.footer + self.small), f"{index + 1}/{len(self.detail.pages)}",
                      GOLD, font(self.small - 1), anchor="lm")
        draw.text((page.width - self.pad, self.footer + self.small), f"{seconds}s", GOLD,
                  font(self.small, True), anchor="rm")
        return page if page.size == self.size else page.resize(self.size, Image.Resampling.LANCZOS)
