"""Synthetic page images for tests: text-like strokes on paper, no real handwriting needed."""

from __future__ import annotations

import io
import random
from typing import Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont


def text_page(
    size: Tuple[int, int] = (1600, 2100),
    *,
    angle: float = 0.0,
    margin: int = 260,
    ink: int = 70,
    paper: int = 205,
    lines: int = 12,
    shade: float = 0.25,
    fmt: str = "JPEG",
    seed: int = 0,
    blank: bool = False,
    stroke: int = 7,
    line_fill: float = 1.0,
    glyphs: bool = False,
    exif_orientation: Optional[int] = None,
) -> bytes:
    """A 'photo' of a page: rows of word-like strokes, optional skew and uneven lighting.

    ``line_fill`` < 1 leaves each line partly empty (sparse rough work); ``stroke`` sets pen width.
    ``glyphs`` writes real characters (Pillow's bundled font) instead of strokes: sparse pages
    with no long baselines, the hard case for deskew.
    """
    rng = random.Random(seed)
    w, h = size
    img = Image.new("L", size, paper)
    d = ImageDraw.Draw(img)
    if glyphs and not blank:
        font = ImageFont.load_default(size=64)
        gap = (h - 2 * margin) / lines
        for i in range(lines):
            words = ["".join(rng.choice("abcdefghkmnpqrstuvwxyz=+-()/^0123456789") for _ in range(rng.randint(2, 6)))
                     for _ in range(rng.randint(2, 5))]
            d.text((margin + rng.randint(-20, 20), margin + i * gap), "  ".join(words), fill=ink, font=font)
    elif not blank:
        gap = (h - 2 * margin) / lines
        for i in range(lines):
            y = margin + i * gap + gap * 0.3
            x = margin
            end = margin + (w - 2 * margin) * line_fill * rng.uniform(0.6, 1.0)
            while x < end - 60:
                word = rng.randint(40, 160)
                d.line([(x, y), (x + word, y)], fill=ink, width=stroke)
                for _ in range(word // 25):
                    ax = x + rng.randint(0, word)
                    d.line([(ax, y), (ax + rng.randint(-6, 6), y - rng.randint(15, 35))], fill=ink, width=max(1, stroke - 2))
                x += word + rng.randint(25, 50)
    if angle:
        img = img.rotate(angle, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=paper)
    if shade:
        arr = np.asarray(img, dtype=np.float32)
        xx = np.linspace(0.0, 1.0, w)[None, :]
        yy = np.linspace(0.0, 1.0, h)[:, None]
        arr = arr * (1.0 - shade * (0.6 * xx + 0.4 * yy))
        img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "L")

    buf = io.BytesIO()
    if fmt == "JPEG":
        kwargs = {"quality": 90}
        if exif_orientation:
            exif = Image.Exif()
            exif[0x0112] = exif_orientation
            kwargs["exif"] = exif
        img.convert("RGB").save(buf, "JPEG", **kwargs)
    elif fmt == "PNG":
        img.save(buf, "PNG")
    else:
        img.convert("RGB").save(buf, fmt)
    return buf.getvalue()


def decode(data: bytes) -> Image.Image:
    im = Image.open(io.BytesIO(data))
    im.load()
    return im
