r"""Text clean-up for extracted question text: unreadable-glyph placeholders and units.

* A placeholder (box glyph, replacement character, private-use code point, ``(cid:N)``,
  ``$\blacksquare$`` ...) never passes as question text: it becomes the visible marker
  ``[unreadable]`` and the review screen blocks publishing until a teacher types it in.
* Every number with a unit becomes one LaTeX span (``$2\,\text{m}/\text{s}^{2}$``), whatever
  mix the model wrote (``m/s²``, ``m/s^2``, ``m/s$^2$``, ``$10$ N`` ...).
"""

from __future__ import annotations

import re
from typing import List, Optional, Tuple

UNREADABLE = "[unreadable]"

# What a PDF text layer or a model puts where it could not read a glyph: the replacement
# character, box glyphs, private-use code points (symbol fonts without a text mapping),
# pdfminer-style "(cid:12)", and LaTeX boxes standing in for a word.
_BAD_GLYPH = re.compile(
    r"[\ufffd\u25a0\u25a1\u25aa\u25ab\u25fc\u25fb\u2b1b\u2b1c\ue000-\uf8ff]|\(cid:\d+\)"
)
_PLACEHOLDER = re.compile(
    r"\$\s*\\(?:blacksquare|square|Box|blacklozenge)\s*\$"      # $\blacksquare$ alone
    r"|\\(?:blacksquare|square|Box|blacklozenge)(?![A-Za-z])"   # inside a larger span
    r"|(?:[\ufffd\u25a0\u25a1\u25aa\u25ab\u25fc\u25fb\u2b1b\u2b1c\ue000-\uf8ff]|\(cid:\d+\))+"
    r"|\[(?:unreadable|illegible)\]",
    re.I,
)


def has_bad_glyphs(text: Optional[str]) -> bool:
    """True when a text layer has characters that stand for glyphs the PDF could not map."""
    return bool(text) and bool(_BAD_GLYPH.search(text))


def scrub_placeholders(text: Optional[str]) -> Tuple[Optional[str], bool]:
    """Replace any unreadable-glyph placeholder with the visible marker [unreadable].
    Returns (text, found)."""
    if not text:
        return text, False
    out, n = _PLACEHOLDER.subn(UNREADABLE, text)
    out = re.sub(r"\$\s*\$", "", out)  # a span emptied by the replacement
    return out, n > 0


# Units: a number followed by a unit becomes one LaTeX span, $2\,\text{m}/\text{s}^{2}$, whatever
# mix the source used (m/s², m/s^2, m/s$^2$, m s$^{-2}$, $10$ N, $10 \, \text{N}$ ...).
_UNITS = sorted("""
    m cm mm km nm μm µm Å s ms μs µs ns min h hr kg g mg N kN J kJ eV keV MeV GeV W kW mW V kV mV
    A mA μA µA Ω kΩ MΩ ohm C μC µC nC F μF µF nF pF H mH T G Wb Hz kHz MHz Pa kPa atm bar K mol
    L mL cal kcal rad dB cd lx
""".split(), key=len, reverse=True)
_U = "(?:" + "|".join(re.escape(u) for u in _UNITS) + ")"
_SUP = "⁰¹²³⁴⁵⁶⁷⁸⁹"
_SUP_MAP = {c: str(i) for i, c in enumerate(_SUP)} | {"⁻": "-"}
_EXP = r"(?:\x01\d+\|[-−]?\d+\x02|\^\s*\{?\s*[-−]?\d+\s*\}?|⁻?[" + _SUP + r"]+)"
_TERM = rf"{_U}(?:{_EXP})?(?![A-Za-zΩ])"
_UNIT_EXPR = rf"{_TERM}(?:\s*[/·]\s*{_TERM}|\s+{_U}{_EXP}(?![A-Za-z]))*"
_NUM = r"[-−]?\d+(?:\.\d+)?(?:\s*[×x]\s*10\s*(?:\^\s*\{?\s*[-−]?\d+\s*\}?|⁻?[" + _SUP + r"]+))?"
_QTY = re.compile(rf"(?<![\w.\\^])(?P<num>{_NUM})\s*(?P<unit>°C|°|{_UNIT_EXPR})(?![\w])")
_EXP_SPAN = re.compile(r"\$\s*\^\s*\{?\s*([-−]?\d+)\s*\}?\s*\$")   # $^2$, $^{-1}$
_NUM_SPAN = re.compile(r"\$\s*([-−]?\d+(?:\.\d+)?)\s*\$(?=\s*(?:°|" + _U + r"(?![A-Za-z])))")  # "$10$ N"
_MATH = re.compile(r"(\$\$[\s\S]+?\$\$|\$[^$\n]+?\$)")


def _exp_of(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("\x01"):
        e = raw[1:-1].split("|", 1)[1]
    elif raw.startswith("^"):
        e = re.sub(r"[\s^{}]", "", raw)
    else:
        e = "".join(_SUP_MAP.get(c, c) for c in raw)
    return e.replace("−", "-")


def _latex_unit(unit: str) -> str:
    if unit == "°":
        return "^{\\circ}"
    if unit == "°C":
        return "\\,{}^{\\circ}\\text{C}"
    out, sep = [], ""
    for mt in re.finditer(rf"(\s*[/·]\s*|\s+)?({_U})({_EXP})?", unit):
        s_, u, e = mt.groups()
        if s_ is not None:
            sep = "/" if "/" in s_ else "\\,"
        else:
            sep = ""
        if u in ("Ω", "ohm"):
            tex = "\\Omega"
        elif u[:1] in "μµ":
            tex = "\\mu" + (f"\\text{{{u[1:]}}}" if u[1:] else "")
        elif u[-1:] == "Ω":
            tex = f"\\text{{{u[:-1]}}}\\Omega"
        else:
            tex = f"\\text{{{u}}}"
        if e:
            tex += "^{" + _exp_of(e) + "}"
        out.append(sep + tex)
    return "\\," + "".join(out)


def _latex_num(num: str) -> str:
    num = num.replace("−", "-")
    mt = re.match(r"(-?\d+(?:\.\d+)?)\s*[×x]\s*10\s*(.*)$", num)
    if not mt:
        return num
    return f"{mt.group(1)} \\times 10^{{{_exp_of(mt.group(2))}}}"


def _canon_math(seg: str) -> str:
    """Inside an existing LaTeX span: \\mathrm{kg} / \\rm kg → \\text{kg}, one thin space before it."""
    seg = re.sub(r"\\(?:mathrm|textrm|rm)\s*\{", r"\\text{", seg)
    seg = re.sub(r"\\text\{\s+", r"\\text{", seg)
    seg = re.sub(r"(\d)\s*(?:\\[,;:! ]|~)?\s*\\text\{", r"\1\\,\\text{", seg)
    return seg


# "Option 2 A", "Statement 1 C": a label, not 2 amperes / 1 coulomb.
_LABEL_WORD = re.compile(r"(?:option|options|statement|question|q|case|part|column|list|step|figure|fig|"
                         r"row|section|equation|eq|match|choice)\.?\s*$", re.I)


def normalize_units(text: Optional[str]) -> Optional[str]:
    """Put every number-with-unit into one LaTeX span so a paper reads the same throughout."""
    if not text:
        return text
    spans: List[str] = []

    def _hold(mt) -> str:
        spans.append(mt.group(0))
        return f"\x01{len(spans) - 1}|{mt.group(1)}\x02"

    t = _EXP_SPAN.sub(_hold, text)
    t = _NUM_SPAN.sub(lambda mt: mt.group(1), t)
    parts = _MATH.split(t)

    def _qty(seg: str, mt) -> str:
        unit = mt.group("unit")
        if len(unit) == 1 and unit.isupper() and _LABEL_WORD.search(seg[: mt.start()]):
            return mt.group(0)
        return f"${_latex_num(mt.group('num'))}{_latex_unit(unit)}$"

    for i, seg in enumerate(parts):
        if i % 2:  # existing LaTeX
            parts[i] = _canon_math(seg)
            continue
        parts[i] = _QTY.sub(lambda mt, seg=seg: _qty(seg, mt), seg)
    out = "".join(parts)
    # exponent spans that did not end up in a unit go back unchanged
    out = re.sub(r"\x01(\d+)\|[^\x02]*\x02", lambda mt: spans[int(mt.group(1))], out)
    out = out.replace("$\\,^{\\circ}", "$^{\\circ}").replace("\\,^{\\circ}", "^{\\circ}")
    return out


# ------------------------------------------------------------------ model-output clean-up
# Some models write characters as escape text ("25\\u00b0C" arrives as backslash-u-00b0) or
# double every backslash ("\\ln x"), and some leave LaTeX outside $...$ ("\ln x").
_ESCAPED_CHAR = re.compile(r"\\+u([0-9a-fA-F]{4})")
_DOUBLE_BACKSLASH = re.compile(r"\\{2,}(?=[A-Za-z])")
_BARE_LATEX = re.compile(
    r"\\[A-Za-z]+"                                            # \ln, \frac, \alpha
    r"(?:\s*(?:\{[^{}$\n]*\}|[\^_](?:\{[^{}$\n]*\}|\w)))*"  # {..}{..}, ^2, _{n}
    r"(?:\s+[A-Za-z0-9](?![A-Za-z0-9]))?"                       # one-letter argument: \ln x
)
# Commands that are text, not maths: never wrapped.
_TEXT_COMMANDS = {"text", "textbf", "textit", "emph", "underline"}


def decode_escapes(text: Optional[str]) -> Optional[str]:
    """25\\u00b0C → 25°C, \\u0394H → ΔH, \\\\ln → \\ln."""
    if not text:
        return text
    out = _ESCAPED_CHAR.sub(lambda mt: chr(int(mt.group(1), 16)), text)
    return _DOUBLE_BACKSLASH.sub(lambda mt: "\\", out)


def wrap_bare_latex(text: Optional[str]) -> Optional[str]:
    """Put LaTeX commands written outside $...$ into a span: "\\ln x" → "$\\ln x$"."""
    if not text or "\\" not in text:
        return text
    parts = _MATH.split(text)

    def wrap(mt) -> str:
        name = re.match(r"\\([A-Za-z]+)", mt.group(0)).group(1)
        if name in _TEXT_COMMANDS:
            return mt.group(0)
        return f"${mt.group(0).strip()}$" + (" " if mt.group(0).endswith(" ") else "")

    for i in range(0, len(parts), 2):  # even parts are outside existing spans
        parts[i] = _BARE_LATEX.sub(wrap, parts[i])
    return "".join(parts)


def clean_model_text(text: Optional[str]) -> Optional[str]:
    """Escapes decoded and stray LaTeX wrapped, before units and placeholders are handled."""
    return wrap_bare_latex(decode_escapes(text))
