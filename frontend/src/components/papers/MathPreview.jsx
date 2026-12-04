/**
 * Readable preview of text with LaTeX between $...$ (what the paper reader stores), so a
 * reviewer sees "2 m/s²" instead of "$2\,\text{m/s}^{2}$". A small built-in converter for the
 * notation found in school papers (fractions, powers, subscripts, roots, Greek letters, common
 * symbols, \text): no math library needed. Unknown commands are shown without the backslash.
 */

const SYMBOLS = {
  alpha: "α", beta: "β", gamma: "γ", delta: "δ", epsilon: "ε", varepsilon: "ε", theta: "θ", lambda: "λ",
  mu: "μ", nu: "ν", pi: "π", rho: "ρ", sigma: "σ", tau: "τ", phi: "φ", varphi: "φ", omega: "ω", eta: "η",
  Delta: "Δ", Sigma: "Σ", Omega: "Ω", Theta: "Θ", Lambda: "Λ", Phi: "Φ", Gamma: "Γ", Pi: "Π",
  times: "×", cdot: "·", div: "÷", pm: "±", mp: "∓", le: "≤", leq: "≤", ge: "≥", geq: "≥", ne: "≠", neq: "≠",
  approx: "≈", sim: "∼", propto: "∝", infty: "∞", to: "→", rightarrow: "→", leftarrow: "←", Rightarrow: "⇒",
  leftrightarrow: "↔", rightleftharpoons: "⇌", degree: "°", circ: "°", angle: "∠", parallel: "∥", perp: "⊥",
  int: "∫", sum: "Σ", prod: "Π", partial: "∂", nabla: "∇", in: "∈", subset: "⊂", cup: "∪", cap: "∩",
  ldots: "…", cdots: "⋯", dots: "…", hbar: "ħ", ell: "ℓ", prime: "′", therefore: "∴",
};
const SPACES = { ",": " ", ";": " ", ":": " ", "!": "", quad: "  ", qquad: "    ", " ": " " };
const SUP = { 0: "⁰", 1: "¹", 2: "²", 3: "³", 4: "⁴", 5: "⁵", 6: "⁶", 7: "⁷", 8: "⁸", 9: "⁹", "+": "⁺", "-": "⁻", "−": "⁻", n: "ⁿ" };
const SUB = { 0: "₀", 1: "₁", 2: "₂", 3: "₃", 4: "₄", 5: "₅", 6: "₆", 7: "₇", 8: "₈", 9: "₉", "+": "₊", "-": "₋" };

/** Reads one argument: {...} or a single character. Returns [text, nextIndex]. */
function arg(src, i) {
  while (src[i] === " ") i += 1;
  if (src[i] !== "{") return [src[i] ?? "", i + 1];
  let depth = 0;
  for (let j = i; j < src.length; j += 1) {
    if (src[j] === "{") depth += 1;
    else if (src[j] === "}") {
      depth -= 1;
      if (depth === 0) return [src.slice(i + 1, j), j + 1];
    }
  }
  return [src.slice(i + 1), src.length];
}

function script(text, table) {
  const plain = convert(text);
  return [...plain].every((c) => table[c]) ? [...plain].map((c) => table[c]).join("") : null;
}

export function convert(src) {
  let out = "";
  let i = 0;
  while (i < src.length) {
    const c = src[i];
    if (c === "\\") {
      const m = /^[A-Za-z]+|^./.exec(src.slice(i + 1));
      const name = m ? m[0] : "";
      i += 1 + name.length;
      if (name === "frac" || name === "dfrac" || name === "tfrac") {
        const [a, j] = arg(src, i);
        const [b, k] = arg(src, j);
        i = k;
        const na = convert(a);
        const nb = convert(b);
        out += `${na.length > 1 ? `(${na})` : na}/${nb.length > 1 ? `(${nb})` : nb}`;
      } else if (name === "sqrt") {
        const [a, j] = arg(src, i);
        i = j;
        out += `√(${convert(a)})`;
      } else if (["text", "mathrm", "textbf", "mathbf", "operatorname", "mathit", "textit", "vec", "hat", "bar", "overline"].includes(name)) {
        const [a, j] = arg(src, i);
        i = j;
        out += convert(a) + (name === "vec" ? "⃗" : "");
      } else if (name === "left" || name === "right" || name === "displaystyle") {
        /* sizing only */
      } else if (name in SPACES) {
        out += SPACES[name];
      } else if (name in SYMBOLS) {
        out += SYMBOLS[name];
      } else if (["{", "}", "%", "$", "&", "#", "_"].includes(name)) {
        out += name;
      } else {
        out += name;
      }
    } else if (c === "^" || c === "_") {
      const [a, j] = arg(src, i + 1);
      i = j;
      const table = c === "^" ? SUP : SUB;
      if (c === "^" && (a === "\\circ" || a === "o")) out += "°";
      else out += script(a, table) ?? `${c}(${convert(a)})`;
    } else if (c === "{" || c === "}") {
      i += 1;
    } else {
      out += c;
      i += 1;
    }
  }
  return out;
}

/** Text with $...$ spans → readable text. */
export function readable(text) {
  if (!text) return "";
  return text.replace(/\$\$([^$]+)\$\$|\$([^$]+)\$/g, (_, a, b) => convert(a ?? b));
}

export default function MathPreview({ text, label = "Preview" }) {
  if (!text || !/[$\\^_]/.test(text)) return null;
  return (
    <span className="pi-preview" aria-label={label}>
      <span className="faint">{label}: </span>{readable(text)}
    </span>
  );
}
