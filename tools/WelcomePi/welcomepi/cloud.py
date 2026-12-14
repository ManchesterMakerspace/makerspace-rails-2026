"""Measured, shop-clustered type for the single-screen Skills card."""
from collections import Counter, defaultdict, deque
from concurrent.futures import CancelledError
from dataclasses import dataclass
from functools import lru_cache
from heapq import heapify, heappop, heappush
from itertools import groupby
from math import ceil, log, sqrt
import re

from PIL import Image, ImageDraw

from .portal import FALLBACK_COLORS
from .typography import fit, font, wrap

SHORTEN = re.compile(r"\b(?:station|electric|metal|wood|machine)\b", re.I)


def ranked_skills(skills):
    ordered = sorted(skills, key=lambda s: (-s.score, s.shop.casefold(), s.name.casefold(), s.name))
    represented = Counter()
    for _, group in groupby(ordered, key=lambda s: s.score):
        shops = defaultdict(deque)
        for skill in group:
            shops[skill.shop].append(skill)
        queue = [(represented[shop], shop.casefold(), shop) for shop in shops]
        heapify(queue)
        while queue:
            _, folded, shop = heappop(queue)
            yield shops[shop].popleft()
            represented[shop] += 1
            if shops[shop]:
                heappush(queue, (represented[shop], folded, shop))


def cloud_labels(skills, shorten):
    labels = [s.name for s in skills]
    if shorten:
        labels = [" ".join(SHORTEN.sub("", label).split()).strip(" -/") or label for label in labels]
        # Restore original wording for shortened names that collide within one shop.
        per_shop = Counter((s.shop, label.casefold()) for s, label in zip(skills, labels))
        labels = [s.name if per_shop[s.shop, label.casefold()] > 1 else label for s, label in zip(skills, labels)]
    repeated = Counter(label.casefold() for label in labels)
    return [f"{label} ({s.shop})" if repeated[label.casefold()] > 1 else label
            for s, label in zip(skills, labels)]


@dataclass(frozen=True)
class Word:
    name: str
    lines: tuple
    size: int
    bold: bool
    width: int
    height: int


@dataclass(frozen=True)
class ShopCluster:
    shop: str
    color_id: str
    width: int
    height: int
    words: tuple  # (x, y, Word), relative to this cluster


def center_out(items):
    """Put the highest-priority item in the middle and alternate around it."""
    result = deque()
    for index, item in enumerate(items):
        if index % 2:
            result.appendleft(item)
        else:
            result.append(item)
    return result


def arrange(items, width, height, gap, aspect, min_width=0):
    """Compose a compact block with a wide middle and tapered ends."""
    area = sum((item.width + gap) * (item.height + gap) for item in items)
    widest = max(item.width for item in items)
    if widest > width or sum(item.width * item.height for item in items) > width * height:
        return None
    ideal_width = min(width, max(widest, min_width, ceil(sqrt(area * aspect))))
    for target in dict.fromkeys((ideal_width, width)):
        rows, widths = [], []
        for priority, item in sorted(enumerate(items), key=lambda pair: -pair[1].width):
            for index, used in enumerate(widths):
                if used + gap + item.width <= target:
                    rows[index].append((priority, item))
                    widths[index] += gap + item.width
                    break
            else:
                rows.append([(priority, item)])
                widths.append(item.width)
        block_width = max(widths)
        row_heights = [max(item.height for _, item in row) for row in rows]
        block_height = sum(row_heights) + (len(rows) - 1) * gap
        if block_height > height:
            continue
        positions, y = [], 0
        # The row containing the anchor and the longest rows belong in the interior.
        anchor = next(i for i, row in enumerate(rows) if any(priority == 0 for priority, _ in row))
        row_order = sorted(range(len(rows)), key=lambda i: (i != anchor, -widths[i], i))
        for i in center_out(row_order):
            x = (block_width - widths[i]) // 2
            for _, item in center_out(sorted(rows[i], key=lambda pair: pair[0])):
                positions.append((x, y + (row_heights[i] - item.height) // 2, item))
                x += item.width + gap
            y += row_heights[i] + gap
        return block_width, block_height, tuple(positions)
    return None


def measure_word(label, size, bold, target, width, stroke):
    face = font(size, bold)
    longest = max((ceil(face.getlength(word)) for word in label.split()), default=0)
    if longest + 2 * stroke > width:
        return None
    limit = min(width - 2 * stroke, max(longest, target - 2 * stroke))
    if face.getlength(label) > limit:
        # A balanced wrap keeps a multiword tool together without a single word dangling.
        line_count = ceil(face.getlength(label) / max(1, limit))
        limit = max(longest, min(limit, ceil(face.getlength(label) / line_count * 1.15)))
    lines = tuple(wrap(label, face, limit, break_words=False))
    boxes = [face.getbbox(line, anchor="lt", stroke_width=stroke) for line in lines]
    if not boxes:
        return None
    w = max(right - left for left, _, right, _ in boxes)
    h = sum(bottom - top for _, top, _, bottom in boxes) + (len(lines) - 1) * 2
    return Word(label, lines, size, bold, w, h) if w <= width else None


def spread_positions(items, width, height):
    """Preserve edge order and stagger a single row or column along its free axis."""
    single_column = all(abs(2 * x + item.width - width) <= 1 for x, _, item in items)
    single_row = all(abs(2 * y + item.height - height) <= 1 for _, y, item in items)
    for x, y, item in items:
        fx = x / (width - item.width) if width > item.width else 0.5
        fy = y / (height - item.height) if height > item.height else 0.5
        spread_x = 0.2 + 0.6 * fy if single_column else fx
        spread_y = 0.2 + 0.6 * fx if single_row else fy
        yield x, y, item, spread_x, spread_y


def spread_clusters(composition, width, height):
    """Distribute spare pixels after fitting. Every shop keeps a disjoint rectangle."""
    packed_w, packed_h, clusters = composition
    # Leave a small breathing margin on sparse screens. A dense cloud can use it.
    target_w = max(packed_w, round(width * 0.94))
    target_h = max(packed_h, round(height * 0.92))
    inset_x, inset_y = (width - target_w) // 2, (height - target_h) // 2
    # Favor the space between shops. A single workshop can use the entire area.
    inside = 0.45 if len(clusters) > 1 else 1.0
    result = []
    for x, y, cluster, shop_x, shop_y in spread_positions(clusters, packed_w, packed_h):
        left = round(x * target_w / packed_w)
        top = round(y * target_h / packed_h)
        extra_w = round((x + cluster.width) * target_w / packed_w) - left - cluster.width
        extra_h = round((y + cluster.height) * target_h / packed_h) - top - cluster.height
        dx, dy = round(extra_w * inside), round(extra_h * inside)
        left += round((extra_w - dx) * shop_x)
        top += round((extra_h - dy) * shop_y)
        words = []
        for wx, wy, word, fx, fy in spread_positions(cluster.words, cluster.width, cluster.height):
            words.append((wx + round(dx * fx), wy + round(dy * fy), word))
        expanded = ShopCluster(cluster.shop, cluster.color_id, cluster.width + dx, cluster.height + dy, tuple(words))
        result.append((inset_x + left, inset_y + top, expanded))
    return tuple(result)


def cloud_layout(skills, floor, width, height, stroke, cancel=None):
    ranked = tuple(ranked_skills(skills))
    if not ranked:
        return (), 0
    low, high = log(ranked[-1].score), log(ranked[0].score)
    weights = [(log(s.score) - low) / (high - low) if high > low else 0 for s in ranked]
    promoted = ranked[0].promoted_by is not None
    if promoted:
        weights[0] = 1  # A live approval can also be the only tool in the cloud.
    # Reuse glyph measurements across fit attempts for this frame only.
    measure = lru_cache(maxsize=2048)(measure_word)
    aspect = max(0.6, min(3.2, width / max(1, height)))
    gap = max(4, floor // 2)
    target = min(width, max(8 * floor, round(width * 0.48)))
    stroke = max(stroke, 1)

    def place(candidates, labels, cap, available_height):
        if not candidates or available_height <= 0:
            return None
        groups = defaultdict(list)
        area = 0
        # A one-point lead can round away. Reserve the top 10% for a live approval when it fits.
        ordinary_cap = max(floor, cap - round(cap / 10)) if promoted else cap
        for i in candidates:
            if cancel is not None and cancel.is_set():
                raise CancelledError()
            s = ranked[i]
            size = cap if promoted and i == 0 else floor + round(weights[i] * (ordinary_cap - floor))
            word = measure(labels[i], size, weights[i] >= 0.6, target, width, stroke)
            if word is None:
                return None
            area += word.width * word.height
            if area > width * available_height:
                return None
            groups[(s.shop, s.color_id)].append(word)
        clusters = []
        for (shop, color_id), words in groups.items():
            local = arrange(words, width, available_height, gap, min(2.4, aspect + 0.4))
            if local is None:
                return None
            clusters.append(ShopCluster(shop, color_id, *local))
        # Keep more space between shops than between tools within a shop.
        for separation in (floor * 2, floor):
            composition = arrange(clusters, width, available_height, separation, aspect, min_width=width * 4 // 5)
            if composition:
                return spread_clusters(composition, width, available_height)
        return None

    caps = (3 * floor, floor * 5 // 2, 2 * floor, floor * 3 // 2)
    caps += (floor + 1, floor) if promoted else (floor,)
    for shorten in (False, True):
        labels = cloud_labels(ranked, shorten)
        for cap in caps:
            result = place(range(len(ranked)), labels, cap, height)
            if result is not None:
                return result, 0

    # A long unbreakable name can be unrenderable even on its own. It still
    # contributes to the overflow count. All remaining candidates keep rank order.
    candidates = [i for i, label in enumerate(labels) if measure(label, floor, weights[i] >= 0.6, target, width, stroke)]
    available = height - 2 * floor
    lo, hi, best = 0, len(candidates), ()
    while lo < hi:
        mid = (lo + hi + 1) // 2
        result = place(candidates[:mid], labels, floor, available)
        if result is None:
            hi = mid - 1
        else:
            lo, best = mid, result
    for cap in caps[:-1]:
        result = place(candidates[:lo], labels, cap, available)
        if result is not None:
            best = result
            break
    return best, len(ranked) - lo


def luminance(color):
    channels = [v / 255 for v in bytes.fromhex(color[1:])]
    linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in channels]
    return sum(a * b for a, b in zip(linear, (0.2126, 0.7152, 0.0722)))


def draw_cloud(skills, size, width, height, stroke, paper, ink, palette, cancel=None):
    """Measure and paint on a worker. HDMI only blits the completed RGB panel."""
    image = Image.new("RGB", (width, height), paper)
    draw = ImageDraw.Draw(image)
    colors = dict(palette)
    legend = sorted({(s.shop, colors.get(s.color_id, "#1976d2")) for s in skills}, key=lambda pair: pair[0].casefold())
    small = font(max(12, size * 4 // 5))
    dot = max(5, small.size // 2)
    entries = [(shop, color, dot + size // 2 + ceil(small.getlength(shop))) for shop, color in legend]
    legend_width = sum(entry[2] + size for entry in entries) - size
    if legend_width <= width and height >= size * 5:
        x = (width - legend_width) // 2
        height -= size * 2
        y = height + size
        for shop, color, entry_width in entries:
            draw.ellipse((x, y - dot // 2, x + dot, y + dot // 2), fill=color)
            draw.text((x + dot + size // 2, y), shop, font=small, fill=ink, anchor="lm")
            x += entry_width + size

    clusters, missing = cloud_layout(skills, size, width, height, stroke, cancel)
    if missing:
        label = f"{missing} more tool{'s' if missing != 1 else ''} had checkouts"
        draw.text((width // 2, height - size), label, font=small, fill=ink, anchor="mm")

    background = luminance(paper)
    for left, top, cluster in clusters:
        color = colors.get(cluster.color_id, "#1976d2")
        light = luminance(color)
        contrast = (max(light, background) + 0.05) / (min(light, background) + 0.05)
        for x, y, word in cluster.words:
            if cancel is not None and cancel.is_set():
                raise CancelledError()
            face = font(word.size, word.bold)
            large = word.size >= 24 or (word.bold and word.size >= 19)
            needs_outline = contrast < (3 if large else 4.5)
            # The halo supplies a locally contrasting background for the actual shop hue.
            outline = ("black" if light > 0.179 else "white") if needs_outline else color
            border = max(stroke, int(needs_outline))
            line_y = top + y
            for line in word.lines:
                x0, y0, x1, y1 = face.getbbox(line, anchor="lt", stroke_width=border)
                line_x = left + x + (word.width - (x1 - x0)) // 2
                draw.text((line_x - x0, line_y - y0), line, font=face, anchor="lt", fill=color,
                          stroke_width=border, stroke_fill=outline)
                line_y += y1 - y0 + 2
    return image


def skills_chart(canvas, screen, data, bounds):
    skills = data.get("information")
    top, bottom = bounds
    if skills is not None and not screen.wild and (days := screen.next_skills_days):
        cue = f"Tap again for {days} days"
        top, bottom, footer = canvas.reserve_footer(bounds, canvas.line, canvas.pad // 2)
        canvas.text(canvas.w // 2, footer, fit(cue, canvas.bold, canvas.width), canvas.bold, anchor="mt")
    if data.get("skills_error"):
        message = "Sign-off data temporarily unavailable"
    elif skills is None:
        message = "Loading sign-offs…"
    elif not skills:
        message = "No new tool sign-offs in this period"
    else:
        renderer = data.get("draw_cloud", draw_cloud)
        palette = tuple(data.get("shop_colors", FALLBACK_COLORS).items())
        image = renderer(skills, canvas.body.size, canvas.width, max(1, bottom - top), canvas.stroke,
                         canvas.palette.paper, canvas.palette.ink, palette)
        if image is not None:
            canvas.image.paste(image, (canvas.pad, top))
            return
        message = "Cloud temporarily unavailable" if data.get("cloud_error") else "Laying out tool names…"
    canvas.text(canvas.pad, top, fit(message, canvas.body, canvas.width), canvas.body)
