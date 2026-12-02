import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Empty, ErrorNote, Loading, fmtDate } from "../components/ui.jsx";
import { useApi } from "../hooks/useApi.js";
import { api } from "../services/api.js";
import DeletePaperDialog from "../components/papers/DeletePaperDialog.jsx";
import "../components/papers/papers.css";

const STATUS = {
  draft: "Waiting for files",
  extracting: "Reading pages",
  needs_review: "Needs review",
  published: "Published",
  failed: "Failed",
};

export default function PapersPage() {
  const list = useApi(() => api.paperImports(), []);
  const navigate = useNavigate();
  const [form, setForm] = useState({ assessment_id: "", title: "" });
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [toDelete, setToDelete] = useState(null);

  async function create(e) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const imp = await api.createPaperImport({ assessment_id: form.assessment_id.trim(), title: form.title || null });
      navigate(`/papers/${imp.id}`);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="papers">
      <div className="page-head">
        <div>
          <h1>Papers</h1>
          <p className="muted">Upload a scanned question paper and answer key, check what was read, then publish.</p>
        </div>
      </div>

      <form className="panel form-grid" onSubmit={create}>
        <label>
          Paper id
          <input required pattern="[A-Za-z0-9_\-]{1,64}" placeholder="MOCK_03" value={form.assessment_id}
                 onChange={(e) => setForm({ ...form, assessment_id: e.target.value })} />
        </label>
        <label>
          Title
          <input placeholder="Full mock test 3" value={form.title}
                 onChange={(e) => setForm({ ...form, title: e.target.value })} />
        </label>
        <div className="faint">Format: JEE Main (per subject 20 MCQ + 5 numerical).</div>
        <button className="button" disabled={busy}>{busy ? "Creating…" : "New paper"}</button>
      </form>
      <ErrorNote error={error}>Could not create the paper.</ErrorNote>

      <ErrorNote error={list.error}>Could not load papers.</ErrorNote>
      {list.loading && <Loading what="Loading papers" />}
      {list.data && !list.data.length && (
        <Empty title="No papers yet">Create one above, then upload its scans.</Empty>
      )}
      {list.data && list.data.length > 0 && (
        <div className="panel scroll-x" style={{ marginTop: 16 }}>
          <table className="pi-table">
            <thead>
              <tr><th>Paper</th><th>Status</th><th className="num">Questions</th><th className="num">Approved</th>
                <th className="num">Need attention</th><th>Key</th><th>Created</th>
                <th><span className="sr-only">Actions</span></th></tr>
            </thead>
            <tbody>
              {list.data.map((p) => (
                <tr key={p.id}>
                  <td><Link to={`/papers/${p.id}`}>{p.assessment_id}</Link> <span className="faint">{p.title}</span></td>
                  <td><span className={`pill ${p.status === "published" ? "correct" : p.status === "failed" ? "wrong" : "attention"}`}>
                    {STATUS[p.status] || p.status}</span></td>
                  <td className="num">{p.questions}</td>
                  <td className="num">{p.approved}</td>
                  <td className="num">{p.needs_attention}</td>
                  <td>{p.key_approved ? "Approved" : "Not approved"}</td>
                  <td>{fmtDate(p.created_at)}</td>
                  <td className="pi-row-actions">
                    <button type="button" className="secondary" onClick={() => setToDelete(p)}
                            disabled={p.status === "extracting"} aria-label={`Delete ${p.assessment_id}`}>Delete</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {toDelete && (
        <DeletePaperDialog paper={toDelete} onClose={() => setToDelete(null)}
                           onDeleted={() => { setToDelete(null); list.reload(); }} />
      )}
    </div>
  );
}
