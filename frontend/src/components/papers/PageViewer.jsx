import { useEffect, useRef, useState } from "react";
import { api, fetchObjectUrl } from "../../services/api.js";
import ReadingProgress from "../ReadingProgress.jsx";

/** A scanned page with the boxes of the current question drawn over it (page fractions 0..1).
 *  The page scrolls in its own box, with a bar showing "Page X of N" and how much has been read. */
export default function PageViewer({ importId, pageId, boxes = [], label, pageNo, pageCount }) {
  const [url, setUrl] = useState(null);
  const [error, setError] = useState(null);
  const scrollRef = useRef(null);

  // A new page starts from the top.
  useEffect(() => {
    if (scrollRef.current) scrollRef.current.scrollTop = 0;
  }, [pageId]);

  useEffect(() => {
    if (!pageId) return undefined;
    let alive = true;
    let made = null;
    setUrl(null);
    setError(null);
    fetchObjectUrl(api.pageImagePath(importId, pageId))
      .then((u) => {
        made = u;
        if (alive) setUrl(u);
        else URL.revokeObjectURL(u);
      })
      .catch((e) => alive && setError(e));
    return () => {
      alive = false;
      if (made) URL.revokeObjectURL(made);
    };
  }, [importId, pageId]);

  if (!pageId) return <div className="pi-page empty-page faint">No page for this item.</div>;
  return (
    <figure className="pi-page">
      {/* Once the scan is shown, the reading bar carries the label. */}
      {label && !url && <figcaption className="faint">{label}</figcaption>}
      {error && <div className="note error">{error.message}</div>}
      {url && (
        <div className="pi-page-scroll" ref={scrollRef}>
        <ReadingProgress containerRef={scrollRef} label={label || "Scanned page"} pageNo={pageNo} pageCount={pageCount}
          unit="down the page" fitText="whole page in view" />
        <div className="pi-page-frame">
          <img src={url} alt={label || "Scanned page"} />
          <svg viewBox="0 0 1 1" preserveAspectRatio="none" aria-hidden="true">
            {boxes.filter((b) => Array.isArray(b.bbox) && b.bbox.length === 4).map((b, i) => (
              <rect key={i} className={`pi-box ${b.kind || ""}`} x={b.bbox[0]} y={b.bbox[1]}
                    width={Math.max(0, b.bbox[2] - b.bbox[0])} height={Math.max(0, b.bbox[3] - b.bbox[1])} />
            ))}
          </svg>
        </div>
        </div>
      )}
    </figure>
  );
}
