"""Rough-work image validation and basic preprocessing (roadmap Step 5).

``inspect_upload`` decides whether an upload is acceptable (type, size, decodability).
``preprocess`` turns an accepted photo/scan into the image that analysis will read:

  1. fix EXIF orientation, flatten transparency onto white, convert to grayscale
  2. working downscale when the photo is far larger than needed
  3. estimate the paper background and divide it out (removes shadows / uneven light)
  4. stretch contrast using the detected ink, plus a mild gamma so faint pencil survives
  5. deskew: projection-profile search within ±10°
  6. crop margins around the detected ink, keeping some padding
  7. resize to the analysis size limit and encode as grayscale PNG

Every step is recorded in the returned metadata. ``preprocess`` never raises for a
decodable image: if a step fails, a minimal version (oriented, grayscale, resized) is
returned with the error noted, so a bad photo never blocks the rest of the pipeline.
The untouched original is stored separately (L0) for audit and reprocessing.
"""

from __future__ import annotations

import io
import math
import time
from dataclasses import dataclass
from typing import Optional, Tuple

import numpy as np
from PIL import Image, ImageFilter, ImageOps

# Bump when the output of `preprocess` changes; stored images from older versions can be
# re-derived from their originals (see rough_work.reprocess_outdated).
PIPELINE_VERSION = "4"

JPEG_MAGIC = b"\xff\xd8\xff"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
FORMATS = {
    "JPEG": ("image/jpeg", "jpg"),
    "PNG": ("image/png", "png"),
}

MIN_INK_DIFF = 20  # grey levels darker than local paper to count as ink
BLANK_INK_FRACTION = 0.0005  # below this, treat the page as (nearly) blank
MAX_SKEW_DEGREES = 10.0
MIN_DESKEW_DEGREES = 0.5  # smaller tilts don't hurt reading; not worth a resample
MIN_DESKEW_GAIN = 0.05  # row-profile concentration must improve by 5% (straight pages score < 1%)
SKEW_MAX_POINTS = 120_000  # ink pixels sampled for the skew search
CROP_BLOCK = 8  # crop detection works on 8x8 pixel blocks
CROP_BLOCK_MIN_INK = 4  # ink pixels for a block to count
GAMMA = 1.5

R = Image.Resampling


class ImageRejected(ValueError):
    """Upload is not an acceptable image. Carries the HTTP status to return."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class UploadInfo:
    format: str  # "JPEG" | "PNG"
    content_type: str
    extension: str
    width: int
    height: int
    size_bytes: int


@dataclass(frozen=True)
class Processed:
    data: bytes
    content_type: str
    width: int
    height: int
    meta: dict


# --------------------------------------------------------------------------- validation


def inspect_upload(data: bytes, *, max_bytes: int, max_pixels: int, min_side: int) -> UploadInfo:
    if not data:
        raise ImageRejected(422, "empty file")
    if len(data) > max_bytes:
        raise ImageRejected(413, f"image larger than {max_bytes // (1024 * 1024)} MB")
    if data.startswith(JPEG_MAGIC):
        fmt = "JPEG"
    elif data.startswith(PNG_MAGIC):
        fmt = "PNG"
    else:
        raise ImageRejected(415, "only JPG and PNG images are accepted")

    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.format != fmt:
                raise ImageRejected(415, f"file content is {im.format}, expected {fmt}")
            width, height = im.size
            if width * height > max_pixels:
                raise ImageRejected(413, f"image has {width}x{height} pixels; limit is {max_pixels:,}")
            if min(width, height) < min_side:
                raise ImageRejected(422, f"image is {width}x{height}; each side must be at least {min_side}px")
            im.load()  # full decode: catches truncated or corrupt files
    except ImageRejected:
        raise
    except Exception as exc:  # PIL raises a variety of types for bad data
        raise ImageRejected(422, f"image could not be decoded: {exc}") from exc

    content_type, ext = FORMATS[fmt]
    return UploadInfo(fmt, content_type, ext, width, height, len(data))


# ------------------------------------------------------------------------ preprocessing


def preprocess(data: bytes, *, max_edge: int, max_pixels: int) -> Processed:
    started = time.perf_counter()
    meta: dict = {"pipeline_version": PIPELINE_VERSION, "steps": [], "warnings": [], "error": None}

    with Image.open(io.BytesIO(data)) as src:
        src.load()
        orientation = src.getexif().get(0x0112, 1)
        meta["source"] = {"format": src.format, "mode": src.mode, "width": src.width, "height": src.height}
        oriented = ImageOps.exif_transpose(src)
    if orientation not in (None, 1):
        meta["steps"].append({"step": "exif_orientation", "orientation": orientation})

    gray = _to_gray(oriented)
    try:
        out = _enhance(gray, meta, max_edge, max_pixels)
    except Exception as exc:  # keep the upload usable no matter what
        meta["error"] = f"{type(exc).__name__}: {exc}"
        meta["warnings"].append("enhancement failed; stored oriented grayscale image instead")
        out = _resize(gray, meta, max_edge, max_pixels)

    buf = io.BytesIO()
    out.save(buf, "PNG")
    encoded = buf.getvalue()
    meta["output"] = {"format": "PNG", "width": out.width, "height": out.height, "bytes": len(encoded)}
    meta["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
    return Processed(encoded, "image/png", out.width, out.height, meta)


def _to_gray(im: Image.Image) -> Image.Image:
    if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        white = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        im = Image.alpha_composite(white, rgba)
    if im.mode.startswith("I"):  # 16/32-bit greyscale PNG: scale into 0..255
        arr = np.asarray(im, dtype=np.float32)
        peak = float(arr.max()) or 1.0
        return Image.fromarray(np.clip(arr * (255.0 / peak), 0, 255).astype(np.uint8), "L")
    return im.convert("L")


def _enhance(gray: Image.Image, meta: dict, max_edge: int, max_pixels: int) -> Image.Image:
    # 1. Working downscale: keep a little more than the final size so cropping doesn't
    #    leave us below the limit, but don't push 12 MP photos through numpy needlessly.
    work_edge = int(max_edge * 1.25)
    if max(gray.size) > work_edge:
        s = work_edge / max(gray.size)
        before = list(gray.size)
        gray = gray.resize((max(1, round(gray.width * s)), max(1, round(gray.height * s))), R.LANCZOS)
        meta["steps"].append({"step": "working_downscale", "from": before, "to": list(gray.size)})

    # 2. Background normalisation + ink detection.
    background = _estimate_background(gray)
    g = np.asarray(gray, dtype=np.float32)
    b = np.maximum(np.asarray(background, dtype=np.float32), 1.0)
    diff = np.clip(b - g, 0, 255)
    threshold = max(_otsu(diff.astype(np.uint8)), MIN_INK_DIFF)
    ink = diff > threshold
    # Cropping uses a laxer threshold: cutting away a faint pencil note loses evidence,
    # keeping a little extra margin costs nothing. Isolated specks are filtered in _content_box.
    faint_ink = diff > max(MIN_INK_DIFF, threshold * 0.5)
    ink_fraction = float(ink.mean())
    norm = np.clip(g / b * 255.0, 0, 255)
    del g, b, diff
    meta["ink_fraction"] = round(ink_fraction, 5)
    meta["steps"].append({"step": "background_normalize", "ink_threshold": int(threshold)})

    blank = ink_fraction < BLANK_INK_FRACTION
    meta["blank_suspected"] = blank
    if blank:
        meta["warnings"].append("very little ink detected; contrast, deskew and crop skipped")
        img = Image.fromarray(norm.astype(np.uint8), "L")
        return _resize(img, meta, max_edge, max_pixels)

    # 3. Contrast: map the darkest ink to black and the paper to pure white, then a mild gamma.
    #    "Paper" is everything above its 5th percentile (at most 12 levels below its median), so
    #    leftover lighting gradients and sensor noise become flat white instead of faint bands.
    lo = float(np.percentile(norm[ink], 5))
    if (~ink).any():
        paper_p5, paper_median = np.percentile(norm[~ink], [5, 50])
        hi = float(max(paper_p5, paper_median - 12))
    else:
        hi = 255.0
    if hi - lo >= 30:
        t = np.clip((norm - lo) / (hi - lo), 0.0, 1.0) ** GAMMA
        norm = t * 255.0
        meta["steps"].append({"step": "contrast", "ink_level": round(lo, 1), "paper_level": round(hi, 1), "gamma": GAMMA})
    else:
        meta["warnings"].append("ink and paper too similar for a contrast stretch")
    img = Image.fromarray(np.clip(norm, 0, 255).astype(np.uint8), "L")
    mask = Image.fromarray(faint_ink.astype(np.uint8) * 255, "L")

    # 4. Deskew.
    angle, gain = _estimate_skew(ink)
    del norm, ink, faint_ink
    if abs(angle) >= MIN_DESKEW_DEGREES and gain >= MIN_DESKEW_GAIN:
        img = img.rotate(angle, resample=R.BICUBIC, expand=True, fillcolor=255)
        mask = mask.rotate(angle, resample=R.NEAREST, expand=True, fillcolor=0)
        meta["steps"].append({"step": "deskew", "degrees": angle, "profile_gain": round(gain, 3)})
        meta["deskew_degrees"] = angle
    else:
        meta["deskew_degrees"] = 0.0
        meta["steps"].append(
            {"step": "deskew", "degrees": 0.0, "skipped": "no clear skew", "estimate": angle, "profile_gain": round(gain, 3)}
        )

    # 5. Crop margins.
    box = _content_box(np.asarray(mask) > 127)
    if box is not None:
        meta["steps"].append({"step": "crop", "box": list(box), "from": list(img.size)})
        img = img.crop(box)
    else:
        meta["steps"].append({"step": "crop", "skipped": "content already fills the image"})

    # 6. Resize to the analysis limit.
    return _resize(img, meta, max_edge, max_pixels)


def _estimate_background(gray: Image.Image) -> Image.Image:
    """Paper brightness at every pixel: small copy → max filter (erases strokes) → blur → upscale."""
    s = min(1.0, 256 / max(gray.size))
    small = gray.resize((max(1, round(gray.width * s)), max(1, round(gray.height * s))), R.BOX)
    small = small.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(4))
    return small.resize(gray.size, R.BILINEAR)


def _otsu(values: np.ndarray) -> int:
    hist = np.bincount(values.ravel(), minlength=256).astype(np.float64)
    levels = np.arange(256, dtype=np.float64)
    w_b = np.cumsum(hist)
    w_f = hist.sum() - w_b
    sum_b = np.cumsum(levels * hist)
    m_b = sum_b / np.maximum(w_b, 1)
    m_f = (sum_b[-1] - sum_b) / np.maximum(w_f, 1)
    between = w_b * w_f * (m_b - m_f) ** 2
    return int(np.argmax(between))


def _estimate_skew(ink: np.ndarray) -> Tuple[float, float]:
    """Angle (degrees, PIL counter-clockwise) that makes text rows sharpest, and its gain vs 0°.

    Projects ink-pixel coordinates onto the row axis for each candidate angle and scores the
    concentration of the row histogram (sum of squares). Projecting coordinates, rather than
    rotating the image, treats every angle identically: resampling would blur rotated
    candidates and bias the search towards 0°.
    """
    ys, xs = np.nonzero(ink)
    if len(ys) < 50:
        return 0.0, 0.0
    step = max(1, len(ys) // SKEW_MAX_POINTS)
    ys = ys[::step].astype(np.float64)
    xs = xs[::step].astype(np.float64)
    ys -= ys.mean()
    xs -= xs.mean()

    def score(degrees: float) -> float:
        t = np.deg2rad(degrees)
        rows = np.round(ys * np.cos(t) - xs * np.sin(t)).astype(np.int64)  # row after PIL rotate(degrees)
        hist = np.bincount(rows - rows.min()).astype(np.float64)
        return float(np.square(hist).sum())

    base = score(0.0)
    best = max((score(a), a) for a in np.arange(-MAX_SKEW_DEGREES, MAX_SKEW_DEGREES + 1e-9, 0.5))
    fine = np.arange(best[1] - 0.5, best[1] + 0.5 + 1e-9, 0.05)
    best = max([best] + [(score(a), a) for a in fine])
    gain = best[0] / base - 1.0 if base > 0 else 0.0
    return round(float(best[1]), 2), gain


def _content_box(ink: np.ndarray) -> Optional[Tuple[int, int, int, int]]:
    """Padded bounding box of the real ink. None if not worth cropping.

    Works on 8x8 blocks: a block counts when it holds a few ink pixels *and* touches another
    such block. Strokes are continuous, so even a thin faint line survives in any direction,
    while isolated specks (dust, JPEG noise) do not.
    """
    h, w = ink.shape
    hb, wb = -(-h // CROP_BLOCK), -(-w // CROP_BLOCK)
    padded = np.zeros((hb * CROP_BLOCK, wb * CROP_BLOCK), dtype=np.uint16)
    padded[:h, :w] = ink
    counts = padded.reshape(hb, CROP_BLOCK, wb, CROP_BLOCK).sum(axis=(1, 3))
    inked = counts >= CROP_BLOCK_MIN_INK
    p = np.pad(inked, 1)
    neighbours = sum(
        p[1 + dy: 1 + dy + hb, 1 + dx: 1 + dx + wb] for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dy or dx
    )
    keep = inked & (neighbours > 0)
    if not keep.any():
        return None
    rows, cols = np.nonzero(keep.any(axis=1))[0], np.nonzero(keep.any(axis=0))[0]
    top, bottom = int(rows[0]) * CROP_BLOCK, min(h, (int(rows[-1]) + 1) * CROP_BLOCK)
    left, right = int(cols[0]) * CROP_BLOCK, min(w, (int(cols[-1]) + 1) * CROP_BLOCK)
    pad = max(16, round(0.02 * max(w, h)))
    box = (max(0, left - pad), max(0, top - pad), min(w, right + pad), min(h, bottom + pad))
    bw, bh = box[2] - box[0], box[3] - box[1]
    if bw < 32 or bh < 32 or (bw * bh) / (w * h) > 0.95:
        return None
    return box


def _resize(img: Image.Image, meta: dict, max_edge: int, max_pixels: int) -> Image.Image:
    w, h = img.size
    s = min(1.0, max_edge / max(w, h), math.sqrt(max_pixels / (w * h)))
    if s < 1.0:
        img = img.resize((max(1, int(w * s)), max(1, int(h * s))), R.LANCZOS)
        meta["steps"].append({"step": "resize", "from": [w, h], "to": list(img.size)})
    return img
