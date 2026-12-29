"""Resolution-aware Pillow layouts. Only the current page gets a pixel buffer."""
from dataclasses import dataclass, replace
from datetime import datetime
from functools import lru_cache
from itertools import groupby, zip_longest
from math import ceil, sqrt
from random import randint

from PIL import Image, ImageDraw, ImageOps
import qrcode

from .charts import activity_chart, busy_chart
from .cloud import skills_chart
from .typography import fit, font, wrap
from .impact import Metric
from .shop_strip import height_limit
from .state import EASTERN, HOME, INFORMATION_TITLES, RESERVATION_SCAN_PROMPT, clock_label


VARIANT_COUNT = 4


@dataclass(frozen=True)
class Palette:
    paper: str
    ink: str
    muted: str
    accent: str
    band: str
    title: str
    kicker: str
    line: str


LIGHT = Palette("#E8E4D7", "#192E30", "#435852", "#196154", "#24393D", "#EEF3E9", "#BADBD1", "#9DADA3")
DARK = Palette("#18252C", "#E0E9E7", "#ABBEBF", "#91C9CB", "#253B47", "#F0E4CC", "#CBD5D9", "#526972")
DIM_LIGHT = Palette("#91968B", "#101E1C", "#192B24", "#153027", "#14211E", "#A0A99B", "#93A698", "#637367")
DIM_DARK = Palette("#0A1015", "#9BA9AB", "#829296", "#82A1A2", "#111D25", "#A9A69A", "#94A2A4", "#3A4B53")
MAROON = Palette("#800000", "#FFFFFF", "#FFE1DB", "#FFE2AA", "#590000", "#FFFFFF", "#FFE1DB", "#E8A39B")
QR_PAPER = "white"
MEMBER_PREFIX = "Active member  ·  "
TAP_PROMPT = "Tap for More"


@dataclass(frozen=True)
class DateLabel:
    """Just enough of the last HDMI layout to redraw today's date on a tap."""
    x: int
    y: int
    text: str
    face: object
    stroke: int
    background: str
    anchor: str = "lt"

    def moved(self, dx, dy):
        return replace(self, x=self.x + dx, y=self.y + dy)

    def patch(self, rejected, panel=None):
        # Keep the status prefix in the typeset line for identical alignment,
        # then clip it out. Never recolor a membership expiration date.
        left, top, right, bottom = self.face.getbbox(self.text, anchor=self.anchor, stroke_width=self.stroke)
        start = 0
        if self.text.startswith(MEMBER_PREFIX):
            start = max(0, int(self.face.getlength(MEMBER_PREFIX)) - self.stroke)
        if right - left <= start or bottom <= top:
            return None
        colors = ("#0754BF", "#B51420") if self.background == LIGHT.paper else ("#55B6FF", "#FF7373")
        tile = Image.new("RGB", (right - left, bottom - top), self.background)
        ImageDraw.Draw(tile).text((-left, -top), self.text, font=self.face, fill=colors[rejected],
                                  anchor=self.anchor, stroke_width=self.stroke)
        if start:
            tile = tile.crop((start, 0, tile.width, tile.height))
        position = self.x + left + start, self.y + top
        if panel:
            overlay, (x, y) = panel
            tile.paste(overlay, (x - position[0], y - position[1]))
        return tile, position


@lru_cache(maxsize=2)
def qr_modules(dimmed=False):
    code = qrcode.QRCode(box_size=1, border=4, error_correction=qrcode.constants.ERROR_CORRECT_M)
    code.add_data(HOME)
    return code.make_image(fill_color="black", back_color="#AAAAAA" if dimmed else QR_PAPER).convert("RGB")


def qr_image(space, dimmed=False):
    base = qr_modules(dimmed)
    scale = space // base.width
    if scale < 3:
        return None
    return base.resize((base.width * scale, base.height * scale), Image.Resampling.NEAREST)


class BoardQR:
    """Largest corner-anchored square clear of the content on every board page."""

    def __init__(self, canvas, side, width_limit, edge):
        self.canvas = canvas
        self.side = side
        self.edge = edge
        self.limit = min(side * 2, width_limit, canvas.h - 2 * edge)
        self.next_size = side + qr_modules(canvas.dimmed).width

    @property
    def can_grow(self):
        return self.limit >= self.next_size

    def avoid(self, left, top, right, bottom):
        c = self.canvas
        # The square may grow until it reaches the obstacle on both axes.
        horizontal = left - c.pad if c.media_left else c.w - c.pad - right
        vertical = c.h - self.edge - bottom if c.lower_header else top - self.edge
        self.limit = min(self.limit, max(horizontal, vertical))

    def paint(self):
        c = self.canvas
        qr = qr_image(max(self.side, int(self.limit)), c.dimmed)
        x = c.pad if c.media_left else c.w - c.pad - qr.width
        y = c.h - self.edge - qr.height if c.lower_header else self.edge
        c.paste_qr(qr, x, y)


def paired(row):
    label, detail = row
    return f"{label}  ·  {detail}" if detail else label


def agenda_complete(data):
    return all(key in data for key in ("reservations", "opportunities", "events"))


def agenda_ready(data):
    return bool(data.get("reservations") or data.get("opportunities") or agenda_complete(data))


def display_name(first):
    # MongoDB can hold legacy, unbounded values. Keep font measurements on a
    # small Pi bounded even if the first-name field contains a pasted document.
    text = str(first or "").strip()
    if len(text) > 256:
        text = text[:255].rstrip() + "…"
    return " ".join(text.split()) or "member"


def section_pages(sections, face, width, capacity):
    """Keep headings with at least one line and repeat them after a page break."""
    pages = [[]]
    for title, rows in sections:
        if not rows:
            continue
        if capacity - len(pages[-1]) < 2:
            pages.append([])
        pages[-1].append(("heading", title))
        for row in rows:
            for line in wrap(paired(row), face, width):
                if len(pages[-1]) == capacity:
                    pages.append([("heading", title)])
                pages[-1].append(("text", line))
    return pages


@lru_cache(maxsize=1)
def information_pages(rows, size, width, capacity):
    """Measure the list once for all its frames. Keep short entries together."""
    bold, body = font(size, True), font(size)
    pages = [[]]
    for title, detail in rows:
        entry = [("title", line) for line in wrap(title, bold, width)]
        entry.extend(("detail", line) for line in wrap(detail, body, width))
        if pages[-1] and len(entry) > capacity - len(pages[-1]):
            pages.append([])
        for kind, line in entry:
            if len(pages[-1]) >= capacity:
                pages.append([])
                if kind == "detail" and capacity > 1:
                    pages[-1].append(("title", fit(title, bold, width)))
            pages[-1].append((kind, line))
    return pages


def body_size(w, h):
    return max(14, min(44, w // 36, h // 32))


def drawable_size(size, insets):
    left, top, right, bottom = insets
    w, h = size[0] - left - right, size[1] - top - bottom
    if min(w, h) <= 0:
        raise ValueError(f"WelcomePi insets {insets} leave no visible area on a {size[0]}x{size[1]} display")
    return w, h


def scan_reminder(size, insets, stroke, coverage_percent=20):
    left, top = insets[:2]
    w, h = drawable_size(size, insets)
    # Scale each dimension equally so the configured percentage measures area.
    scale = sqrt(coverage_percent / 100)
    width, height = max(1, round(w * scale)), max(1, round(h * scale))
    panel = Image.new("RGB", (width, height), DARK.paper)
    draw = ImageDraw.Draw(panel)
    border = max(1, min(width, height) // 55)
    draw.rectangle((0, 0, width - 1, height - 1), outline="white", width=border)
    message = "Scan fob below for personalized recommendations"
    padding = border * 3
    point_size = max(1, min(width // 8, height // 4))
    while True:
        face = font(point_size, True)
        lines = "\n".join(wrap(message, face, width - 2 * padding, break_words=False))
        bounds = draw.multiline_textbbox((0, 0), lines, font=face, align="center", stroke_width=stroke)
        if (bounds[2] - bounds[0] <= width - 2 * padding and
                bounds[3] - bounds[1] <= height - 2 * padding) or point_size == 1:
            break
        point_size = max(1, point_size * 9 // 10)
    xy = ((width - bounds[0] - bounds[2]) // 2, (height - bounds[1] - bounds[3]) // 2)
    draw.multiline_text(xy, lines, font=face, fill="white", align="center", stroke_width=stroke)
    return panel, (randint(left, left + w - width), randint(top, top + h - height))


def palette_for(variant, dimmed):
    return ((DIM_LIGHT, DIM_DARK) if dimmed else (LIGHT, DARK))[variant % 2]


def attendance_panel(size, insets, stroke, notice, page):
    w, h = drawable_size(size, insets)
    width = max(1, w * 9 // 10)
    title, rows = notice
    face = font(body_size(w, h))
    bold = font(face.size, True)
    pad, line = face.size, round(face.size * 1.5)
    available = max(1, width - 2 * pad)
    headings = wrap(title, bold, available)
    lines = [part for row in rows for part in wrap(row, face, available)]
    capacity = max(1, (h - 2 * pad) // line - len(headings))
    count = max(1, ceil(len(lines) / capacity))
    chunk = lines[page * capacity:(page + 1) * capacity]
    height = min(h, 2 * pad + line * (len(headings) + len(chunk)))
    image = Image.new("RGB", (width, height), DARK.paper)
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, width - 1, height - 1), outline="white", width=2)
    for i, label in enumerate(headings + chunk):
        draw.text((pad, pad + i * line), label, font=bold if i < len(headings) else face,
                  anchor="lt", fill="white", stroke_width=stroke)
    return (image, (insets[0] + (w - width) // 2, insets[1] + (h - height) // 2)), count


def lamp_strip(size, screen, variant, dimmed, insets, snapshot):
    """Return an upright strip image and its position in full display coordinates."""
    if not snapshot or screen.page == "tool" or (screen.page != "board" and screen.page not in INFORMATION_TITLES):
        return None
    left, top, right, bottom = insets
    w, h = size[0] - left - right, size[1] - top - bottom
    art, states = snapshot
    face = body_size(w, h)
    small = max(12, face * 4 // 5)
    line = round(face * 1.55)
    header = min(5 * face + small, max(80, h // 3))
    if screen.page == "board":
        header = max(header, qr_modules(dimmed).width * 3 + face)
    elif screen.page == "impact":
        header = 3 * face + max(face * 2, h // 8) + 3 * line
    # Preserve room for a heading, a populated row, padding and the page counter.
    available = h - header - 2 * face - 2 * line - 2 * small
    if w <= 0 or available < 1:
        return None
    if art.custom:
        available = min(available, height_limit(w))
    width = w if w / art.ratio <= available else max(1, int(available * art.ratio))
    height = min(available, max(1, round(width / art.ratio)))
    palette = DARK if screen.page == "skills" else palette_for(variant, dimmed)
    image = art.draw((width, height), palette.paper, palette.ink, states)
    above = variant % 2 == 1 and screen.page != "impact"
    return image, (left + (w - width) // 2, top if above else top + h - height)


class Canvas:
    def __init__(self, size, *, variant=0, dimmed=False, stroke=0, admin=False, palette=None):
        self.w, self.h = size
        self.variant = variant
        self.stroke = stroke
        # Top-right, bottom-left, top-left, bottom-right for the QR or rank icon.
        self.lower_header = variant % 2 == 1
        self.media_left = variant % VARIANT_COUNT in (1, 2)
        self.dimmed = dimmed
        self.palette = palette or (MAROON if admin else palette_for(variant, dimmed))
        self.image = Image.new("RGB", size, self.palette.paper)
        self.draw = ImageDraw.Draw(self.image)
        size = body_size(self.w, self.h)
        self.body = font(size)
        self.bold = font(size, True)
        self.small = font(max(12, size * 4 // 5))
        self.title = font(size * 2, True)
        self.pad = max(10, size)
        self.line = round(size * 1.55)
        self.width = self.w - 2 * self.pad
        self.date_label = None
        self.tap_frames = None

    def text(self, x, y, text, face, color=None, *, anchor="lt"):
        self.draw.text((x, y), text, font=face, fill=color or self.palette.ink, anchor=anchor, stroke_width=self.stroke)

    def aligned_text(self, x, y, width, text, face, color=None):
        if self.media_left:
            # The full frame and a later date patch must share a pixel origin.
            x += width - round(face.getlength(text))
        self.text(x, y, text, face, color)
        return x

    def paste_qr(self, qr, x, y):
        self.qr_position = (x, y, qr.width)
        self.image.paste(qr, (x, y))

    def greeting(self, first, date, expires_ms=None):
        status = fit(MEMBER_PREFIX + date, self.small, self.width)
        status_x = self.w - self.pad if self.media_left else self.pad
        status_y = self.pad if self.lower_header else self.h - self.pad
        anchor = ("r" if self.media_left else "l") + ("t" if self.lower_header else "b")
        self.text(status_x, status_y, status, self.small, self.palette.muted, anchor=anchor)
        if status.startswith(MEMBER_PREFIX) and status[len(MEMBER_PREFIX):].strip("…"):
            self.date_label = DateLabel(status_x, status_y, status, self.small, self.stroke, self.palette.paper, anchor)
        # Reserve the date line from the first frame so adding it never moves the name.
        room = self.h - 3 * self.pad - self.small.size - self.line
        start_y = 2 * self.pad + self.small.size if self.lower_header else self.pad
        gap = self.pad // 2
        greeting_name = f"{display_name(first)}!"
        # Prefer whole words, except when doing so would shrink a long name
        # below even the regular agenda text size.
        break_words = any(self.bold.getlength(word) > self.width for word in greeting_name.split())

        def layout(size, truncate=False):
            # Reuse the resolved typeface. Searching installed fonts at each
            # trial size would slow the first frame on a Pi Zero.
            face = self.bold.font_variant(size=size)
            name = (fit(greeting_name, face, self.width) if truncate else
                    "\n".join(wrap(greeting_name, face, self.width, break_words=break_words)))
            box = self.draw.multiline_textbbox((0, 0), name, font=face, spacing=gap, align="center",
                                               stroke_width=self.stroke)
            welcome = self.bold.font_variant(size=max(1, min(size // 2, self.w // 8, self.h // 7)))
            left, welcome_top, right, welcome_bottom = welcome.getbbox("Welcome,", anchor="mt", stroke_width=self.stroke)
            width = max(box[2] - box[0], 2 * max(-left, right))
            height = welcome_bottom - welcome_top + gap + box[3] - box[1]
            return face, name, box, welcome, width, height

        # Keep words intact as the name grows. Fit both the ink (including
        # accents and descenders) and the space above it for the salutation.
        low, high = 1, max(1, 2 * room)
        while low < high:
            trial = (low + high + 1) // 2
            *_, width, height = layout(trial)
            if width <= self.width and height <= room:
                low = trial
            else:
                high = trial - 1
        face, name, box, welcome, width, height = layout(low)
        if width > self.width or height > room:
            face, name, box, welcome, width, height = layout(low, truncate=True)
        # Move only within the spare room left by the largest fitting name.
        top = start_y + (room - height) * (3 if self.lower_header else 1) // 4
        center = self.pad + (self.width - width) * (1 if self.media_left else 3) // 4 + width // 2
        self.text(center, top + self.stroke, "Welcome,", welcome, self.palette.accent, anchor="mt")
        x = center - (box[2] - box[0]) // 2 - box[0]
        y = top + height - box[3]
        self.draw.multiline_text((x, y), name, font=face, fill=self.palette.ink, spacing=gap, align="center",
                                 stroke_width=self.stroke)
        if expires_ms is not None:
            try:
                expires = datetime.fromtimestamp(expires_ms / 1000, EASTERN)
            except (OSError, ValueError, OverflowError):
                return  # A legacy out-of-range timestamp cannot supply a calendar date.
            label = f"Member through {expires:%B} {expires.day}, {expires.year}"
            face = self.body
            while face.size > 1 and face.getlength(label) + 2 * self.stroke > self.width:
                face = font(face.size - 1)
            self.text(self.w // 2, top + height + gap, label, face, self.palette.ink, anchor="mt")

    def heading(self, x, y, title, width):
        side = self.bold.size
        stroke = max(1, side // 9)
        accent = self.palette.accent
        icon = Image.new("RGB", (side, side), self.palette.paper)
        pen = ImageDraw.Draw(icon)
        if title in ("Your reservations", "Today on Eventbrite"):
            pen.rounded_rectangle((1, side//5, side-2, side-2), 2, outline=accent, width=stroke)
            pen.line((2, side//2, side-3, side//2), fill=accent, width=stroke)
            for a in (side//3, 2*side//3):
                pen.line((a, 0, a, side//3), fill=accent, width=stroke)
        elif title in ("Recent check-ins", "Character sheet"):
            pen.ellipse((side//3, 1, 2*side//3, side//2), outline=accent, width=stroke)
            pen.arc((1, side//2, side-2, side+side//3), 180, 360, fill=accent, width=stroke)
        elif title in ("Volunteer leaders", "Progress"):
            for i in range(3):
                pen.rectangle((i*side//3, (2-i)*side//4 + 2, (i+1)*side//3-2, side-2), fill=accent)
        elif title == "Kudos received":
            pen.regular_polygon(((side/2, side/2), side*0.46), 5, outline=accent)
        else:
            pen.ellipse((1, 1, side-2, side-2), outline=accent, width=stroke)
            pen.line([(side//4, side//2), (side*4//9, side*2//3), (side*3//4, side//3)], fill=accent, width=stroke)
        self.image.paste(icon, (x, y))
        inset = side + side//2
        self.text(x + inset, y, fit(title, self.bold, width - inset), self.bold, accent)

    def header_height(self, board):
        height = min(self.title.size + self.small.size + 3 * self.pad, max(80, self.h // 3))
        return max(height, qr_modules(self.dimmed).width * 3 + self.pad) if board else height

    def header(self, screen, today, date, *, rank=None, spare=0, corner_width=0):
        board = screen.page == "board"
        height = self.header_height(board)
        board_qr = None
        available = self.width - corner_width
        if board:
            modules = qr_modules(self.dimmed).width
            qr_side = (height - self.pad) // modules * modules
            available -= qr_side + self.pad
            kicker, headline = "Manchester Makerspace", date
            if self.bold.getlength(headline) > available:
                headline = f"{today:%a, %b} {today.day}"
        elif screen.page in INFORMATION_TITLES:
            kicker, headline = date, INFORMATION_TITLES[screen.page]
            if screen.page == "skills":
                period = "24 hours" if screen.skills_days == 1 else f"{screen.skills_days} days"
                kicker = f"New tool checkouts  ·  Past {period}"
            if screen.page == "reservations":
                headline = screen.reservation_heading
        else:
            kicker = MEMBER_PREFIX + date
            first = display_name(screen.member.first)
            headline = f"Welcome, {first}!" if screen.page == "agenda" else first
            if rank is not None:
                side = height - self.pad
                available -= side + self.pad
            if self.small.getlength(kicker) > available:
                kicker = f"{MEMBER_PREFIX}{today:%b} {today.day}"

        # Preserve the original labels and font sizes when enlarging the QR.
        face = self.title
        while face.size > self.bold.size and face.getlength(headline) > available:
            face = font(face.size - 2, True)
        kicker = fit(kicker, self.small, available)
        headline = fit(headline, face, available)
        if board:
            text_width = ceil(max(self.small.getlength(kicker), face.getlength(headline))) + 2 * self.stroke
            width_limit = self.width - self.pad - text_width
            qr_room = min(width_limit, height + spare - self.pad)
            qr_side = max(qr_side, qr_room // modules * modules)
            height = max(height, qr_side + self.pad)
            board_qr = BoardQR(self, qr_side, width_limit, (height - qr_side) // 2)
            # Both labels are anchored to the edge opposite the QR.
            available = self.width - qr_side - self.pad
        top = self.h - height if self.lower_header else 0
        self.draw.rectangle((0, top, self.w, top + height - 1), fill=self.palette.band)
        if rank is not None:
            x = self.pad if self.media_left else self.w - self.pad - side
            y = top + (height - side) // 2
            self.draw.regular_polygon(((x + side / 2, y + side / 2), side * 0.45), 6, fill=self.palette.kicker)
            self.text(x + side / 2, y + side / 2, str(rank), self.title, self.palette.band, anchor="mm")
        x = self.w - self.pad - available if self.media_left else self.pad
        title_y = top + self.pad + self.small.size + self.pad // 2
        kicker_x = self.aligned_text(x, top + self.pad, available, kicker, self.small, self.palette.kicker)
        title_x = self.aligned_text(x, title_y, available, headline, face, self.palette.title)
        if board and headline.strip("…"):
            self.date_label = DateLabel(title_x, title_y, headline, face, self.stroke, self.palette.band)
        elif screen.page != "skills" and not board:
            prefix = "" if screen.page in INFORMATION_TITLES else MEMBER_PREFIX
            if kicker.startswith(prefix) and kicker[len(prefix):].strip("…"):
                self.date_label = DateLabel(kicker_x, top + self.pad, kicker, self.small, self.stroke, self.palette.band)
        bounds = (self.pad, top - self.pad) if self.lower_header else (height + self.pad, self.h - self.pad)
        return bounds, board_qr

    def reserve_footer(self, bounds, height, gap=0):
        """Return the body limits and the cue origin opposite the header."""
        top, bottom = bounds
        if self.lower_header:
            return top + height + gap, bottom, top
        return top, bottom - height - gap, bottom - height

    def board(self, screen, today, date, data, page):
        if "reservation_stripe" not in data:
            return self.board_content(screen, today, date, data, page)
        # On the smallest monitors alternate full board and reservation pages.
        # On larger monitors the stripe has its own space on every board page.
        rows = data["reservation_stripe"]
        prompt = data.get("attendance_enabled", True) and any(timing[3] for _, timing in rows)
        panel_lines = []
        for row, timing in rows:
            ongoing, late, ending, _ = timing
            parts = [("In progress" if ongoing else "Upcoming", self.palette.accent),
                     (row.status.title(), {"unpaid": "#ff3030", "pending": "#ff901f"}.get(row.status))]
            def time_label(moment):
                local = moment.astimezone(EASTERN)
                prefix = "" if local.date() == today.date() else f"{local:%b} {local.day} "
                return prefix + clock_label(local)
            parts += [(time_label(row.start), "#ff2020" if late else None), ("–", None),
                      (time_label(row.end), "#ff2020" if ending else None)]
            lines = [[(s, None)] for s in wrap(f"{row.title} · {row.owner} · {row.resources}", self.small, self.width)]
            spans, used = [], 0
            for label, color in parts:
                width = self.small.getlength(label + " ")
                if spans and used + width > self.width:
                    lines.append(spans)
                    spans, used = [], 0
                spans.append((label, color))
                used += width
            lines.append(spans)
            panel_lines.append(lines)
        if not rows:
            empty = "Reservations temporarily unavailable" if data.get("stripe_error") else "No matching reservations"
            panel_lines = [[[(empty, None)]]]
        cue = wrap(RESERVATION_SCAN_PROMPT, self.small, self.width) if prompt else []
        step = self.small.size + max(4, self.stroke * 2 + 2)
        compact = self.h - self.header_height(True) < 11 * self.line
        capacity = max(1, min(4, (self.h - self.header_height(True) - self.pad * 2) // step - len(cue) - 2))
        pages = [lines[i:i + capacity] for lines in panel_lines for i in range(0, len(lines), capacity)]
        stripe_height = (1 + max(map(len, pages)) + len(cue)) * step + 2 * self.pad
        if compact:
            count = self.board_content(screen, today, date, data, page)
            total = count + len(pages)
            index = page % total - count
            if index < 0:
                return total
            self.draw.rectangle((0, 0, self.w, self.h), fill=self.palette.paper)
            bounds, qr = self.header(screen, today, date)
            qr.avoid(0, bounds[0], self.w, bounds[1])
            qr.paint()
            y, _, _ = self.reserve_footer(bounds, self.small.size, 3)
        else:
            body = Canvas((self.w, self.h - stripe_height), variant=self.variant, dimmed=self.dimmed, stroke=self.stroke)
            count = body.board_content(screen, today, date, data, page)
            offset = stripe_height if self.lower_header else 0
            self.image.paste(body.image, (0, offset))
            if body.date_label:
                self.date_label = body.date_label.moved(0, offset)
            x, y, side = body.qr_position
            self.qr_position = (x, y + offset, side)
            y = self.pad + self.small.size if self.lower_header else body.h
            index, total = page % len(pages), max(count, len(pages))
        self.draw.line((self.pad, y, self.w - self.pad, y), fill=self.palette.line)
        y += 3
        self.text(self.pad, y, "Reservations", self.small, self.palette.accent)
        for spans in pages[index] + [[(s, self.palette.accent)] for s in cue]:
            y += step
            x = self.pad
            for label, color in spans:
                self.text(x, y, label, self.small, color)
                x += self.small.getlength(label + " ")
        return total

    def board_content(self, screen, today, date, data, page):
        body_height = self.h - self.header_height(True) - 2 * self.pad - self.small.size
        arrivals = data.get("recent", [])
        columns = max(1, min(5, self.width // (self.small.size * 8)))
        cell_width = self.width // columns
        arrival_height = self.line + self.small.size
        arrival_rows = (len(arrivals) + columns - 1) // columns
        checkin_height = self.line + arrival_rows * arrival_height
        width = (self.width - self.pad) // 2
        rows = []
        for left, right in zip_longest(data.get("leaders", []), data.get("opportunities", [])):
            left_lines = wrap(paired(left), self.body, width) if left else []
            right_lines = wrap(paired(right), self.body, width) if right else []
            rows.extend(zip_longest(left_lines, right_lines, fillvalue=""))

        # Keep useful groups of rankings together. Very short displays can
        # page the arrivals themselves before showing the paired lists.
        separate = checkin_height > body_height or (rows and body_height - checkin_height < 4 * self.line)
        arrival_capacity = max(1, (body_height - self.line) // arrival_height)
        per_arrival_page = arrival_capacity * columns
        arrival_pages = max(1, (len(arrivals) + per_arrival_page - 1) // per_arrival_page) if separate else 0
        list_space = body_height if separate else body_height - checkin_height
        capacity = max(1, list_space // self.line - 1)
        count = max(1, arrival_pages + (len(rows) + capacity - 1) // capacity)
        p = page % count
        # Preserve the body clearance used by the existing page layout.
        volunteer_height = (1 + min(capacity, len(rows))) * self.line
        if separate:
            used = max(self.line + min(arrival_rows, arrival_capacity) * arrival_height,
                       volunteer_height if rows else 0)
        else:
            used = checkin_height + volunteer_height
            if arrivals and rows and body_height - used >= self.line:
                used += self.line
        bounds, qr = self.header(screen, today, date, spare=max(0, body_height - used))
        top, bottom, _ = self.reserve_footer(bounds, self.small.size)
        if count > 1:
            # The page counter is at the opposite end of the same screen edge.
            qr.avoid(0, 0 if self.lower_header else bottom, self.w, top if self.lower_header else self.h)
        right_x = self.pad + width + self.pad
        leader_x, work_x = (right_x, self.pad) if self.media_left else (self.pad, right_x)

        # Walk the page layouts once, drawing only the requested page. Text
        # bounds include the configured stroke and the actual glyph overhang.
        def label(x, y, text, face, draw, *, align_width=None, color=None):
            if not text:
                return
            if align_width is not None and self.media_left:
                x += align_width - face.getlength(text)
            if qr.can_grow:
                left, top, right, bottom = face.getbbox(text, anchor="lt", stroke_width=self.stroke)
                qr.avoid(x + left, y + top, x + right, y + bottom)
            if draw:
                self.text(x, y, text, face, color)

        def section(x, y, title, room, draw):
            if qr.can_grow:
                inset = self.bold.size + self.bold.size // 2
                qr.avoid(x, y, x + self.bold.size, y + self.bold.size)
                label(x + inset, y, fit(title, self.bold, room - inset), self.bold, False)
            if draw:
                self.heading(x, y, title, room)

        for other in range(count):
            draw = other == p
            if not draw and not qr.can_grow:
                continue
            if not separate or other < arrival_pages:
                section(self.pad, top, "Recent check-ins", self.width, draw)
                start = other * per_arrival_page if separate else 0
                for i, (first, clock) in enumerate(arrivals[start:start + per_arrival_page]):
                    x = self.pad + i % columns * cell_width
                    y = top + self.line + i // columns * arrival_height
                    name = fit(first, self.bold, cell_width - 5)
                    label(x, y, name, self.bold, draw, align_width=cell_width - 5)
                    label(x, y + self.bold.size + 2, clock, self.small, draw, align_width=cell_width - 5,
                          color=self.palette.muted)
                if separate:
                    continue
            offset = (other - arrival_pages) * capacity
            page_rows = rows[offset:offset + capacity]
            list_top = top if separate else top + checkin_height
            if not separate and arrivals and page_rows and bottom - list_top >= (len(page_rows) + 2) * self.line:
                list_top += self.line
            y = list_top
            section(leader_x, y, "Volunteer leaders", width, draw)
            section(work_x, y, "Volunteer Opportunities", width, draw)
            for left, right in page_rows:
                y += self.line
                label(leader_x, y, left, self.body, draw)
                label(work_x, y, right, self.body, draw)
            divider = right_x - self.pad // 2
            end = y + self.line
            qr.avoid(divider, list_top, divider + 1, end + 1)
            if draw:
                self.draw.line((divider, list_top, divider, end), fill=self.palette.line)
        qr.paint()
        return count

    def information(self, rows, bounds, page, layout):
        top, bottom, _ = self.reserve_footer(bounds, self.small.size, self.pad // 2)
        pages = None
        if rows:
            capacity = max(1, (bottom - top) // self.line)
            pages = layout(tuple(rows), self.body.size, self.width - 2 * self.stroke, capacity)
        if pages is None:
            status = "No entries to display." if rows == [] else "Loading…"
            self.text(self.pad, top, status, self.body, self.palette.muted)
            return 1
        y = top
        for kind, line in pages[page % len(pages)]:
            if kind == "title":
                self.text(self.pad, y, line, self.bold)
            else:
                self.text(self.pad, y, line, self.body, self.palette.muted)
            y += self.line
        return len(pages)

    def impact_spotlight(self, metric, total, top, width, size):
        number = f"{total:,}"
        large = font(min(size * 4, max(14, self.h // 8)), True)
        label = font(2 * size, True)
        needed = large.getlength(number) + label.getlength(metric.label)
        scale = min(1, max(1, width - self.pad) / needed)
        if scale < 1:
            large = font(max(1, int(large.size * scale)), True)
            label = font(max(1, int(label.size * scale)), True)
        height = max(large.size, label.size)
        face = font(size, metric is Metric.VOLUNTEER_POINTS)
        lines = wrap(metric.explanation, face, width)
        message_y = top + height + self.pad // 2
        line_height = max(self.line, round(size * 1.35))
        bottom = message_y + len(lines) * line_height + self.pad // 2
        self.draw.rectangle((0, top, self.w, bottom - 1), fill=self.palette.band)
        self.text(self.pad, top + height // 2, number, large, self.palette.title, anchor="lm")
        x = self.pad * 2 + ceil(large.getlength(number))
        self.text(x, top + height // 2, metric.label, label, self.palette.title, anchor="lm")
        for i, line in enumerate(lines):
            self.text(self.pad, message_y + i * line_height, line, face, self.palette.title)
        return bottom

    def impact(self, report, featured, page):
        """Keep the weekly spotlight fixed at the top while the other totals page."""
        width = max(1, self.width - 2 * self.stroke)
        size = max(self.body.size, min(48, width // 19, self.h // 30))
        y = self.pad * 2 + size
        self.draw.rectangle((0, 0, self.w, y - 1), fill=self.palette.band)
        self.text(self.pad, self.pad, INFORMATION_TITLES["impact"], font(size, True), self.palette.kicker)
        totals = report.totals if report else {}
        if totals:
            if featured not in totals:
                featured = next(iter(totals))
            y = self.impact_spotlight(featured, totals[featured], y, width, size)

        y += self.pad
        notice = ""
        if report is None:
            notice = "Loading…"
        elif report.unavailable:
            notice = " and ".join(report.unavailable) + " totals temporarily unavailable."
        elif not totals:
            notice = "No activity recorded in the past seven days."
        for line in wrap(notice, self.body, width):
            self.text(self.pad, y, line, self.body, self.palette.muted)
            y += self.line

        rows = [(metric.label, f"{value:,}") for metric, value in totals.items() if metric != featured]
        footer = self.h - self.pad
        face = font(size * 3 // 2)
        while face.size > 1 and any(face.getlength(label) + face.getlength(number) > width - self.pad
                                    for label, number in rows):
            face = font(face.size - 1)
        min_height = face.size + self.pad
        space = footer - self.small.size - self.pad - y
        capacity = max(1, space // min_height)
        count = max(1, ceil(len(rows) / capacity))
        start = (page % count) * capacity
        rows_per_page = max(1, min(capacity, len(rows)))
        row_height = max(min_height, min(2 * min_height, space // rows_per_page))
        for label, number in rows[start:start + capacity]:
            text_y = y + (row_height - min_height) // 2
            self.text(self.pad, text_y, label, face)
            self.text(self.w - self.pad, text_y, number, face, self.palette.accent, anchor="rt")
            y += row_height
            self.draw.line((self.pad, y - self.pad // 2, self.w - self.pad, y - self.pad // 2),
                           fill=self.palette.line)
        self.text(self.pad, footer, "Past seven days", self.small, self.palette.muted, anchor="lb")
        if count > 1:
            self.text(self.w - self.pad, footer, f"{page % count + 1}/{count}", self.small, self.palette.muted,
                      anchor="rb")
        return count

    def tap_badge(self, screen):
        sequence = screen.sequence
        if not sequence or screen.page == sequence[-1]:
            return None
        lines = (f"{sequence.index(screen.page) + 1}/{len(sequence)}", "Tap Again")
        face = self.small
        padding = max(3, face.size // 4) + self.stroke
        boxes = [face.getbbox(line, anchor="mt", stroke_width=self.stroke) for line in lines]
        counter_width = max(right - left for left, _, right, _ in boxes)
        bold = font(face.size, True)
        left, top, right, bottom = bold.getbbox(TAP_PROMPT, stroke_width=self.stroke)
        width = max(counter_width, right - left) + 2 * padding
        heights = [bottom - top for _, top, _, bottom in boxes]
        badge = Image.new("RGB", (width, sum(heights) + 2 * padding + 2), QR_PAPER)
        draw = ImageDraw.Draw(badge)
        y = padding
        for line, box, height in zip(lines, boxes, heights):
            draw.text((width // 2, y - box[1]), line, font=face, anchor="mt", fill=DARK.paper, stroke_width=self.stroke)
            y += height + 2
        prompt = Image.new("RGB", badge.size, QR_PAPER)
        xy = ((width - left - right) // 2, (badge.height - top - bottom) // 2)
        ImageDraw.Draw(prompt).text(xy, TAP_PROMPT, font=bold, fill="#FF0000", stroke_width=self.stroke)
        self.tap_frames = (badge, prompt)
        return badge

    def checkout_columns(self, columns, top, bottom, page):
        gap = self.pad
        width = (self.width - gap) // 2
        face = self.bold
        titles = ("Checkouts Requested", "Checkouts Held")
        while face.size > 10 and max(face.getlength(t) for t in titles) + 2 * self.stroke > width:
            face = font(face.size - 1, True)
        capacity = max(2, (bottom - top) // self.line - 1)
        layouts = []
        for rows in columns if columns is not None else (None, None):
            if rows:
                sections = [(shop, [(name, "") for _, name in items]) for shop, items in groupby(rows, key=lambda r: r[0])]
                layouts.append(section_pages(sections, self.body, width - 2 * self.stroke, capacity))
            else:
                layouts.append([[("text", "None" if rows is not None else "Loading…")]])
        count = max(map(len, layouts))
        for index, (title, pages) in enumerate(zip(titles, layouts)):
            x = self.pad + index * (gap + width)
            self.text(x, top, title, face, self.palette.accent)
            y = top + self.line
            for kind, label in pages[min(page % count, len(pages) - 1)]:
                if label:
                    body = self.bold if kind == "heading" else self.body
                    self.text(x, y, fit(label, body, width - 2 * self.stroke), body)
                y += self.line
        return count

    def personal(self, screen, data, bounds, page, badge, now=None):
        if badge:
            cue = "Next: personal details" if screen.sequence[-2] == screen.page else ""
        elif screen.page == "details":
            cue = "Tap again to clear this screen."
        else:
            cue = "" if screen.local else "Tap your fob here to open your personal agenda."
        side_room = max(badge.width + self.pad if badge else 0, 4 * self.small.size)
        cue_width = max(1, self.width - 2 * side_room)
        cue_lines = wrap(cue, self.small, cue_width)
        footer = max(len(cue_lines) * (self.small.size + 3), badge.height if badge else self.small.size)
        top, bottom, cue_y = self.reserve_footer(bounds, footer, self.pad // 2)
        for line in cue_lines:
            self.text(self.w // 2, cue_y, line, self.small, self.palette.muted, anchor="mt")
            cue_y += self.small.size + 3
        if screen.page == "checkouts":
            return self.checkout_columns(data.get("checkout_columns"), top, bottom, page)
        capacity = max(2, (bottom - top) // self.line)
        queue = data.get("request_queue") if screen.local else None
        if screen.page == "agenda":
            sections = []
            if screen.local and screen.member.role == "admin":
                sections.append(("System statistics", data.get("system_statistics", [("Loading…", "")])))
            sections.append(("Your reservations", data.get("reservations", [])))
            if not queue:
                sections.append(("Volunteer opportunities", data.get("opportunities", [])))
        else:
            details = data.get("details")
            sections = list(details.sections) if details else []
            if screen.local and details and details.suggestion and now and details.suggestion.expiration > now:
                sections.insert(1 if sections and sections[0][0] == "Character sheet" else 0,
                                ("Suggested next steps", [(details.suggestion.paragraph, "")]))
            if details and not any(rows for _, rows in sections):
                sections = [("Member details", [("No received kudos or current checkouts.", "")])]
        inset = self.pad // 2
        x = self.pad + (inset if self.media_left else 0)
        width = self.width - inset
        pages = section_pages(sections, self.body, width, capacity)
        if queue:
            if capacity - len(pages[-1]) < 2:
                pages.append([])
            last = pages[-1]
            last.append(("heading", "Checkout Requests"))
            for row in queue[:capacity - len(last)]:
                last.append(("text", fit(paired(row), self.body, width)))
        p = page % len(pages)
        y = top
        for kind, line in pages[p]:
            if kind == "heading":
                self.heading(x, y, line, width)
            else:
                self.text(x, y, line, self.body)
            y += self.line
        if screen.page == "agenda" and p == len(pages) - 1 and agenda_complete(data):
            events = data["events"]
            if events and bottom - y >= 2 * self.line:
                self.heading(x, y, "Today on Eventbrite", width)
                y += self.line
                for event in events:
                    if y + self.line > bottom:
                        break
                    self.text(x, y, fit(paired(event), self.body, width), self.body)
                    y += self.line
            qr = qr_image(min(bottom - y, width, self.line * 5), self.dimmed)
            if qr:
                qr_x = self.w - self.pad - qr.width if self.media_left else self.pad
                self.paste_qr(qr, qr_x, bottom - qr.height if self.lower_header else y)
            suggestion = data.get("agenda_suggestion")
            if p == 0 and screen.local and suggestion and now and suggestion.expiration > now:
                regions = [(x, y, width, bottom)]
                if qr:
                    qr_top = bottom - qr.height if self.lower_header else y
                    left = x if self.media_left else qr_x + qr.width + self.pad
                    right = qr_x - self.pad if self.media_left else x + width
                    regions = [(left, y, right - left, bottom), (x, y, width, qr_top - self.pad),
                               (x, qr_top + qr.height + self.pad, width, bottom)]
                for left, top, room, end in regions:
                    if room < self.bold.getlength("Suggested next steps") + self.bold.size * 1.5 + 2 * self.stroke:
                        continue
                    lines = wrap(suggestion.paragraph, self.body, room - 2 * self.stroke)
                    if top + (1 + len(lines)) * self.line <= end:
                        self.heading(left, top, "Suggested next steps", room)
                        for index, line in enumerate(lines, 1):
                            self.text(left, top + index * self.line, line, self.body)
                        break
        return len(pages)


def render(size, screen, now, data, page=0, *, variant=0, dimmed=False, insets=(0, 0, 0, 0), stroke=0,
           information_layout=information_pages, strip=None, qr_bounds=None, date_labels=None, tap_badges=None):
    left, top = insets[:2]
    viewport = drawable_size(size, insets)
    strip_height = strip[0].height if strip else 0
    height = viewport[1] - strip_height
    details = data.get("details") if screen.page == "details" and not screen.greeting else None
    rank = details.rank if details else None
    avatar = data.get("avatar") if rank is not None else None
    avatar_side = 0
    if avatar is not None:
        # Keep 224 pixels for text, or two thirds of a very narrow viewport.
        text_width = min(224, (2 * viewport[0] + 2) // 3)
        avatar_side = min(512, height, viewport[0] - text_width)
    canvas = Canvas((viewport[0] - avatar_side, height), variant=variant, dimmed=dimmed, stroke=stroke,
                    admin=screen.local and screen.member.role == "admin", palette=DARK if screen.page == "skills" else None)
    canvas.qr_position = None
    count = draw_page(canvas, screen, now, data, page, information_layout, rank=None if avatar_side else rank)
    content_top = top + (strip_height if strip and strip[1][1] == top else 0)
    if date_labels is not None and canvas.date_label:
        date_labels.append(canvas.date_label.moved(left, content_top))
    if tap_badges is not None and canvas.tap_frames:
        x, y = canvas.tap_position
        tap_badges.append((canvas.tap_frames, (left + x, content_top + y)))
    if qr_bounds is not None and canvas.qr_position:
        x, y, side = canvas.qr_position
        qr_bounds.append((left + x, content_top + y, side))
    image = canvas.image
    if avatar_side:
        image = ImageOps.expand(image, border=(0, 0, avatar_side, 0), fill=canvas.palette.paper)
        portrait_size = (avatar_side, avatar_side)
        portrait = avatar if avatar.size == portrait_size else avatar.resize(portrait_size, Image.Resampling.LANCZOS)
        image.paste(portrait, (canvas.w, (height - avatar_side) // 2))
    if strip:
        band, (x, y) = strip
        frame = Image.new("RGB", viewport, canvas.palette.paper)
        frame.paste(image, (0, strip_height if y == top else 0))
        frame.paste(band, (x - left, y - top))
        image = frame
    if any(insets):
        image = ImageOps.expand(image, border=insets, fill="black")
    return image, count


def snapshot_tile(side, snapshot, dimmed=False):
    photo, caption = snapshot.image, snapshot.caption
    face = font(12, True)
    width = side - 6
    # Only measure bounded strings. The entire prefixed caption must fit the actual tile.
    if snapshot.camera and len(snapshot.camera) + 1 + len(caption) <= side * 2:
        candidate = f"{snapshot.camera} {' '.join(caption.split())}"
        if face.getlength(candidate) <= width:
            caption = candidate
    lines = wrap(caption[:side * 2], face, width)
    if len(lines) > 2:
        lines = [lines[0], fit(" ".join(lines[1:]), face, width)]
    heights = [face.getbbox(line, anchor="mt")[3] for line in lines]
    band = sum(heights) + max(0, len(lines) - 1) + 4
    square = Image.new("RGB", (side, side), "black")
    scale = min(side / photo.width, (side - band) / photo.height)
    size = (max(1, round(photo.width * scale)), max(1, round(photo.height * scale)))
    image = photo.resize(size, Image.Resampling.LANCZOS, reducing_gap=2)
    square.paste(image, ((side - image.width) // 2, (side - band - image.height) // 2))
    draw = ImageDraw.Draw(square)
    y = side - band + 2
    for line, height in zip(lines, heights):
        draw.text((side // 2, y), line, anchor="mt", font=face, fill="white")
        y += height + 1
    if dimmed:
        square = square.point(lambda value: value * 2 // 3)
    return square


def draw_page(canvas, screen, now, data, page, information_layout=information_pages, *, rank=None):
    today = now.astimezone(EASTERN)
    date = f"{today:%A, %B} {today.day}"
    if screen.page == "welcome":
        canvas.greeting(screen.record_first, date)
        return 1
    if screen.greeting:
        expires_ms = screen.member.expires_ms if screen.welcome_presented_at is not None else None
        canvas.greeting(screen.member.first, date, expires_ms)
        return 1
    if screen.page == "board":
        count = canvas.board(screen, today, date, data, page)
    elif screen.page == "impact":
        return canvas.impact(data.get("information"), data.get("spotlight"), page)
    elif screen.page in ("skills", "busytimes", "workshopactivity"):
        bounds, _ = canvas.header(screen, today, date)
        if screen.page == "skills":
            skills_chart(canvas, screen, data, bounds)
        elif screen.page == "busytimes":
            busy_chart(canvas, data, bounds)
        else:
            return activity_chart(canvas, data, bounds, page)
        return 1
    elif screen.page in INFORMATION_TITLES:
        bounds, _ = canvas.header(screen, today, date)
        count = canvas.information(data.get("information"), bounds, page, information_layout)
    else:
        badge = canvas.tap_badge(screen)
        bounds, _ = canvas.header(screen, today, date, rank=rank,
                                  corner_width=badge.width + canvas.pad if badge else 0)
        count = canvas.personal(screen, data, bounds, page, badge, now)
        if badge:
            qr_above = canvas.lower_header
            if canvas.qr_position:
                _, y, side = canvas.qr_position
                qr_above = y + side / 2 < canvas.h / 2
            x = canvas.pad if canvas.media_left else canvas.w - canvas.pad - badge.width
            y = canvas.h - canvas.pad - badge.height if qr_above else canvas.pad
            canvas.tap_position = (x, y)
            canvas.image.paste(badge, canvas.tap_position)
    if count > 1:
        left = not canvas.media_left if screen.local else canvas.media_left
        x = canvas.pad if left else canvas.w - canvas.pad
        y = canvas.pad if canvas.lower_header else canvas.h - canvas.pad
        anchor = ("l" if left else "r") + ("t" if canvas.lower_header else "b")
        canvas.text(x, y, f"{page % count + 1}/{count}", canvas.small, canvas.palette.muted, anchor=anchor)
    return count
