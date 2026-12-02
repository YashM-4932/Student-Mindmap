import { useEffect, useMemo, useRef, useState } from "react";
import { masteryColor, pct } from "../ui.jsx";
import "./bubblemap.css";

/**
 * Radial bubble mindmap. The focus node sits in the centre, its children are ringed branch
 * bubbles (one colour each), grandchildren are filled bubbles and great-grandchildren are
 * labelled dots. A ring around each bubble shows mastery in the usual red / amber / green.
 *
 * Interactions: click a branch to fold or unfold it, click a bubble to select it (onSelect),
 * double-click to make it the centre (onFocus), drag to pan, wheel or buttons to zoom.
 */
const BRANCH_COLORS = ["#2dd4bf", "#3b82f6", "#f5b83d", "#fb7185", "#a78bfa", "#2fd08a", "#fb923c", "#f472b6"];
const R = { center: 80, branch: 64, leaf: 52, dot: 7 };
const rad = (deg) => (deg * Math.PI) / 180;
const polar = (cx, cy, r, deg) => [cx + r * Math.cos(rad(deg)), cy + r * Math.sin(rad(deg))];

/** Split a name into lines that fit inside a circle of radius r. */
function wrap(text, r, size) {
  const max = Math.max(6, Math.floor((r * 1.6) / (size * 0.56)));
  const words = text.split(/\s+/);
  const lines = [];
  let cur = "";
  for (const w of words) {
    if (!cur) cur = w;
    else if ((cur + " " + w).length <= max) cur += " " + w;
    else { lines.push(cur); cur = w; }
  }
  if (cur) lines.push(cur);
  if (lines.length > 3) return [...lines.slice(0, 2), `${lines.slice(2).join(" ").slice(0, max - 1)}…`];
  return lines;
}

function layout(center, collapsed) {
  const items = []; // { node, kind, x, y, r, color, parentKey, angle }
  const links = [];
  items.push({ node: center, kind: "center", x: 0, y: 0, r: R.center, color: "#3b82f6", angle: -90 });
  const kids = center.children || [];
  const n = kids.length || 1;
  const R1 = n <= 3 ? 220 : 240;
  const sector = 360 / n;
  kids.forEach((b, i) => {
    const angle = -90 + i * sector;
    const [bx, by] = polar(0, 0, R1, angle);
    const color = BRANCH_COLORS[i % BRANCH_COLORS.length];
    items.push({ node: b, kind: "branch", x: bx, y: by, r: R.branch, color, parentKey: center.key, angle });
    links.push({ from: [0, 0], to: [bx, by], color, key: `${center.key}>${b.key}` });
    if (collapsed.has(b.key)) return;
    const leaves = b.children || [];
    const m = leaves.length;
    const spread = Math.min(sector * 0.8, 40 * Math.max(m - 1, 1));
    const R2 = R1 + 165;
    leaves.forEach((l, j) => {
      const la = m === 1 ? angle : angle - spread / 2 + (j * spread) / (m - 1);
      const lr = m > 3 && j % 2 ? R2 + 105 : R2;
      const [lx, ly] = polar(0, 0, lr, la);
      items.push({ node: l, kind: "leaf", x: lx, y: ly, r: R.leaf, color, parentKey: b.key, angle: la });
      links.push({ from: [bx, by], to: [lx, ly], color, key: `${b.key}>${l.key}` });
      const dots = l.children || [];
      const k = dots.length;
      dots.forEach((d, q) => {
        const da = k === 1 ? la : la - 34 + (q * 68) / (k - 1);
        const [dx, dy] = polar(lx, ly, R.leaf + 40, da);
        items.push({ node: d, kind: "dot", x: dx, y: dy, r: R.dot, color, parentKey: l.key, angle: da });
        links.push({ from: [lx, ly], to: [dx, dy], color, key: `${l.key}>${d.key}`, dotted: true });
      });
    });
  });
  placeLabels(items);
  return { items, links };
}

const CHAR_W = 7.4; // average width of a 14px label character
const labelText = (node) => `${node.name}${node.attempts > 0 ? ` · ${pct(node.mastery)}` : ""}`;

/**
 * Put each dot's label beside it (or above / below when it points straight up or down),
 * then nudge labels that would overlap an earlier one further out until they are clear.
 */
function placeLabels(items) {
  const placed = [];
  const rectOf = (it, l) => {
    const w = labelText(it.node).length * CHAR_W;
    const left = it.x + l.x - (l.anchor === "end" ? w : l.anchor === "middle" ? w / 2 : 0);
    return { x0: left - 4, x1: left + w + 4, y0: it.y + l.y - 10, y1: it.y + l.y + 10 };
  };
  const hits = (a) => placed.some((b) => a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1);
  for (const it of items) {
    if (it.kind !== "dot") continue;
    const cos = Math.cos(rad(it.angle));
    const down = Math.sin(rad(it.angle)) > 0;
    const vertical = Math.abs(cos) < 0.3;
    const l = vertical
      ? { anchor: "middle", x: 0, y: down ? 20 : -19 }
      : { anchor: cos > 0 ? "start" : "end", x: cos > 0 ? 12 : -12, y: 0 };
    let rect = rectOf(it, l);
    for (let tries = 0; tries < 6 && hits(rect); tries += 1) {
      // Straight up / down: step further out. Sideways: try below, above, further below, ...
      l.y += vertical ? (down ? 18 : -18) : (tries % 2 ? -1 : 1) * 18 * (tries + 1);
      rect = rectOf(it, l);
    }
    it.label = l;
    it.labelRect = rect;
    placed.push(rect);
  }
}

function MasteryRing({ r, node }) {
  const known = node.attempts > 0;
  const c = 2 * Math.PI * (r + 6);
  return (
    <>
      <circle r={r + 6} className="bm-ring-track" />
      {known ? (
        <circle r={r + 6} className="bm-ring" stroke={masteryColor(node.mastery)}
          strokeDasharray={`${c * Math.max(node.mastery, 0.02)} ${c}`} transform="rotate(-90)" />
      ) : null}
    </>
  );
}

function Label({ lines, size, fill, weight = 700, dy = 0 }) {
  const lh = size * 1.15;
  const top = -((lines.length - 1) * lh) / 2 + dy;
  return (
    <text className="bm-text" fontSize={size} fill={fill} fontWeight={weight} textAnchor="middle">
      {lines.map((ln, i) => <tspan key={i} x="0" y={top + i * lh} dominantBaseline="central">{ln}</tspan>)}
    </text>
  );
}

function Bubble({ it, selected, hovered, dim, folded, onClick, onDouble, onHover }) {
  const { node, kind, r, color } = it;
  const known = node.attempts > 0;
  const stat = known ? pct(node.mastery) : "no answers";
  let body;
  if (kind === "dot") {
    const { anchor, x: lx, y: ly } = it.label;
    body = (
      <>
        <circle r={r + 2} fill={known ? masteryColor(node.mastery) : "#3a4150"} stroke="#0b0f17" strokeWidth="2" />
        <text className="bm-dot-label" x={lx} y={ly} dominantBaseline="central" textAnchor={anchor}>
          {labelText(node)}
        </text>
      </>
    );
  } else if (kind === "center") {
    body = (
      <>
        <circle r={r + 10} className="bm-halo" fill={color} />
        <circle r={r} fill="#0f1522" stroke={color} strokeWidth="7" />
        <Label lines={wrap(node.name, r, 22)} size={22} fill="#eef1f6" dy={-8} />
        <text className="bm-sub bm-sub-lg" y={r - 24} textAnchor="middle" fill="#93b4ff">{stat}</text>
      </>
    );
  } else if (kind === "branch") {
    body = (
      <>
        <MasteryRing r={r} node={node} />
        <circle r={r} fill="#111827" stroke={color} strokeWidth="5" />
        <Label lines={wrap(node.name, r, 16.5)} size={16.5} fill={color} dy={-8} />
        <text className="bm-sub" y={r - 17} textAnchor="middle" fill={color}>{stat}</text>
        {node.children?.length ? (
          <g transform={`translate(${r * 0.72}, ${-r * 0.72})`} className="bm-toggle">
            <circle r="11" fill={color} />
            <text textAnchor="middle" dominantBaseline="central" fill="#0b0f17" fontSize="15" fontWeight="700">{folded ? "+" : "−"}</text>
          </g>
        ) : null}
      </>
    );
  } else {
    body = (
      <>
        <MasteryRing r={r} node={node} />
        <circle r={r} fill={color} />
        <circle r={r} fill="url(#bm-shine)" />
        <Label lines={wrap(node.name, r, 14)} size={14} fill="#fff" dy={-7} />
        <text className="bm-sub" y={r - 15} textAnchor="middle" fill="rgba(255,255,255,.92)">{stat}</text>
      </>
    );
  }
  return (
    <g className={`bm-node bm-${kind}${selected ? " is-selected" : ""}${hovered ? " is-hover" : ""}${dim ? " is-dim" : ""}`}
      style={{ transform: `translate(${it.x}px, ${it.y}px)` }}
      onClick={(e) => { e.stopPropagation(); onClick(it); }}
      onDoubleClick={(e) => { e.stopPropagation(); onDouble(it); }}
      onMouseEnter={() => onHover(it.node.key)} onMouseLeave={() => onHover(null)}
      role="button" tabIndex={0} aria-label={`${node.name}, ${stat}`}
      onKeyDown={(e) => { if (e.key === "Enter") onClick(it); }}>
      <g className="bm-pop">{body}</g>
    </g>
  );
}

export default function BubbleMap({ center, selected, onSelect, onFocus }) {
  const [collapsed, setCollapsed] = useState(() => new Set());
  const [hover, setHover] = useState(null);
  const [view, setView] = useState({ k: 1, x: 0, y: 0 });
  const drag = useRef(null);
  const svgRef = useRef(null);

  useEffect(() => { setCollapsed(new Set()); setView({ k: 1, x: 0, y: 0 }); }, [center.key]);

  const { items, links } = useMemo(() => layout(center, collapsed), [center, collapsed]);
  const box = useMemo(() => {
    const pad = 40;
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const it of items) {
      if (it.labelRect) {
        x0 = Math.min(x0, it.labelRect.x0); x1 = Math.max(x1, it.labelRect.x1);
        y0 = Math.min(y0, it.labelRect.y0); y1 = Math.max(y1, it.labelRect.y1);
      }
      const extra = it.r + 12;
      x0 = Math.min(x0, it.x - extra); x1 = Math.max(x1, it.x + extra);
      y0 = Math.min(y0, it.y - extra); y1 = Math.max(y1, it.y + extra);
    }
    return { x: x0 - pad, y: y0 - pad, w: x1 - x0 + 2 * pad, h: y1 - y0 + 2 * pad };
  }, [items]);

  // Highlight the hovered node's own line of descent.
  const related = useMemo(() => {
    if (!hover || hover === center.key) return null;
    const byKey = Object.fromEntries(items.map((it) => [it.node.key, it]));
    const keep = new Set([hover]);
    let cur = byKey[hover];
    while (cur?.parentKey) { keep.add(cur.parentKey); cur = byKey[cur.parentKey]; }
    const below = new Set([hover]);
    // Items are listed parent-first, so one pass collects every descendant.
    for (const it of items) if (below.has(it.parentKey)) { below.add(it.node.key); keep.add(it.node.key); }
    return keep;
  }, [hover, items]);

  function click(it) {
    onSelect(it.node);
    if (it.kind === "branch" && it.node.children?.length) {
      setCollapsed((s) => {
        const next = new Set(s);
        next.has(it.node.key) ? next.delete(it.node.key) : next.add(it.node.key);
        return next;
      });
    }
  }
  function dbl(it) {
    if (it.kind === "center") onFocus(null);
    else if (it.node.children?.length) onFocus(it.node);
  }

  const zoom = (f) => setView((v) => ({ ...v, k: Math.min(3, Math.max(0.5, v.k * f)) }));
  function onWheel(e) {
    e.preventDefault();
    zoom(e.deltaY < 0 ? 1.12 : 1 / 1.12);
  }
  useEffect(() => {
    const el = svgRef.current;
    if (!el) return undefined;
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  });
  function down(e) {
    if (e.target.closest(".bm-node")) return;
    drag.current = { x: e.clientX, y: e.clientY, vx: view.x, vy: view.y };
    e.currentTarget.setPointerCapture(e.pointerId);
  }
  function move(e) {
    if (!drag.current) return;
    const svg = svgRef.current;
    const scale = box.w / svg.clientWidth / view.k;
    setView((v) => ({ ...v, x: drag.current.vx + (e.clientX - drag.current.x) * scale, y: drag.current.vy + (e.clientY - drag.current.y) * scale }));
  }
  const up = () => { drag.current = null; };

  const cx = box.x + box.w / 2;
  const cy = box.y + box.h / 2;
  const allFolded = items.filter((i) => i.kind === "branch" && i.node.children?.length).every((i) => collapsed.has(i.node.key));

  return (
    <div className="bm-wrap">
      <div className="bm-tools">
        <button type="button" className="secondary" onClick={() => zoom(1.2)} aria-label="Zoom in">+</button>
        <button type="button" className="secondary" onClick={() => zoom(1 / 1.2)} aria-label="Zoom out">−</button>
        <button type="button" className="secondary" onClick={() => setView({ k: 1, x: 0, y: 0 })}>Fit</button>
        <button type="button" className="secondary" onClick={() => setCollapsed(allFolded ? new Set()
          : new Set(items.filter((i) => i.kind === "branch").map((i) => i.node.key)))}>
          {allFolded ? "Open all" : "Fold all"}
        </button>
      </div>
      <svg ref={svgRef} className="bm-svg" viewBox={`${box.x} ${box.y} ${box.w} ${box.h}`}
        preserveAspectRatio="xMidYMid meet" onPointerDown={down} onPointerMove={move} onPointerUp={up}
        onPointerLeave={up} onClick={() => onSelect(null)}>
        <defs>
          <radialGradient id="bm-shine" cx="35%" cy="28%" r="70%">
            <stop offset="0%" stopColor="#fff" stopOpacity=".45" />
            <stop offset="55%" stopColor="#fff" stopOpacity="0" />
          </radialGradient>
        </defs>
        <g style={{ transform: `translate(${cx}px, ${cy}px) scale(${view.k}) translate(${-cx + view.x}px, ${-cy + view.y}px)` }}
          className="bm-stage">
          {links.map((l) => {
            const [a, b] = l.key.split(">");
            const dim = related && !(related.has(a) && related.has(b));
            const [x0, y0] = l.from;
            const [x1, y1] = l.to;
            const mx = (x0 + x1) / 2 + (y1 - y0) * 0.08;
            const my = (y0 + y1) / 2 - (x1 - x0) * 0.08;
            return (
              <path key={l.key} className={`bm-link${l.dotted ? " dotted" : ""}${dim ? " is-dim" : ""}`}
                d={`M${x0},${y0} Q${mx},${my} ${x1},${y1}`} stroke={l.color} />
            );
          })}
          {items.map((it) => (
            <Bubble key={it.node.key} it={it}
              selected={selected === it.node.key}
              hovered={hover === it.node.key}
              dim={!!related && !related.has(it.node.key)}
              folded={collapsed.has(it.node.key)}
              onClick={click} onDouble={dbl} onHover={setHover} />
          ))}
        </g>
      </svg>
    </div>
  );
}
