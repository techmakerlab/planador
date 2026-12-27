"""Screenshots as the planner sees them, and the mapping back to screen pixels."""

from __future__ import annotations

import io
import math
import time
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageStat

THUMB = (96, 60)


def fit_size(width: int, height: int, max_edge: int) -> tuple[int, int]:
    """Size with the long edge capped at max_edge, aspect kept, never upscaled."""
    long_edge = max(width, height)
    if long_edge <= max_edge:
        return width, height
    s = max_edge / long_edge
    return max(1, round(width * s)), max(1, round(height * s))


def encode_jpeg(img: Image.Image, quality: int = 75) -> bytes:
    if img.mode != "RGB":
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def thumbnail(img: Image.Image) -> Image.Image:
    return img.convert("L").resize(THUMB, Image.Resampling.BILINEAR)


def diff_score(a: Image.Image | None, b: Image.Image) -> float:
    """Mean absolute difference of two gray thumbnails, 0..255. None -> 255."""
    if a is None:
        return 255.0
    return float(ImageStat.Stat(ImageChops.difference(a, b)).mean[0])


FINE = (384, 240)


def fine_thumbnail(img: Image.Image) -> Image.Image:
    return img.convert("L").resize(FINE, Image.Resampling.BILINEAR)


Box = tuple[int, int, int, int]  # (left, top, right, bottom)


def same_screen(a: Image.Image, b: Image.Image, level: int = 24, skip: list[Box] | tuple = ()) -> bool:
    """True when no part of two fine thumbnails differs visibly (a few typed
    characters or a new dialog count as a change; JPEG-like noise does not).
    What falls in the `skip` boxes (Frame.fine_box) is not looked at."""
    diff = ImageChops.difference(a, b).point(lambda p: 255 if p > level else 0)
    for box in skip:
        diff.paste(0, box)
    return diff.getbbox() is None


def mostly_covered(boxes: list[Box], limit: float = 0.95) -> bool:
    """True when the boxes leave too little of a fine thumbnail to judge by."""
    mask = Image.new("L", FINE, 0)
    for box in boxes:
        mask.paste(255, box)
    return mask.histogram()[255] >= limit * FINE[0] * FINE[1]


@dataclass
class Frame:
    """One screenshot. `image` is what the planner is shown (already
    downscaled); `screen` is the captured area in input coordinates
    (left, top, width, height)."""

    image: Image.Image
    screen: tuple[int, int, int, int]
    t: float

    @property
    def size(self) -> tuple[int, int]:
        return self.image.size

    def jpeg(self, quality: int = 75) -> bytes:
        return encode_jpeg(self.image, quality)

    def to_screen(self, x: float, y: float) -> tuple[int, int]:
        """A point of the image (pixel centre) -> screen coordinates."""
        iw, ih = self.image.size
        left, top, sw, sh = self.screen
        sx = left + (x + 0.5) * sw / iw
        sy = top + (y + 0.5) * sh / ih
        return (
            min(left + sw - 1, max(left, math.floor(sx))),
            min(top + sh - 1, max(top, math.floor(sy))),
        )

    def to_image(self, sx: float, sy: float) -> tuple[int, int]:
        """A screen point -> image coordinates (clamped to the image)."""
        iw, ih = self.image.size
        left, top, sw, sh = self.screen
        x = (sx - left + 0.5) * iw / sw
        y = (sy - top + 0.5) * ih / sh
        return (min(iw - 1, max(0, math.floor(x))), min(ih - 1, max(0, math.floor(y))))

    def fine_box(self, rect: Box | None) -> Box | None:
        """A screen rectangle in fine-thumbnail pixels, one pixel generous on
        each side (downscaling bleeds across edges). None when it is missing or
        off this screen."""
        if rect is None:
            return None
        left, top, sw, sh = self.screen
        x0 = max(0, math.floor((rect[0] - left) * FINE[0] / sw))
        y0 = max(0, math.floor((rect[1] - top) * FINE[1] / sh))
        x1 = min(FINE[0], math.ceil((rect[2] - left) * FINE[0] / sw))
        y1 = min(FINE[1], math.ceil((rect[3] - top) * FINE[1] / sh))
        if x1 <= x0 or y1 <= y0:
            return None
        return (max(0, x0 - 1), max(0, y0 - 1), min(FINE[0], x1 + 1), min(FINE[1], y1 + 1))

    def scroll_scale(self) -> float:
        """Screen pixels per image pixel (vertical)."""
        return self.screen[3] / self.image.size[1]


def make_frame(raw: Image.Image, origin: tuple[int, int], max_edge: int) -> Frame:
    """Downscale a raw capture for the planner. `origin` is the capture's top-left in input coordinates."""
    w, h = raw.size
    size = fit_size(w, h, max_edge)
    img = raw if size == raw.size else raw.resize(size, Image.Resampling.LANCZOS)
    if img.mode != "RGB":
        img = img.convert("RGB")
    return Frame(img, (origin[0], origin[1], w, h), time.monotonic())
