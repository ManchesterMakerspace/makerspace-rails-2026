"""Encode one full-brightness public board in RAM without delaying HDMI."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from io import BytesIO
import logging

from PIL import Image

from .render import VARIANT_COUNT, lamp_strip, render, snapshot_tile
from .state import EASTERN, Screen


LOG = logging.getLogger(__name__)
FULL_HD = (1920, 1080)
PORTRAIT_HD = (1080, 1920)


@dataclass(frozen=True)
class DisplayedBoard:
    page: int
    variant: int
    size: tuple
    page_count: int
    reusable_image: Image.Image | None


def encode_board(now, rows, page, variant, insets, stroke, image, page_count, lamps=None, snapshot=None,
                 size=FULL_HD):
    if image is None:
        # A fresh board-only screen is independent of the live member/card session.
        board = Screen(0)
        strip = lamp_strip(size, board, variant, False, insets, lamps)
        bounds = []
        image, page_count = render(size, board, now, rows, page, variant=variant,
                                   insets=insets, stroke=stroke, strip=strip, qr_bounds=bounds)
        if snapshot and bounds:
            x, y, side = bounds[0]
            image.paste(snapshot_tile(side, snapshot), (x, y))
    with BytesIO() as stream:
        image.save(stream, "PNG", compress_level=1)
        return stream.getvalue(), page_count


class WebBoard:
    """Only the kiosk loop changes this queue. Its worker gets immutable frame inputs."""

    def __init__(self, state, settings):
        self.state, self.settings = state, settings
        self.size = PORTRAIT_HD if settings.rotation in ("left", "right") else FULL_HD
        self.worker = ThreadPoolExecutor(1, "web-board")
        self.future = self.pending = self.selection = None
        self.page, self.variant, self.page_count = 0, 0, 1
        self.next_page = state.started + 8
        self.next_layout = state.started + settings.layout_interval_minutes * 60
        self.retry_at = 0
        self.encoding_token = None
        self.encoding_size = None

    def observe_rotation(self, angle):
        # Keep the last detected orientation through standby and cable loss.
        if self.settings.rotation == "auto" and angle in (0, 90, 180, 270):
            self.size = PORTRAIT_HD if angle in (90, 270) else FULL_HD

    def update(self, at, now, rows, visible=None, lamps=None, *, snapshot=None, token=None):
        if self.future is not None and self.future.done():
            try:
                png, count = self.future.result()
                if self.encoding_size == self.size:
                    self.page_count = count
                    if self.encoding_token is None:
                        self.state.publish(png)
                    else:
                        self.state.publish_snapshot(self.encoding_token, png)
            except Exception as error:
                LOG.warning("Public board image unavailable (%s). Retrying in five seconds.", type(error).__name__)
                self.selection, self.retry_at = None, at + 5
            self.future = None

        insets = self.settings.insets
        image, page_count = None, 1
        if visible is not None:
            self.page, self.variant = visible.page, visible.variant
            if visible.size == self.size:
                image, page_count = visible.reusable_image, visible.page_count
            self.next_page = at + 8
            self.next_layout = at + self.settings.layout_interval_minutes * 60
        else:
            if at >= self.next_page:
                self.page = (self.page + 1) % self.page_count
                self.next_page = at + 8
            if at >= self.next_layout:
                self.variant = (self.variant + 1) % VARIANT_COUNT
                self.next_layout = at + self.settings.layout_interval_minutes * 60

        # rows is replaced, never mutated, when public data changes. Physical
        # dimming and transient HDMI failures do not invalidate a good PNG.
        selection = (now.astimezone(EASTERN).date(), rows, self.page, self.variant, insets, lamps, token, self.size)
        if selection != self.selection:
            self.selection = selection
            self.pending = (now, rows, self.page, self.variant, insets, self.settings.font_stroke,
                            image, page_count, lamps, snapshot, self.size)
        if self.pending is not None and self.future is None and at >= self.retry_at:
            self.encoding_token = token
            self.encoding_size = self.size
            self.future = self.worker.submit(encode_board, *self.pending)
            self.pending = None

    def close(self):
        self.pending = None
        self.worker.shutdown(wait=True, cancel_futures=True)
