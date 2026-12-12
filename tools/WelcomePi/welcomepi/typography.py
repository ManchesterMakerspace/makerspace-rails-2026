"""Pillow font selection and text measurements shared by kiosk renderers."""
from functools import lru_cache
from threading import get_ident

from PIL import ImageFont


def font(size, bold=False):
    # FreeType faces have mutable glyph slots. The HDMI and web renderers run concurrently.
    return _font(get_ident(), size, bold)


@lru_cache(maxsize=48)
def _font(_thread, size, bold):
    weight = "Bold" if bold else "Regular"
    for filename in (f"/usr/share/fonts/truetype/roboto/unhinted/RobotoTTF/Roboto-{weight}.ttf",
                     f"Roboto-{weight}.ttf", "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf",
                     "arialbd.ttf" if bold else "arial.ttf"):
        try:
            return ImageFont.truetype(filename, size)
        except OSError:
            continue
    raise OSError("Install fonts-dejavu-core or fonts-roboto")


def wrap(text, face, width, *, break_words=True):
    words = str(text).split()
    lines, line = [], ""
    for word in words:
        combined = (line + " " + word).strip()
        if face.getlength(combined) <= width:
            line = combined
            continue
        if line:
            lines.append(line)
        if not break_words or face.getlength(word) <= width:
            line = word
            continue
        line = ""
        # Long URLs and other unbroken text still have to fit the frame.
        for char in word:
            if line and face.getlength(line + char) > width:
                lines.append(line)
                line = ""
            line += char
    return lines + [line] if line else lines


def fit(text, face, width):
    if face.getlength(text) <= width:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if face.getlength(text[:mid] + "…") <= width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + "…"
