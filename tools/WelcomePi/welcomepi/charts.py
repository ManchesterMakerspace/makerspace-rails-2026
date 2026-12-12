"""Weekday and workshop heatmaps for HDMI information cards."""
from math import ceil

from .typography import fit


WEEKDAYS = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")


def heat_color(value, maximum):
    fraction = value / max(1, maximum)
    return tuple(round(a + (b - a) * fraction) for a, b in zip((229, 245, 228), (0, 124, 69)))


def heat_grid(canvas, bounds, rows, labels, maximum, unit, missing_label):
    top, bottom = bounds
    face = canvas.small
    left = canvas.pad + min(canvas.width // 3, ceil(max(face.getlength(name) for name, _ in rows)) + canvas.pad)
    width = canvas.w - canvas.pad - left
    grid_bottom = bottom - 2 * canvas.line
    if grid_bottom <= top or width < len(labels):
        return
    columns = len(labels)
    for index, (name, cells) in enumerate(rows):
        y = top + index * (grid_bottom - top) // len(rows)
        end_y = top + (index + 1) * (grid_bottom - top) // len(rows)
        canvas.text(canvas.pad, (y + end_y) // 2, fit(name, face, left - canvas.pad - 4), face, anchor="lm")
        for col, value in enumerate(cells):
            x = left + col * width // columns
            right = left + (col + 1) * width // columns - 1
            box = (x, y, right, max(y, end_y - 1))
            unknown = value is None
            canvas.draw.rectangle(box, fill=canvas.palette.paper if unknown else heat_color(value, maximum),
                                  outline=canvas.palette.line)
            if unknown:
                canvas.draw.line((x, box[3], right, y), fill=canvas.palette.line)
    previous = -1000
    for col, label in enumerate(labels):
        x = left + (col + 0.5) * width / columns
        half = face.getlength(label) / 2
        if label and x - half > previous + 3:
            canvas.text(round(x), grid_bottom + 2, label, face, anchor="mt")
            previous = x + half
    y = bottom - canvas.line
    label = f"{unit}   0"
    canvas.text(canvas.pad, y, label, face)
    x = canvas.pad + ceil(face.getlength(label)) + 4
    steps = 5 if maximum else 1
    for step in range(steps):
        canvas.draw.rectangle((x, y, x + face.size - 1, y + face.size - 1),
                              fill=heat_color(step, max(1, steps - 1)), outline=canvas.palette.line)
        x += face.size
    legend = f"{maximum}    /  {missing_label}" if maximum else f" /  {missing_label}"
    canvas.text(x + 4, y, fit(legend, face, canvas.w - canvas.pad - x - 4), face)


def busy_chart(canvas, data, bounds):
    cells = data.get("previous_busy_grid") or data.get("busy_grid") or [None] * 168
    days = data.get("busy_days", 0)
    peak = max((n for n in cells if n is not None), default=0)
    progress = "Last 7 days" if days == 7 else f"{days * 24} of 168 hours loaded"
    if "previous_busy_grid" in data:
        progress = f"Last 7 days · Refreshing ({days}/7)"
    if data.get("busy_error"):
        progress += " · Read failed, retry pending"
    canvas.text(canvas.pad, bounds[0], fit(progress, canvas.bold, canvas.width), canvas.bold)
    rows = [(name, cells[i * 24:(i + 1) * 24]) for i, name in enumerate(WEEKDAYS)]
    heat_grid(canvas, (bounds[0] + canvas.line, bounds[1]), rows, tuple(map(str, range(24))), peak,
              "Check-ins per local hour", "No coverage")


def activity_chart(canvas, data, bounds, page):
    activity = data.get("activity", ())
    if not activity:
        canvas.text(canvas.pad, bounds[0], fit("Waiting for workshop sensor data", canvas.body, canvas.width), canvas.body)
        return 1
    capacity = max(1, (bounds[1] - bounds[0] - canvas.line * 2) // canvas.line)
    pages = ceil(len(activity) / capacity)
    first = (page % pages) * capacity
    rows = [(name, [None if value == 255 else value for value in cells])
            for name, cells in activity[first:first + capacity]]
    heat_grid(canvas, bounds, rows, ("−2h", "", "", "", "", "", "−1h", "", "", "", "", "Now"),
              100, "Peak sensor signal", "No report")
    return pages
