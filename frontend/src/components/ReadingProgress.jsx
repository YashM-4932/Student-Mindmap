import { useEffect, useState } from "react";
import "./ReadingProgress.css";

/**
 * How far a scrolling box has been read, as a bar plus "NN% read".
 * Give `containerRef` for a scrolling element; leave it out to track the whole page.
 * `pageNo` / `pageCount` add "Page X of N" in front of the percentage.
 * `slim` draws only the bar (used along the bottom edge of the top bar).
 */
export default function ReadingProgress({
  containerRef, label = "Reading progress", pageNo, pageCount, slim = false,
  // Wording: report pages say "40% read"; the scan viewer says "40% down the page", and
  // "whole page in view" when the page fits without scrolling.
  unit = "read", fitText = null,
}) {
  const [pct, setPct] = useState(0);
  const [fits, setFits] = useState(false);
  // ref.current is still null on the first render, so pick the element up after each render.
  // Setting the same element again does not re-render.
  const [el, setEl] = useState(null);
  useEffect(() => {
    setEl(containerRef?.current ?? null);
  });

  const usesPage = !containerRef;
  useEffect(() => {
    if (!usesPage && !el) return undefined;
    const target = el || window;
    const calc = () => {
      const top = el ? el.scrollTop : window.scrollY;
      const height = el
        ? el.scrollHeight - el.clientHeight
        : document.documentElement.scrollHeight - window.innerHeight;
      setFits(height <= 1);
      setPct(height > 1 ? Math.min(100, Math.max(0, (top / height) * 100)) : 100);
    };
    calc();
    target.addEventListener("scroll", calc, { passive: true });
    window.addEventListener("resize", calc);
    // An image finishing loading inside the box changes its height ("load" does not bubble, so capture it).
    if (el) el.addEventListener("load", calc, true);
    // Content that loads late (scanned images, charts) changes the height without a scroll.
    const ro = typeof ResizeObserver === "function" ? new ResizeObserver(calc) : null;
    if (ro) {
      ro.observe(el || document.body);
      if (el?.firstElementChild) ro.observe(el.firstElementChild);
    }
    return () => {
      target.removeEventListener("scroll", calc);
      window.removeEventListener("resize", calc);
      if (el) el.removeEventListener("load", calc, true);
      if (ro) ro.disconnect();
    };
  }, [el, usesPage]);

  const rounded = Math.round(pct);
  const pageText = pageNo && pageCount ? `Page ${pageNo} of ${pageCount} · ` : "";
  const amount = fits && fitText ? fitText : `${rounded}% ${unit}`;
  return (
    <div className={`rp${slim ? " rp-slim" : ""}`} role="progressbar" aria-label={label}
         aria-valuemin={0} aria-valuemax={100} aria-valuenow={rounded} aria-valuetext={`${pageText}${amount}`}>
      {slim ? null : (
        <div className="rp-head">
          <span className="rp-label">{label}</span>
          <span className="rp-pct">{pageText}{amount}</span>
        </div>
      )}
      <div className="rp-track">
        <div className="rp-fill" style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}
