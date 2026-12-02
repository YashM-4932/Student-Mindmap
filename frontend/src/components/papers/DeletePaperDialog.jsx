import { useEffect, useRef, useState } from "react";
import { ErrorNote, Loading } from "../ui.jsx";
import { useApi } from "../../hooks/useApi.js";
import { api } from "../../services/api.js";

const size = (b) =>
  b >= 1024 * 1024 ? `${(b / (1024 * 1024)).toFixed(1)} MB` : b >= 1024 ? `${Math.round(b / 1024)} KB` : `${b} bytes`;

/** Confirm, then delete an uploaded paper. The server keeps any student results (see the API). */
export default function DeletePaperDialog({ paper, onClose, onDeleted }) {
  const ref = useRef(null);
  const plan = useApi(() => api.paperDeletion(paper.id), [paper.id]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    const d = ref.current;
    if (d && !d.open) d.showModal();
  }, []);

  async function remove() {
    setBusy(true);
    setError(null);
    try {
      await api.deletePaperImport(paper.id);
      onDeleted();
    } catch (err) {
      setError(err);
      setBusy(false);
    }
  }

  const p = plan.data;
  const students = p && p.students === 1 ? "1 student has" : `${p?.students} students have`;
  return (
    <dialog ref={ref} className="pi-confirm" onCancel={(e) => { e.preventDefault(); if (!busy) onClose(); }}
            aria-labelledby="pi-confirm-title">
      <h2 id="pi-confirm-title">Delete {paper.assessment_id}?</h2>
      {plan.loading && <Loading what="Checking what will be removed" />}
      <ErrorNote error={plan.error}>Could not check this paper.</ErrorNote>
      {p && (
        <>
          <p>
            This removes {p.files} stored {p.files === 1 ? "file" : "files"} ({size(p.bytes)}), the uploaded scans and
            page images, and the review work for this paper. It can't be undone.
          </p>
          {p.removes_paper && <p>Nobody has sat the published paper yet, so it will be removed too.</p>}
          {p.sittings > 0 && (
            <p className="note attention">
              {students} results for this paper. Their results are kept: the published paper stays so their reports
              and history still work. Only the scans and review drafts are deleted.
            </p>
          )}
          {p.published && !p.removes_paper && !p.sittings && <p>The published paper stays.</p>}
        </>
      )}
      <ErrorNote error={error}>Could not delete the paper.</ErrorNote>
      <div className="pi-confirm-actions">
        <button type="button" className="secondary" onClick={onClose} disabled={busy}>Cancel</button>
        <button type="button" className="danger" onClick={remove} disabled={busy || !p}>
          {busy ? "Deleting…" : "Delete paper"}
        </button>
      </div>
    </dialog>
  );
}
