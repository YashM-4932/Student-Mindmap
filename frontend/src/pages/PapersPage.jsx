import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Empty, ErrorNote, Fold, Loading, fmtDate } from "../components/ui.jsx";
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
  const [form, setForm] = useState({ assessment_id: "", title: "", blueprint_id: "FROM_PAPER" });
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [toDelete, setToDelete] = useState(null);

  async function create(e) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const imp = await api.createPaperImport({
        assessment_id: form.assessment_id.trim(), title: form.title || null, blueprint_id: form.blueprint_id,
      });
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
          <p className="muted">Upload scans, check what was read, then publish.</p>
        </div>
      </div>

      <Fold panel className="accent-teal" title="New paper" summary="Sections and question numbers follow the printed paper, or the JEE Main layout" open={!!list.data && !list.data.length}>
      <form className="form-grid" onSubmit={create}>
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
        <label>
          Layout
          <select value={form.blueprint_id} onChange={(e) => setForm({ ...form, blueprint_id: e.target.value })}>
            <option value="FROM_PAPER">As printed on the paper (any number of questions)</option>
            <option value="JEE_MAIN_2025">JEE Main: 20 MCQ + 5 numerical per subject (75)</option>
          </select>
        </label>
        <div><button className="button" disabled={busy}>{busy ? "Creating…" : "Create paper"}</button></div>
      </form>
      </Fold>
      <ErrorNote error={error}>Could not create the paper.</ErrorNote>

      <ErrorNote error={list.error}>Could not load papers.</ErrorNote>
      {list.loading && <Loading what="Loading papers" />}
      {list.data && !list.data.length && (
        <div style={{ marginTop: 16 }}><Empty title="No papers yet">Create one above, then upload its scans.</Empty></div>
      )}
      {list.data && list.data.length > 0 && (
        <div className="panel scroll-x" style={{ marginTop: 16 }}>
          <table className="pi-table">
            <thead>
              <tr><th>Paper</th><th>Status</th><th>Progress</th><th><span className="sr-only">Actions</span></th></tr>
            </thead>
            <tbody>
              {list.data.map((p) => (
                <tr key={p.id}>
                  <td><Link to={`/papers/${p.id}`}>{p.assessment_id}</Link> <span className="faint">{p.title}</span>
                    <div className="faint">Created {fmtDate(p.created_at)}</div></td>
                  <td><span className={`pill ${p.status === "published" ? "correct" : p.status === "failed" ? "wrong" : "attention"}`}>
                    {STATUS[p.status] || p.status}</span></td>
                  <td className="muted">
                    {p.pages_failed > 0 && p.status !== "extracting" && (
                      <><span style={{ color: "var(--wrong)" }}>{p.pages_failed} of {p.pages} pages failed</span>, </>
                    )}
                    {p.questions ? `${p.approved} / ${p.questions} approved` : "No questions yet"}
                    {p.needs_attention ? <>, <span style={{ color: "var(--wrong)" }}>{p.needs_attention} need attention</span></> : null}
                    {p.questions ? `, key ${p.key_approved ? "approved" : "not approved"}` : ""}
                  </td>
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
