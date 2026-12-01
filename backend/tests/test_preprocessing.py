import io

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter, ImageFont

import app.services.image_preprocessing as ip
from app.services.image_preprocessing import ImageRejected, inspect_upload, preprocess
from tests.images import decode, text_page

LIMITS = dict(max_edge=2576, max_pixels=3_750_000)
UPLOAD = dict(max_bytes=10 * 1024 * 1024, max_pixels=50_000_000, min_side=200)


def steps(p) -> dict:
    return {s["step"]: s for s in p.meta["steps"]}


def encode(im: Image.Image, fmt: str) -> bytes:
    buf = io.BytesIO()
    im.save(buf, fmt)
    return buf.getvalue()


# ----------------------------------------------------------------------- preprocessing


@pytest.mark.parametrize("angle", [4.0, -3.0, 7.5])
def test_deskew_recovers_rotation(angle):
    p = preprocess(text_page(angle=angle), **LIMITS)
    assert p.meta["error"] is None
    assert p.meta["deskew_degrees"] == pytest.approx(-angle, abs=0.6)


@pytest.mark.parametrize("angle", [3.5, -2.5])
def test_deskew_on_sparse_glyph_pages(angle):
    p = preprocess(text_page(glyphs=True, lines=5, margin=420, angle=angle), **LIMITS)
    assert p.meta["deskew_degrees"] == pytest.approx(-angle, abs=0.6)


def _font_available(name: str) -> bool:
    try:
        ImageFont.truetype(name, 12)
        return True
    except OSError:
        return False


@pytest.mark.skipif(not _font_available("Inkfree.ttf"), reason="needs the Ink Free handwriting font (Windows)")
def test_deskew_on_sparse_handwriting_style_pages():
    """Regression: an earlier estimator (rotating a downscaled mask per candidate angle) blurred
    every candidate except 0°, so on sparse handwriting-style pages it often returned 0°."""
    from scripts import generate_rough_work as g

    errors = []
    for name, subject in sorted(g.referenced_files().items())[:12]:
        buf = io.BytesIO()
        g.render(name, subject, tilt=-2.5).save(buf, "JPEG", quality=85)
        errors.append(abs(preprocess(buf.getvalue(), **LIMITS).meta["deskew_degrees"] - 2.5))
    assert max(errors) <= 1.5, errors


def test_straight_page_is_not_rotated():
    p = preprocess(text_page(angle=0), **LIMITS)
    assert p.meta["deskew_degrees"] == 0.0
    assert steps(p)["deskew"]["skipped"]


def test_margins_cropped_and_contrast_stretched():
    p = preprocess(text_page(margin=400, ink=120, paper=175, shade=0.3), **LIMITS)
    assert "box" in steps(p)["crop"]
    out = decode(p.data)
    assert out.mode == "L" and out.width < 1600 and out.height < 2100
    arr = np.asarray(out)
    assert np.percentile(arr, 1) < 40  # faint grey ink → near black
    paper = arr[arr > 200]
    assert np.mean(paper == 255) > 0.95  # shaded grey paper → flat white, no leftover banding


def test_crop_keeps_faint_marks_near_the_edge():
    """Losing a faint pencil note is worse than keeping some margin."""
    im = Image.new("L", (1600, 2100), 205)
    d = ImageDraw.Draw(im)
    for y in range(800, 1400, 100):  # the main, dark work in the middle
        d.line([(500, y), (1100, y)], fill=60, width=6)
    d.line([(180, 220), (420, 220)], fill=205 - 40, width=3)  # faint note in the corner
    im = im.filter(ImageFilter.GaussianBlur(1))
    for x, y in [(60, 60), (1530, 90), (70, 2030), (1520, 2020)]:  # dust specks: must not count
        ImageDraw.Draw(im).rectangle([x, y, x + 1, y + 1], fill=40)
    p = preprocess(encode(im, "PNG"), **LIMITS)
    left, top, right, bottom = steps(p)["crop"]["box"]
    assert 60 < left <= 180 and 90 < top <= 218  # faint note kept, specks ignored
    assert right < 1520 and bottom < 2020


def test_large_photo_resized_within_limits():
    p = preprocess(text_page(size=(3024, 4032), margin=120), max_edge=1568, max_pixels=1_150_000)
    assert max(p.width, p.height) <= 1568
    assert p.width * p.height <= 1_150_000
    assert "resize" in steps(p)


def test_blank_page_flagged_and_left_uncropped():
    p = preprocess(text_page(blank=True), **LIMITS)
    assert p.meta["blank_suspected"] is True
    assert "crop" not in steps(p) and "deskew" not in steps(p)
    assert (p.width, p.height) == (1600, 2100)


def test_exif_orientation_applied():
    p = preprocess(text_page(size=(2000, 1500), exif_orientation=6), **LIMITS)
    assert steps(p)["exif_orientation"]["orientation"] == 6
    assert p.height > p.width


def test_transparent_png_flattened_onto_white():
    im = Image.new("RGBA", (800, 600), (0, 0, 0, 0))
    ImageDraw.Draw(im).line([(100, 300), (700, 300)], fill=(0, 0, 0, 255), width=8)
    arr = np.asarray(decode(preprocess(encode(im, "PNG"), **LIMITS).data))
    assert np.median(arr) > 240  # transparent background became white, not black


def test_enhancement_failure_falls_back_to_plain_grayscale(monkeypatch):
    def boom(*_):
        raise RuntimeError("boom")

    monkeypatch.setattr(ip, "_estimate_skew", boom)
    p = preprocess(text_page(angle=3), **LIMITS)
    assert p.meta["error"] == "RuntimeError: boom"
    assert p.meta["warnings"]
    assert decode(p.data).mode == "L"


# ---------------------------------------------------------------------- validation


def test_accepts_jpeg_and_png():
    assert inspect_upload(text_page(), **UPLOAD).content_type == "image/jpeg"
    info = inspect_upload(text_page(fmt="PNG"), **UPLOAD)
    assert (info.format, info.extension, info.width, info.height) == ("PNG", "png", 1600, 2100)


@pytest.mark.parametrize(
    "make, limits, status",
    [
        (lambda: b"", {}, 422),
        (lambda: b"just some text, not an image", {}, 415),
        (lambda: encode(Image.new("RGB", (400, 400), "white"), "GIF"), {}, 415),
        (lambda: encode(Image.new("RGB", (400, 400), "white"), "BMP"), {}, 415),
        (lambda: text_page()[:4000], {}, 422),  # truncated JPEG
        (lambda: encode(Image.new("L", (150, 400), 255), "PNG"), {}, 422),  # side < 200px
        (lambda: text_page(), {"max_bytes": 50_000}, 413),
        (lambda: text_page(), {"max_pixels": 1_000_000}, 413),
    ],
    ids=["empty", "text", "gif", "bmp", "truncated", "too-small", "too-many-bytes", "too-many-pixels"],
)
def test_rejections(make, limits, status):
    with pytest.raises(ImageRejected) as exc:
        inspect_upload(make(), **{**UPLOAD, **limits})
    assert exc.value.status_code == status
