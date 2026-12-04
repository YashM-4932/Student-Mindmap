import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import PageViewer from "../components/papers/PageViewer.jsx";
import "../components/ReadingProgress.css";
import QuestionForm from "../components/papers/QuestionForm.jsx";
import { ErrorNote, Fold, Loading } from "../components/ui.jsx";
import { useApi } from "../hooks/useApi.js";
import { api } from "../services/api.js";
import { useStudent } from "../state/student.jsx";
import "../components/papers/papers.css";

const KINDS = [
  { kind: "question_paper", label: "Question paper" },
  { kind: "answer_key", label: "Answer key" },
  { kind: "solution_key", label: "Solution key", note: "Stored now; reading solutions comes in the next phase." },
];
const STATUS = { draft: "Waiting for files", extracting: "Reading pages…", needs_review: "Needs review", published: "Published", failed: "Failed" };

function draftState(d) {
  if (d.issues.some((i) => i.severity === "blocker")) return "blocked";
  if (d.review_status === "approved") return "approved";
  return "review";
}

function Uploads({ imp, onChange, setError }) {
  const [busy, setBusy] = useState("");
  async function upload(kind, files) {
    if (!files.length) return;
    setBusy(kind);
    setError(null);
    try {
      const form = new FormData();
      form.append("kind", kind);
      for (const f of files) form.append("files", f);
      await api.uploadPaperDocuments(imp.id, form);
      onChange();
    } catch (e) {
      setError(e);
    } finally {
      setBusy("");
    }
  }
  async function remove(docId) {
    setError(null);
    try {
      await api.deletePaperDocument(imp.id, docId);
      onChange();
    } catch (e) {
      setError(e);
    }
  }
  return (
    <div className="pi-uploads">
      {KINDS.map(({ kind, label, note }) => {
        const docs = imp.documents.filter((d) => d.kind === kind);
        return (
          <section key={kind} className="panel pi-drop">
            <h3>{label}</h3>
            {note && <p className="faint">{note}</p>}
            <input type="file" multiple accept="application/pdf,image/jpeg,image/png" disabled={!!busy}
                   aria-label={`Upload ${label}`} onChange={(e) => { upload(kind, [...e.target.files]); e.target.value = ""; }} />
            {busy === kind && <p className="faint">Uploading and checking pages…</p>}
            {docs.map((d) => (
              <div key={d.id} className="pi-doc">
                <div className="spread">
                  <span>{d.original_filename || `file ${d.order}`} <span className="faint">{d.page_count} page(s) · {d.status}</span></span>
                  <button type="button" className="secondary" onClick={() => remove(d.id)}>Remove</button>
                </div>
                <div className="pi-pages">
                  {d.pages.map((p) => (
                    <span key={p.id} className={`pi-pagechip ${p.quality}${p.extracted && !p.error ? " done" : ""}${p.error ? (p.extracted ? " partial" : " failed") : ""}`}
                          title={[`page ${p.page_no}: ${p.quality}`, ...p.quality_notes, p.error].filter(Boolean).join(" · ")}>
                      {p.page_no}
                    </span>
                  ))}
                </div>
                {d.pages.some((p) => p.quality === "rejected") && (
                  <p className="pi-warn">Some pages are unreadable (red). Rescan them at 300 DPI and upload again; they are not sent for reading.</p>
                )}
                {d.pages.filter((p) => p.error).map((p) => (
                  <p key={p.id} className="pi-page-error">Page {p.page_no}: {p.error}</p>
                ))}
                {d.error && <p className="pi-warn">{d.error}</p>}
              </div>
            ))}
          </section>
        );
      })}
    </div>
  );
}

/** Live "reading page X of N" bar while the AI reads the scans (the server reports each page). */
function ReadingStatus({ live }) {
  const total = live?.total || 0;
  const done = Math.min(live?.done || 0, total);
  const pct = total ? Math.round((100 * done) / total) : 0;
  const text = total ? `Page ${Math.min(done + 1, total)} of ${total} · ${pct}% done` : "Starting…";
  return (
    <div className="rp pi-reading" role="progressbar" aria-label="Reading pages"
         aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct} aria-valuetext={text}>
      <div className="rp-head">
        <span className="rp-label">{live?.step || "Reading pages"}</span>
        <span className="rp-pct">{text}</span>
      </div>
      <div className="rp-track"><div className="rp-fill" style={{ width: `${total ? Math.max(pct, 3) : 3}%` }} /></div>
    </div>
  );
}

const KIND_NAME = { question_paper: "Question paper", answer_key: "Answer key" };

/** "3 of 9 pages could not be read", which pages and why, and the sections found on the paper. */
function ReadingReport({ imp, busy, onRetry, onLayout }) {
  const r = imp.reading || {};
  const unread = (r.unread || []).length && r.read ? r.unread : [];  // only once something has been read
  const problems = [...(r.failed || []), ...(r.partial || []), ...unread.map((p) => ({ ...p, error: "not read yet (uploaded after the last reading)" }))];
  const layoutText = (imp.layout || []).map((g) => {
    const range = g.first != null && g.last != null ? ` (${g.first}–${g.last})` : "";
    return `${g.label || g.subject || "Section"}: ${g.questions}${range}`;
  });
  const total = (imp.layout || []).reduce((n, g) => n + g.questions, 0);
  if (!r.pages || (!problems.length && !(r.empty || []).length && !layoutText.length)) return null;
  return (
    <section className="panel accent-sky pi-reading-report" aria-label="Page reading report">
      <div className="spread">
        <h2 style={{ margin: 0 }}>
          {problems.length
            ? `${problems.length} of ${r.pages} pages not fully read`
            : `All ${r.read} of ${r.pages} pages read`}
        </h2>
        {problems.length > 0 && imp.status !== "extracting" && (
          <button type="button" disabled={busy} onClick={onRetry}>{unread.length ? "Read the remaining pages" : "Retry failed pages"}</button>
        )}
      </div>
      {problems.length > 0 && (
        <ul className="pi-page-errors">
          {problems.map((p) => (
            <li key={p.page_id} className="err">
              {KIND_NAME[p.kind] || p.kind} page {p.page_no}: {p.error || "not read"}{p.found ? ` (${p.found} found so far)` : ""}
            </li>
          ))}
        </ul>
      )}
      {(r.empty || []).length > 0 && (
        <ul className="pi-page-errors">
          {r.empty.map((p) => (
            <li key={p.page_id}>{KIND_NAME[p.kind] || p.kind} page {p.page_no}: read, but nothing was found on it. Check the scan.</li>
          ))}
        </ul>
      )}
      {layoutText.length > 0 && (
        <div>
          <p className="faint" style={{ margin: "0 0 4px" }}>
            Sections printed on the paper ({total} questions found) ·{" "}
            {imp.blueprint_mode === "from_paper" ? "question numbers follow the paper" : "placed into the blueprint's slots"}
          </p>
          <div className="pi-layout">{layoutText.map((t) => <span key={t}>{t}</span>)}</div>
          {imp.status !== "published" && (
            <p style={{ margin: "8px 0 0" }}>
              {imp.blueprint_mode === "from_paper"
                ? <button type="button" className="secondary" disabled={busy} onClick={() => onLayout("JEE_MAIN_2025")}>Use the JEE Main layout (75 questions) instead</button>
                : <button type="button" disabled={busy} onClick={() => onLayout("FROM_PAPER")}>Use the paper's own sections</button>}
            </p>
          )}
        </div>
      )}
    </section>
  );
}

/** Why the key column says "missing": key pages not read yet, or read but matched to nothing. */
function KeyStatus({ imp, onChange, onRead, setError }) {
  const unread = (imp.reading?.unread || []).filter((p) => p.kind === "answer_key");
  const failed = [...(imp.reading?.failed || []), ...(imp.reading?.partial || [])].filter((p) => p.kind === "answer_key");
  const none = imp.issues.find((i) => i.code === "key_none_matched");
  const keyDocs = imp.documents.filter((d) => d.kind === "answer_key");
  const [busy, setBusy] = useState(false);
  async function rematch() {
    setError(null);
    setBusy(true);
    try {
      await api.rematchPaper(imp.id);
      onChange();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }
  let text = null;
  if (!keyDocs.length) text = "No answer key uploaded yet. Upload it under Scans, then press Read pages.";
  else if (unread.length) text = `The answer key has ${unread.length} page(s) that have not been read yet (uploaded after the last reading). Press Read pages to read them.`;
  else if (failed.length) text = `${failed.length} answer key page(s) could not be read fully; press Retry failed pages.`;
  else if (none) text = none.message.charAt(0).toUpperCase() + none.message.slice(1) + ".";
  if (!text) return null;
  return (
    <div className="note error" role="alert">
      <p style={{ margin: 0 }}>{text}</p>
      <div className="row" style={{ marginTop: 8 }}>
        {(unread.length > 0 || failed.length > 0) && imp.status !== "extracting" && (
          <button type="button" onClick={() => onRead(unread.length ? {} : { failed_only: true })}>
            {unread.length ? "Read pages" : "Retry failed pages"}
          </button>
        )}
        {keyDocs.length > 0 && !unread.length && (
          <button type="button" className="secondary" disabled={busy} onClick={rematch}
            title="Match the key that was already read to the questions again; no AI call">Match key again</button>
        )}
      </div>
    </div>
  );
}

const signed = (x) => (x > 0 ? `+${x}` : `${x}`);

/** Marks per question: printed on the paper, set by the teacher, or the blueprint's. */
function MarkingPanel({ imp, onChange, setError }) {
  const secs = imp.blueprint?.sections || [];
  const current = secs[0]?.marking;
  const same = secs.every((s) => s.marking.correct === current?.correct && s.marking.incorrect === current?.incorrect);
  const [form, setForm] = useState(null);
  const [busy, setBusy] = useState(false);
  if (!current) return null;
  const v = form || { correct: String(current.correct), incorrect: String(current.incorrect) };
  const source = imp.marking ? "set by you" : imp.printed_marking && imp.blueprint_mode === "from_paper"
    ? "read from the paper's instructions" : "the default (JEE Main)";
  async function run(fn) {
    setError(null);
    setBusy(true);
    try {
      await fn();
      setForm(null);
      onChange();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }
  const locked = imp.status === "published";
  return (
    <Fold panel className="accent-sky" title="Marking"
      summary={same ? `${signed(current.correct)} correct, ${current.incorrect || 0} wrong · ${source}` : "differs by section"}>
      <p className="faint" style={{ marginTop: 0 }}>
        Used for every score of this paper. {imp.printed_marking
          ? `The paper prints ${signed(imp.printed_marking.correct)} for a correct answer and ${imp.printed_marking.incorrect || 0} for a wrong one.`
          : "No marking scheme was found on the paper."}
      </p>
      {!locked && (
        <form className="row" onSubmit={(e) => { e.preventDefault(); run(() => api.setPaperMarking(imp.id, { correct: Number(v.correct), incorrect: Number(v.incorrect) })); }}>
          <label>Correct <input type="number" step="0.25" min="0.25" required value={v.correct} style={{ width: 80 }}
            onChange={(e) => setForm({ ...v, correct: e.target.value })} /></label>
          <label>Wrong <input type="number" step="0.25" max="0" required value={v.incorrect} style={{ width: 80 }}
            onChange={(e) => setForm({ ...v, incorrect: e.target.value })} /></label>
          <button type="submit" disabled={busy}>Save marking</button>
          {imp.marking && (
            <button type="button" className="secondary" disabled={busy} onClick={() => run(() => api.clearPaperMarking(imp.id))}>
              {imp.printed_marking ? "Use the printed marking" : "Use the default"}
            </button>
          )}
        </form>
      )}
    </Fold>
  );
}

function KeyTab({ imp, onChange, onRead, setError }) {
  const key = useApi(() => api.paperKey(imp.id), [imp.id, imp.key_approved, imp.progress?.at]);
  const keyPages = imp.documents.filter((d) => d.kind === "answer_key").flatMap((d) => d.pages);
  const [pageId, setPageId] = useState(null);
  const shown = pageId || keyPages[0]?.id;

  async function approve() {
    setError(null);
    try {
      await api.approvePaperKey(imp.id, {});
      onChange();
    } catch (e) {
      setError(e);
    }
  }
  return (
    <div className="pi-split">
      <div>
        <div className="row">
          {keyPages.map((p) => (
            <button key={p.id} type="button" className="secondary" aria-pressed={p.id === shown} onClick={() => setPageId(p.id)}>
              Page {p.page_no}
            </button>
          ))}
        </div>
        <PageViewer importId={imp.id} pageId={shown} label="Answer key scan"
          pageNo={keyPages.findIndex((p) => p.id === shown) + 1 || undefined} pageCount={keyPages.length} />
      </div>
      <div className="panel">
        <div className="spread">
          <h2>Answer key</h2>
          {imp.key_approved
            ? <span className="pill correct">Approved{imp.key_approved_by ? ` by ${imp.key_approved_by}` : ""}</span>
            : <button type="button" onClick={approve}>Approve whole key</button>}
        </div>
        <p className="faint">Check against the scan, then approve the whole key. Edit single answers on the Questions tab.</p>
        <KeyStatus imp={imp} onChange={onChange} onRead={onRead} setError={setError} />
        <ErrorNote error={key.error} />
        {key.data && (
          <table className="pi-table">
            <thead><tr><th>Q</th><th>Printed</th><th>Answer</th><th>Status</th><th>Source</th></tr></thead>
            <tbody>
              {key.data.map((r) => (
                <tr key={r.question_id} className={(r.confidence ?? 1) < 0.7 && r.source === "extracted" ? "low" : ""}>
                  <td>{r.question_id}</td>
                  <td>{r.printed_number || "–"}</td>
                  <td className="num">{r.correct_answer ?? <span className="pi-warn">missing</span>}
                    {r.numerical_tolerance ? ` ± ${r.numerical_tolerance}` : ""}
                    {r.accepted_answers.length ? ` (also ${r.accepted_answers.join(", ")})` : ""}</td>
                  <td>{r.key_status === "normal" ? "" : r.key_status}</td>
                  <td className="faint">{r.source || "–"}{r.confidence != null && r.source === "extracted" ? ` ${Math.round(r.confidence * 100)}%` : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

function QuestionsTab({ imp, onChange, setError }) {
  const drafts = useApi(() => api.paperDrafts(imp.id), [imp.id, imp.progress?.at]);
  const taxonomy = useApi(() => api.paperTaxonomy(), []);
  const [current, setCurrent] = useState(null);
  const [onlyAttention, setOnlyAttention] = useState(false);
  const [pageIdx, setPageIdx] = useState(0);
  const [busy, setBusy] = useState(false);
  const [bulkDifficulty, setBulkDifficulty] = useState("");

  const list = useMemo(() => {
    const all = drafts.data || [];
    return onlyAttention ? all.filter((d) => draftState(d) !== "approved" || d.issues.length) : all;
  }, [drafts.data, onlyAttention]);
  const draft = list.find((d) => d.question_id === current) || list[0];
  const idx = draft ? list.indexOf(draft) : -1;

  useEffect(() => setPageIdx(0), [draft?.question_id]);
  useEffect(() => {
    function onKey(e) {
      if (e.target.closest("input, textarea, select")) return;
      if ((e.key === "j" || e.key === "J") && idx < list.length - 1) setCurrent(list[idx + 1].question_id);
      if ((e.key === "k" || e.key === "K") && idx > 0) setCurrent(list[idx - 1].question_id);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [idx, list]);

  async function save(changes, approve) {
    setBusy(true);
    setError(null);
    try {
      await api.patchPaperDraft(imp.id, draft.question_id, { changes, approve: approve || undefined });
      drafts.reload();
      onChange();
      if (approve && idx < list.length - 1) setCurrent(list[idx + 1].question_id);
    } catch (e) {
      setError(e);
      drafts.reload();
    } finally {
      setBusy(false);
    }
  }
  async function run(fn) {
    setError(null);
    try {
      await fn();
      drafts.reload();
      onChange();
    } catch (e) {
      setError(e);
    }
  }

  if (drafts.loading && !drafts.data) return <Loading what="Loading questions" />;
  if (!drafts.data?.length) return <p className="muted">No questions yet. Upload the scans and press “Read pages”.</p>;

  const missingDifficulty = drafts.data.filter((d) => !d.fields.difficulty).map((d) => d.question_id);
  const prov = draft ? (draft.field_meta.question_text?.provenance || []) : [];
  const shown = prov[pageIdx] || prov[0];
  const diagrams = (draft?.field_meta.diagrams?.provenance || []).filter((b) => b.page_id === shown?.page_id);
  const boxes = shown ? [{ bbox: shown.bbox }, ...diagrams.map((b) => ({ bbox: b.bbox, kind: "diagram" }))] : [];
  const paperPages = imp.documents.filter((d) => d.kind === "question_paper").flatMap((d) => d.pages);

  return (
    <div>
      <div className="pi-strip" role="list">
        {list.map((d) => (
          <button key={d.question_id} type="button" role="listitem"
                  title={`${d.question_id} (printed ${d.field_meta?._printed?.label ? `${d.field_meta._printed.label} ` : ""}no. ${d.printed_number || "?"}): ${draftState(d)}`}
                  className={`pi-q ${draftState(d)}${d === draft ? " selected" : ""}`} onClick={() => setCurrent(d.question_id)}>
            {d.question_id.replace(/^Q0?/, "")}
          </button>
        ))}
      </div>
      <div className="row pi-tools">
        <label className="row"><input type="checkbox" checked={onlyAttention} onChange={(e) => setOnlyAttention(e.target.checked)} /> Only questions needing attention</label>
        <button type="button" className="secondary" onClick={() => run(() => api.approveCleanDrafts(imp.id))}>Approve all with no issues</button>
        {missingDifficulty.length > 0 && (
          <span className="row">
            <select value={bulkDifficulty} onChange={(e) => setBulkDifficulty(e.target.value)} aria-label="Difficulty for all unset">
              <option value="">Difficulty…</option><option value="easy">Easy</option><option value="medium">Moderate</option><option value="hard">Tough</option>
            </select>
            <button type="button" className="secondary" disabled={!bulkDifficulty}
                    onClick={() => run(() => api.bulkPaperDrafts(imp.id, { question_ids: missingDifficulty, changes: { difficulty: bulkDifficulty } }))}>
              Set for {missingDifficulty.length} without one
            </button>
          </span>
        )}
        <span className="faint">Keys: J / K next and previous, A approve.</span>
      </div>

      {draft && (
        <div className="pi-split">
          <div>
            {prov.length > 1 && (
              <div className="row">
                {prov.map((p, i) => (
                  <button key={i} type="button" className="secondary" aria-pressed={i === pageIdx} onClick={() => setPageIdx(i)}>Part {i + 1}</button>
                ))}
              </div>
            )}
            <PageViewer importId={imp.id} pageId={shown?.page_id} boxes={boxes} label="Question paper scan"
              pageNo={paperPages.findIndex((p) => p.id === shown?.page_id) + 1 || undefined} pageCount={paperPages.length} />
          </div>
          <div className="panel">
            <QuestionForm draft={draft} taxonomy={taxonomy.data} busy={busy} onSave={save} />
          </div>
        </div>
      )}
    </div>
  );
}

function ResponsesUpload({ aid }) {
  const { students, current } = useStudent();
  const [sid, setSid] = useState(current || "");
  const [takenAt, setTakenAt] = useState("");
  const [file, setFile] = useState(null);
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  async function submit(e) {
    e.preventDefault();
    setError(null);
    try {
      const form = new FormData();
      form.append("student_id", sid);
      form.append("taken_at", new Date(takenAt).toISOString());
      form.append("file", file);
      setResult(await api.uploadResponsesCsv(aid, form));
    } catch (err) {
      setError(err);
    }
  }
  return (
    <section className="panel accent-sky" style={{ marginTop: 16 }}>
      <h2>Upload a student's answers</h2>
      <Fold title="CSV format">
        <p className="faint">Columns <code>question_id,answer</code> and, if you have them, <code>time_spent_seconds</code>, <code>status</code>, <code>visits</code>, <code>first_seen_order</code>. Questions not in the file count as not visited.</p>
      </Fold>
      <form className="form-grid" onSubmit={submit}>
        <label>Student
          <select required value={sid} onChange={(e) => setSid(e.target.value)}>
            <option value="">Choose…</option>
            {students.map((s) => <option key={s.student_id} value={s.student_id}>{s.display_name || s.student_id}</option>)}
          </select>
        </label>
        <label>Taken at<input required type="datetime-local" value={takenAt} onChange={(e) => setTakenAt(e.target.value)} /></label>
        <label>Responses CSV<input required type="file" accept=".csv,text/csv" onChange={(e) => setFile(e.target.files[0])} /></label>
        <div><button type="submit">Upload answers</button></div>
      </form>
      <ErrorNote error={error}>Upload failed.</ErrorNote>
      {result && (
        <p className="note">
          Saved: {result.attempted} answered, {result.correct} correct of {result.questions}.{" "}
          <Link to={`/reports/${aid}`}>Open the report</Link> after processing on the Upload page.
        </p>
      )}
    </section>
  );
}

export default function PaperImportPage() {
  const { importId } = useParams();
  const imp = useApi(() => api.paperImport(importId), [importId]);
  const [tab, setTab] = useState("questions");
  const [error, setError] = useState(null);
  const [confirmRegrade, setConfirmRegrade] = useState(null);
  const [published, setPublished] = useState(null);
  const data = imp.data;

  useEffect(() => {
    if (data?.status !== "extracting") return undefined;
    const t = setInterval(imp.reload, 3000);
    return () => clearInterval(t);
  }, [data?.status, imp.reload]);

  const [busy, setBusy] = useState(false);
  async function extract(body = {}) {
    setError(null);
    try {
      await api.extractPaper(importId, body);
      imp.reload();
    } catch (e) {
      setError(e);
    }
  }
  async function setLayout(blueprintId) {
    setError(null);
    setBusy(true);
    try {
      await api.setPaperBlueprint(importId, blueprintId);
      imp.reload();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }
  async function publish(confirm = false) {
    setError(null);
    try {
      const r = await api.publishPaper(importId, { confirm_regrade: confirm });
      setPublished(r);
      setConfirmRegrade(null);
      imp.reload();
    } catch (e) {
      if (e.status === 409 && /confirm_regrade/.test(e.message)) setConfirmRegrade(e.message);
      else setError(e);
    }
  }

  if (imp.loading && !data) return <Loading what="Loading paper" />;
  if (imp.error) return <ErrorNote error={imp.error}>Could not load this paper.</ErrorNote>;
  if (!data) return null;
  const hasFiles = data.documents.length > 0;

  return (
    <div className="papers">
      <div className="page-head">
        <div>
          <p className="faint"><Link to="/papers">Papers</Link> ›</p>
          <h1>{data.assessment_id} <span className="faint">{data.title}</span></h1>
          <p>
            <span className={`pill ${data.status === "published" ? "correct" : data.status === "failed" ? "wrong" : "attention"}`}>{STATUS[data.status] || data.status}</span>{" "}
            {data.pages_failed > 0 && data.status !== "extracting" && (
              <><span className="pill wrong">{data.pages_failed} of {data.pages} pages failed</span>{" "}</>
            )}
            <span className="muted">{data.approved} of {data.questions} approved · key {data.key_approved ? "approved" : "not approved"}</span>
          </p>
        </div>
        <div className="row">
          <button type="button" className="secondary" disabled={!hasFiles || data.status === "extracting"} onClick={() => extract({})}>
            {data.status === "extracting" ? "Reading pages…" : data.status === "failed" ? "Try again" : "Read pages"}
          </button>
          <button type="button" disabled={data.blocker_count > 0} onClick={() => publish(false)}
                  title={data.blocker_count ? `${data.blocker_count} thing(s) left before publishing` : "Publish this paper"}>
            Publish
          </button>
        </div>
      </div>

      <ErrorNote error={error} />
      {data.status === "extracting" ? <ReadingStatus live={data.live} /> : null}
      {confirmRegrade && (
        <div className="note error" role="alert">
          <p>{confirmRegrade}</p>
          <div className="row">
            <button type="button" className="danger" onClick={() => publish(true)}>Publish and re-grade those students</button>
            <button type="button" className="secondary" onClick={() => setConfirmRegrade(null)}>Cancel</button>
          </div>
        </div>
      )}
      {published && (
        <p className="note">Published {published.questions} questions{published.regraded_sittings.length ? `; re-graded ${published.regraded_sittings.length} sitting(s)` : ""}.</p>
      )}
      {data.status !== "extracting" && (
        <ReadingReport imp={data} busy={busy} onRetry={() => extract({ failed_only: true })} onLayout={setLayout} />
      )}
      {data.issues.length > 0 && (
        <ul className="pi-issues">{data.issues.map((i, n) => <li key={n} className={i.severity}>{i.message}</li>)}</ul>
      )}
      {data.blocker_count > 0 && data.questions > 0 && (
        <details className="faint"><summary>{data.blocker_count} thing(s) left before publishing</summary>
          <ul>{data.blockers.slice(0, 40).map((b, n) => <li key={n}>{b}</li>)}</ul>
        </details>
      )}

      {data.questions > 0 && <MarkingPanel imp={data} onChange={imp.reload} setError={setError} />}

      <Fold panel className="accent-amber" title="Scans" open={!hasFiles || data.status === "draft"}
        summary={KINDS.map(({ kind, label }) => {
          const docs = data.documents.filter((d) => d.kind === kind);
          return `${label}: ${docs.length ? `${docs.reduce((n, d) => n + d.page_count, 0)} page(s)` : "none"}`;
        }).join(", ")}>
        <Uploads imp={data} onChange={imp.reload} setError={setError} />
      </Fold>

      <div className="tabs" style={{ margin: "18px 0 12px" }}>
        <button type="button" aria-pressed={tab === "questions"} onClick={() => setTab("questions")}>Questions</button>
        <button type="button" aria-pressed={tab === "key"} onClick={() => setTab("key")}>Answer key</button>
      </div>
      {tab === "questions"
        ? <QuestionsTab imp={data} onChange={imp.reload} setError={setError} />
        : <KeyTab imp={data} onChange={imp.reload} onRead={extract} setError={setError} />}

      {data.status === "published" && <ResponsesUpload aid={data.assessment_id} />}
    </div>
  );
}
