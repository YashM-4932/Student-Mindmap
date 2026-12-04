"""Small clean-ups of AI-written prose before it is shown to a student.

The context the model reads holds raw values (accuracy 0.779, marks 197.0). The prompts ask for
percentages and whole marks, and ``tidy_numbers`` fixes what slips through: 0.779 → 78%,
197.0 → 197. Validation runs on the model's own text first, so this never hides a number the
model invented.
"""

from __future__ import annotations

import re

# 197.0 / 12.00 → 197 / 12 (not part of a longer number or a version like 1.0.2)
_TRAILING_ZERO = re.compile(r"(?<![\d.])(-?\d+)\.0+(?!\d|\.\d)")
# A bare fraction such as 0.779 that is not a measurement (no unit after it) → a percentage.
_FRACTION = re.compile(
    r"(?<![\d.\w])0\.(\d{1,4})(?!\d|\.\d|%)"
    r"(?!\s*(?:s\b|secs?\b|seconds?\b|mins?\b|minutes?\b|marks?\b|mark\b|°|m\b|m/s|kg\b|N\b|J\b|V\b|A\b|mol\b|g\b|cm\b|mm\b|D\b))"
)


def tidy_numbers(text: str) -> str:
    if not text:
        return text
    text = _TRAILING_ZERO.sub(r"\1", text)
    return _FRACTION.sub(lambda m_: f"{round(float('0.' + m_.group(1)) * 100)}%", text)
