"""Turn uploaded scans (PDF or JPG/PNG) into stored page images with a quality verdict.

* PDF pages are rendered with pypdfium2 (Apache-2.0/BSD; PyMuPDF is avoided because it is AGPL).
* Question-paper pages keep colour (diagrams, graphs). Answer-key pages go through the existing
  rough-work clean-up (``image_preprocessing.preprocess``: orientation, deskew, contrast).
* Every page gets a quality check before any AI call. Rejected pages are never sent to the
  model; the teacher sees them on the upload screen and can rescan at once.

Quality thresholds are placeholders: calibrate them on a few real scans from the institute.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from typing import List

import numpy as np
from PIL import Image, ImageOps

from app.services.image_preprocessing import preprocess

PDF_MAGIC = b"%PDF"
JPEG_MAGIC = b"\xff\xd8\xff"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

RENDER_DPI = 200
MAX_EDGE = 2576  # what current Claude models read at full detail
MAX_PIXELS = 3_750_000
MAX_UPLOAD_PIXELS = 60_000_000

# Quality thresholds (placeholders, see module docstring).
MIN_SHORT_SIDE = 900  # px after rendering; below this small print is unreadable
BLUR_REJECT = 12.0  # variance of the Laplacian on a 1000 px-wide greyscale copy
BLUR_WARN = 40.0
CONTRAST_WARN = 25.0  # std-dev of grey levels
BLANK_CONTRAST = 4.0  # std-dev of grey levels below this = an empty page


class UnsupportedDocument(ValueError):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass
class RenderedPage:
    page_no: int
    png: bytes
    width: int
    height: int
    quality: str  # ok | warn | rejected
    notes: List[str] = field(default_factory=list)


def detect_type(data: bytes) -> str:
    if not data or not data.strip():
        raise UnsupportedDocument(422, "the file is empty (0 bytes); choose the scan again")
    if data.startswith(PDF_MAGIC):
        return "application/pdf"
    if data.startswith(JPEG_MAGIC):
        return "image/jpeg"
    if data.startswith(PNG_MAGIC):
        return "image/png"
    raise UnsupportedDocument(415, "only PDF, JPG and PNG files are accepted")


def _pdf_images(data: bytes, max_pages: int) -> List[Image.Image]:
    import pypdfium2 as pdfium  # imported lazily: only needed for PDFs

    try:
        pdf = pdfium.PdfDocument(data)
    except Exception as exc:  # pdfium raises PdfiumError for corrupt / encrypted files
        raise UnsupportedDocument(422, f"PDF could not be opened: {exc}") from exc
    try:
        n = len(pdf)
        if n == 0:
            raise UnsupportedDocument(422, "PDF has no pages")
        if n > max_pages:
            raise UnsupportedDocument(413, f"PDF has {n} pages; the limit is {max_pages}")
        images = []
        for i in range(n):
            page = pdf[i]
            images.append(page.render(scale=RENDER_DPI / 72).to_pil().convert("RGB"))
            page.close()
        return images
    finally:
        pdf.close()


def _image(data: bytes) -> Image.Image:
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.width * im.height > MAX_UPLOAD_PIXELS:
                raise UnsupportedDocument(413, f"image has {im.width}x{im.height} pixels; too large")
            im.load()
            return ImageOps.exif_transpose(im).convert("RGB")
    except UnsupportedDocument:
        raise
    except Exception as exc:
        raise UnsupportedDocument(422, f"image could not be decoded: {exc}") from exc


def _fit(im: Image.Image) -> Image.Image:
    scale = min(1.0, MAX_EDGE / max(im.size), (MAX_PIXELS / (im.width * im.height)) ** 0.5)
    if scale < 1.0:
        im = im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))), Image.Resampling.LANCZOS)
    return im


def assess_quality(im: Image.Image) -> tuple[str, List[str]]:
    notes: List[str] = []
    verdict = "ok"
    if min(im.size) < MIN_SHORT_SIDE:
        return "rejected", [f"page is only {im.width}x{im.height}px; scan at 300 DPI"]
    gray = im.convert("L")
    if gray.width > 1000:
        gray = gray.resize((1000, max(1, int(gray.height * 1000 / gray.width))), Image.Resampling.BILINEAR)
    a = np.asarray(gray, dtype=np.float32)
    lap = a[1:-1, 1:-1] * -4 + a[:-2, 1:-1] + a[2:, 1:-1] + a[1:-1, :-2] + a[1:-1, 2:]
    sharpness = float(lap.var())
    contrast = float(a.std())
    if contrast < BLANK_CONTRAST:
        return "warn", ["page looks blank"]
    if sharpness < BLUR_REJECT:
        return "rejected", [f"page is too blurry to read (sharpness {sharpness:.0f}); rescan it"]
    elif sharpness < BLUR_WARN:
        notes.append(f"page is slightly blurry (sharpness {sharpness:.0f})")
        verdict = "warn"
    if contrast < CONTRAST_WARN:
        notes.append(f"low contrast ({contrast:.0f})")
        verdict = "warn"
    return verdict, notes


def render(data: bytes, *, keep_colour: bool, max_pages: int) -> tuple[str, List[RenderedPage]]:
    """Returns (content_type, pages). Raises UnsupportedDocument for bad files."""
    ctype = detect_type(data)
    images = _pdf_images(data, max_pages) if ctype == "application/pdf" else [_image(data)]
    pages: List[RenderedPage] = []
    for i, im in enumerate(images, start=1):
        quality, notes = assess_quality(im)
        if keep_colour or quality == "rejected":
            out = _fit(im)
            buf = io.BytesIO()
            out.save(buf, "PNG")
            png, w, h = buf.getvalue(), out.width, out.height
        else:
            src = io.BytesIO()
            im.save(src, "PNG")
            p = preprocess(src.getvalue(), max_edge=MAX_EDGE, max_pixels=MAX_PIXELS)
            png, w, h = p.data, p.width, p.height
            notes += [f"clean-up: {w_}" for w_ in p.meta.get("warnings", [])]
        pages.append(RenderedPage(i, png, w, h, quality, notes))
    return ctype, pages
