"""One HDMI-only tool visit. Futures belong to this visit, never to the LAN board."""
import logging
from math import ceil
from threading import Event

from PIL import Image

from . import portal
from .blueprint import Blueprint, bar_height, ease, grid, layout, mix, notice, pulse
from .discovery import FULL, catalog, choose
from .render import drawable_size
from .tool_card import Card
from .tool_delivery import deliver, illustration, public_code


LOG = logging.getLogger(__name__)
INTERVAL = .1
EXPLORE = 90


def load(rails, now, base, palette, custom_headers=()):
    try:
        palette = portal.shop_colors(base, custom_headers)
    except Exception as error:
        LOG.warning("Tool colors unavailable (%s)", type(error).__name__)
    return catalog(rails.db, now, palette)


def make_card(tool, base, size, media, custom_headers=()):
    media = media or illustration(base, tool.key, custom_headers)
    try:
        return media, Card(tool, media, size)
    except (OSError, ValueError):
        if media[1]:
            raise
        media = public_code(base, tool.key, custom_headers)
        return media, Card(tool, media, size)


def prepare_reveal(art, base, size, media, custom_headers=()):
    # Build the inset, overview and first page during the tour. Only native
    # resizes and compositing remain on the critical path of the 400 ms pop.
    map_size, card_size, _ = layout(size)
    media, card = make_card(art.tool, base, card_size, media, custom_headers)
    background = grid(size)
    view, center = art.frame(map_size, art.end, explore=True)
    if center:
        pulse(view, center, 0)
    background.paste(view)
    return media, card, background, card.page(0, EXPLORE)


class Tour:
    def __init__(self, kiosk):
        self.kiosk = kiosk
        self.visit = kiosk.screen.visit
        self.seen = set()
        self.cancelled = Event()
        self.size = self.card_size = self.art = self.tool = self.card = self.media = None
        self.started = self.reveal = self.shown = self.claim = self.attachment = None
        self.mode = "loading"
        self.since = self.due = kiosk.clock()
        self.last = self.patch = self.background = self.pop = None
        self.job = kiosk.work.submit(load, kiosk.rails, kiosk.wall(), kiosk.settings.rails_uri, kiosk.shop_colors,
                                     kiosk.settings.rails_http_headers)

    def close(self):
        self.cancelled.set()
        if self.job:
            self.job.cancel()

    def change(self, mode, at):
        self.mode, self.since, self.due = mode, at, at
        self.last = self.patch = None

    def next_tool(self, at):
        self.tool = choose(self.rows, self.seen)
        if not self.tool:
            self.change("done", at)
            return
        self.seen.add(self.tool.key)
        self.art = self.card = self.media = self.attachment = self.background = self.pop = None
        self.started = self.reveal = self.shown = self.claim = None
        self.change("mapping", at)
        self.job = self.kiosk.work.submit(Blueprint, self.tool)

    def prepare(self):
        self.job = self.kiosk.work.submit(prepare_reveal, self.art, self.kiosk.settings.rails_uri,
                                          self.size, self.media, self.kiosk.settings.rails_http_headers)

    def advance(self, at):
        if self.mode == "tour" and self.art and self.started is not None:
            if self.job:
                self.job.cancel()
                self.job = None
            self.origin = self.art.camera(at - self.started)
            self.shown = self.claim = None
            self.change("return", at)

    def collect(self, sequence, at):
        if (self.mode != "tour" or self.shown is None or not self.shown <= at < self.shown + EXPLORE
                or not self.attachment or self.kiosk.display.lost_signal or not self.kiosk.display.output):
            return False
        self.claim = sequence
        self.change("checking", at)
        return True

    def send(self, member, at):
        self.claim = None
        self.change("sending", at)
        k = self.kiosk
        self.job = k.work.submit(deliver, k.rails, k.ledger, k.settings.rails_uri, member,
                                 self.tool, self.attachment, k.wall, self.cancelled)

    def tick(self, at):
        if self.job and self.job.done():
            job, self.job = self.job, None
            if job.exception():
                # Never log a signed upload URL, a response body or a document.
                LOG.warning("Tool discovery %s failed (%s)", self.mode, type(job.exception()).__name__)
                self.change("failed" if self.mode == "sending" else "unavailable", at)
            elif self.mode == "loading":
                self.rows = job.result()
                self.next_tool(at)
            elif self.mode == "mapping":
                self.art = job.result()
                self.change("tour", at)
                if self.size:
                    self.prepare()
            elif self.mode == "tour":
                self.media, self.card, self.background, first = job.result()
                self.pop = first if self.shown is None else None
                if self.background.size != self.size:
                    self.card = self.background = self.pop = None
                    self.prepare()
                elif self.started is not None and at >= self.started + self.art.located + 5:
                    self.due = at
            elif self.mode == "sending":
                self.change("won" if job.result() else "failed", at)

        age = at - self.since
        if (self.mode == "return" and age >= .9) or (self.mode == "won" and age >= 2.3):
            self.next_tool(at)
        elif self.mode == "failed" and age >= 3:
            self.change("tour", at)
            if self.card is None and not self.job:
                self.prepare()
        if self.mode == "tour" and self.shown is not None and at >= self.shown + EXPLORE:
            self.change("done", at)
        elif ((self.mode == "checking" and age >= 10) or (self.mode == "unavailable" and age >= 3)
              or (self.mode in ("mapping", "loading", "sending") and age >= 60)
              or (self.mode == "tour" and self.shown is None and age >= 120)):
            self.change("done", at)
        return self.mode != "done"

    def present(self, output, image, position=None):
        x, y, _, _ = self.kiosk.settings.insets
        if position is not None:
            output.present_strip(image, (x + position[0], y + position[1]))
        elif output.size == image.size:
            output.present(image)
        else:
            full = Image.new("RGB", output.size)
            full.paste(image, (x, y))
            output.present(full)

    def paint(self, output, at, force=False):
        size = drawable_size(output.size, self.kiosk.settings.insets)
        if self.size != size:
            self.size = size
            _, self.card_size, self.pos = layout(size)
            self.background = self.attachment = self.card = self.pop = None
            if self.mode == "tour" and not self.job:
                self.prepare()
            force = True
        if not force and at < self.due:
            return
        if force:
            self.last = self.patch = None
        self.due = float("inf")
        if self.mode == "return":
            camera = mix(self.origin, FULL, ease((at - self.since) / .9))
            self.draw_map(output, camera, at, "return")
            self.due = at + INTERVAL
        elif self.mode == "tour":
            self.animate(output, at)
        elif self.mode == "won":
            self.celebrate(output, at)
        elif self.last != self.mode:
            message = {"checking": "Checking member card", "sending": "Sending to Slack",
                       "failed": "Could not send to Slack",
                       "unavailable": "Tool catalog unavailable"}.get(self.mode, "Discovering a tool")
            self.present(output, notice(size, message))
            self.last = self.mode

    def celebrate(self, output, at):
        w, h = self.size
        if self.last != "won":
            self.background = notice(self.size, "Card collected!", True)
            self.present(output, self.background)
            self.last = "won"
        else:
            side = round(min(w, h) * .76)
            x, y = (w - side) // 2, round(h * .42) - side // 2
            tile = self.background.crop((x, y, x + side, y + side))
            amount = max(0, 1 - (at - self.since) / .7)
            edge = round(side * (1 + .28 * amount))
            zoom = tile.resize((edge, edge), Image.Resampling.NEAREST)
            d = (edge - side) // 2
            self.present(output, zoom.crop((d, d, d + side, d + side)), (x, y))
        if at - self.since < .7:
            self.due = at + INTERVAL

    def draw_map(self, output, camera, elapsed, phase):
        # Reuse the stationary chrome and crop the pulse from the unmarked artwork.
        w, h = self.size
        pad = bar_height(self.size)
        if phase in ("zoom", "return") and self.last == phase:
            view, center = self.art.view((w, h - 2 * pad), camera, True)
            if center:
                pulse(view, center, elapsed)
            self.present(output, view, (0, pad))
        elif phase == "pulse" and self.last == phase and self.patch:
            region, pos, center = self.patch
            part = region.copy()
            pulse(part, center, elapsed)
            self.present(output, part, pos)
        else:
            frame, center = self.art.frame(self.size, camera, phase != "discover")
            if center:
                x, y = center
                if phase == "pulse":
                    left, top = max(0, x - 36), max(0, y - 36)
                    self.patch = (frame.crop((left, top, min(w, x + 37), min(h, y + 37))),
                                  (left, top), (x - left, y - top))
                pulse(frame, center, elapsed)
            self.present(output, frame)
        self.last = phase

    def animate(self, output, at):
        elapsed = 0 if self.started is None else at - self.started
        if elapsed < 2:
            if self.last != "discover":
                self.draw_map(output, FULL, elapsed, "discover")
            if self.started is None:
                self.started = self.kiosk.clock()
            self.due = self.started + 2
        elif elapsed < 4:
            if self.last != "pulse" or self.tool.place.target:
                self.draw_map(output, FULL, elapsed, "pulse")
            self.due = at + INTERVAL if self.tool.place.target else self.started + 4
        elif elapsed < self.art.located:
            if self.art.camera(elapsed) != FULL or self.tool.place.target:
                self.draw_map(output, self.art.camera(elapsed), elapsed, "zoom")
                self.due = at + INTERVAL
            else:
                if self.last != "hold":
                    self.draw_map(output, FULL, elapsed, "hold")
                self.due = self.started + self.art.located
        elif elapsed < self.art.located + 5 or self.card is None:
            if self.last != "hold":
                self.draw_map(output, self.art.end, 0, "hold")
            if elapsed < self.art.located + 5:
                self.due = self.started + self.art.located + 5
        else:
            self.explore(output, at)

    def explore(self, output, at):
        if self.reveal is None:
            self.reveal = at
        age = 0 if self.shown is None else max(0, at - self.shown)
        page = int(age / 8) % len(self.card.detail.pages)
        remaining = ceil(EXPLORE - age)
        x, y = self.pos
        w, h = self.card_size
        if self.last != ("page", page):
            if self.pop is None:
                self.pop = self.card.page(page, remaining)
            image = self.pop
            if at < self.reveal + .4:
                t = (at - self.reveal) / .4 - 1
                scale = 1 + .72 * (2.7 * t ** 3 + 1.7 * t ** 2)
                pop = image.resize((round(w * scale), round(h * scale)), Image.Resampling.NEAREST)
                left, top = max(0, x - w // 20), max(0, y - h // 20)
                if self.last == "reveal":
                    frame = self.background.crop((left, top, min(self.size[0], x + w + w // 20),
                                                   min(self.size[1], y + h + h // 20)))
                    pos = (left, top)
                else:
                    frame = self.background.copy()
                    left = top = 0
                    pos = None
                frame.paste(pop, (x - left + (w - pop.width) // 2, y - top + (h - pop.height) // 2))
                self.present(output, frame, pos)
                self.last = "reveal"
                self.due = at + INTERVAL
                return
            self.pop = None
            if isinstance(self.last, tuple) and self.last[0] == "page":
                self.present(output, image, self.pos)
            else:
                frame = self.background.copy()
                frame.paste(image, self.pos)
                self.present(output, frame)
            self.last, self.attachment = ("page", page), image
            if self.shown is None:
                self.shown = self.kiosk.clock()
        else:
            # Redraw only the countdown, including the backing enamel.
            box, strip = self.card.countdown(remaining)
            self.present(output, strip, (x + box[0], y + box[1]))
            self.attachment.paste(strip, box)
        self.due = self.shown + int(age) + 1
