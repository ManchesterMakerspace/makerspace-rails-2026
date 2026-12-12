"""Decode one bounded upload in isolation and emit a metadata-free JPEG."""
import io
import sys
import warnings

from PIL import Image, ImageOps


def normalize(data):
    with Image.open(io.BytesIO(data), formats=("PNG", "JPEG")) as source:
        if source.width * source.height > 25_000_000 or getattr(source, "n_frames", 1) != 1:
            raise ValueError("Invalid dimensions or animation")
        source.thumbnail((1920, 1920))
        photo = ImageOps.exif_transpose(source)
        canvas = Image.new("RGB", photo.size, "white")
        if "A" in photo.getbands() or "transparency" in photo.info:
            photo = photo.convert("RGBA")
            canvas.paste(photo, mask=photo.getchannel("A"))
        else:
            canvas.paste(photo.convert("RGB"))
        canvas.save(sys.stdout.buffer, format="JPEG", quality=88)


if __name__ == "__main__":
    warnings.simplefilter("error", Image.DecompressionBombWarning)
    try:
        normalize(sys.stdin.buffer.read(10 * 1024 * 1024))
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        sys.exit(2)
