"""Generate synthetic rough-work "photos" for the sample sittings (dev/demo only).

These are NOT real handwriting: a few typed lines in a handwriting-style font, made to
look like a phone photo (tilt, wide margins, uneven lighting, soft focus). They exercise
upload and preprocessing. Evaluating Claude's analysis (Step 6) needs real scans.

Run from ``backend/``:

    python -m scripts.generate_rough_work

Writes ``sample_data/rough_work/<filename>`` for every filename referenced in the sample
JSON files. Deterministic: the same files are produced on every run.
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import List, Optional

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

SAMPLE_DIR = Path(__file__).resolve().parents[2] / "sample_data"
OUT_DIR = SAMPLE_DIR / "rough_work"
SIZE = (1700, 2270)  # ~3.9 MP, 3:4 like a phone photo
FONT_CANDIDATES = ["Inkfree.ttf", "segoepr.ttf", "segoesc.ttf", "comic.ttf", "DejaVuSans.ttf"]

WORK = {
    "Mathematics": [
        ["Let u = x,   dv = e^x dx", "du = dx,    v = e^x", "I = x e^x - S e^x dx", "  = x e^x - e^x + C", "check: d/dx -> x e^x  ok"],
        ["f(x) = x^3 - 3x + 2", "f'(x) = 3x^2 - 3 = 0", "x = 1  or  x = -1", "f''(1) = 6 > 0  -> min", "f(1) = 0"],
        ["z = 1 + i sqrt3", "|z| = sqrt(1 + 3) = 2", "arg z = pi/3", "z^6 = 2^6 (cos 2pi + i sin 2pi)", "    = 64"],
    ],
    "Physics": [
        ["q = 2 uC,  r = 0.1 m", "E = kq / r^2", "  = 9e9 x 2e-6 / 0.01", "  = 1.8e6 N/C", "direction: radially out"],
        ["I = (1/2) M R^2   (disc)", "a = g sin t / (1 + I/MR^2)", "  = (2/3) g sin t", "t = 30 deg  ->  a = g/3", "  ~ 3.27 m/s^2"],
        ["KE max = hv - phi", "  = 6.6e-34 x 1.5e15 - 4.2 eV", "  = 6.2 eV - 4.2 eV", "  = 2.0 eV", "stopping V = 2 V"],
    ],
}


def _font(size: int) -> ImageFont.ImageFont:
    for name in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def render(filename: str, subject: str, tilt: Optional[float] = None) -> Image.Image:
    """Deterministic page for ``filename``. ``tilt`` (degrees) overrides the random tilt."""
    rng = random.Random(filename)
    w, h = SIZE
    paper = rng.randint(200, 222)
    img = Image.new("L", SIZE, paper)
    d = ImageDraw.Draw(img)
    d.text((140, 110), f"SYNTHETIC SAMPLE - {filename}", fill=paper - 60, font=_font(30))

    font = _font(66)
    x0, y = rng.randint(220, 360), rng.randint(380, 520)
    lines: List[str] = rng.choice(WORK.get(subject, WORK["Mathematics"]))
    for i, line in enumerate(lines):
        x = x0 + rng.randint(-18, 18)
        ink = rng.randint(35, 85)
        d.text((x, y), line, fill=ink, font=font)
        if i == 1 and rng.random() < 0.35:  # an abandoned start, crossed out
            right = x + int(d.textlength(line, font=font))
            d.line([(x - 10, y + 40), (right + 10, y + 30)], fill=ink, width=5)
        y += rng.randint(125, 165)

    img = img.filter(ImageFilter.GaussianBlur(1.1))
    random_tilt = rng.uniform(-6, 6)  # always drawn, so other random choices stay the same
    angle = random_tilt if tilt is None else tilt
    img = img.rotate(angle, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=paper)
    arr = np.asarray(img, dtype=np.float32)
    xx = np.linspace(0.0, 1.0, w)[None, :]
    yy = np.linspace(0.0, 1.0, h)[:, None]
    lighting = 1.0 - rng.uniform(0.15, 0.3) * (rng.uniform(0.3, 0.7) * xx + rng.uniform(0.3, 0.7) * yy)
    return Image.fromarray(np.clip(arr * lighting, 0, 255).astype(np.uint8), "L").convert("RGB")


def referenced_files() -> dict:
    """filename → subject, for every rough_work reference in the sample payloads."""
    refs = {}
    for path in sorted(SAMPLE_DIR.glob("MOCK_*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        subject_of = {s["section_id"]: s["subject"] for s in payload["blueprint"]["sections"]}
        for item in payload["items"]:
            rw = item.get("rough_work")
            if rw and rw.get("filename"):
                refs[rw["filename"]] = subject_of[item["question"]["section_id"]]
    return refs


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    refs = referenced_files()
    for filename, subject in refs.items():
        render(filename, subject).save(OUT_DIR / filename, "JPEG", quality=85)
    print(f"wrote {len(refs)} synthetic rough-work images to {OUT_DIR}")


if __name__ == "__main__":
    main()
