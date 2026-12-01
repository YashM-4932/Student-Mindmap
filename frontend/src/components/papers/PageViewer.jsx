import { useEffect, useState } from "react";
import { api, fetchObjectUrl } from "../../services/api.js";

/** A scanned page with the boxes of the current question drawn over it (page fractions 0..1). */
export default function PageViewer({ importId, pageId, boxes = [], label }) {
  const [url, setUrl] = useState(null);
  const [error, setError] = useState(null);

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
      {label && <figcaption className="faint">{label}</figcaption>}
      {error && <div className="note error">{error.message}</div>}
      {url && (
        <div className="pi-page-frame">
          <img src={url} alt={label || "Scanned page"} />
          <svg viewBox="0 0 1 1" preserveAspectRatio="none" aria-hidden="true">
            {boxes.filter((b) => Array.isArray(b.bbox) && b.bbox.length === 4).map((b, i) => (
              <rect key={i} className={`pi-box ${b.kind || ""}`} x={b.bbox[0]} y={b.bbox[1]}
                    width={Math.max(0, b.bbox[2] - b.bbox[0])} height={Math.max(0, b.bbox[3] - b.bbox[1])} />
            ))}
          </svg>
        </div>
      )}
    </figure>
  );
}
