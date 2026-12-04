import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { providerLabel } from "../components/AiSwitch.jsx";
import { ErrorNote, Fold } from "../components/ui.jsx";
import { useApi } from "../hooks/useApi.js";
import { api, getToken, setToken } from "../services/api.js";
import { useStudent } from "../state/student.jsx";

function Step({ n, title, done, children }) {
  return (
    <section className={`panel step${done ? " done" : ""}`}>
      <div className="step-num" aria-hidden="true">{n}</div>
      <div className="step-body">
        <h2>{title}</h2>
        {children}
      </div>
    </section>
  );
}

function readText(file) {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(r.result);
    r.onerror = () => reject(new Error(`Could not read ${file.name}`));
    r.readAsText(file);
  });
}

export default function UploadPage() {
  const { students, current, select, refresh } = useStudent();
  const sittings = useApi(() => api.sittings(current), [current], { skip: !current });
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState("");
  const [newStudent, setNewStudent] = useState({ student_id: "", display_name: "" });
  const [testFile, setTestFile] = useState(null);
  const [csvMeta, setCsvMeta] = useState({ assessment_id: "", taken_at: "", title: "", kind: "mock" });
  const [uploaded, setUploaded] = useState(null);
  const [target, setTarget] = useState("");
  const [images, setImages] = useState([]);
  const [imageResult, setImageResult] = useState(null);
  const [processed, setProcessed] = useState(null);
  const [token, setTokenInput] = useState(getToken());
  const [consent, setConsent] = useState({ given_by: "", ai_processing: true });
  const [confirmDelete, setConfirmDelete] = useState("");
  const [deleted, setDeleted] = useState("");

  const health = useApi(() => api.health(), []);
  const ai = health.data;
  const aiName = ai ? `${providerLabel(ai.ai_provider)} (${ai.ai_model})` : "the AI provider";

  const student = students.find((s) => s.student_id === current);

  // Results belong to the student they were made for: clear them when another one is picked.
  useEffect(() => {
    setUploaded(null);
    setTarget("");
    setImages([]);
    setImageResult(null);
    setProcessed(null);
    setTestFile(null);
  }, [current]);
  const testId = target || uploaded?.assessment_id || sittings.data?.[0]?.assessment_id || "";
  const isCsv = testFile && testFile.name.toLowerCase().endsWith(".csv");

  async function act(kind, fn) {
    setBusy(kind);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(e);
    } finally {
      setBusy("");
    }
  }

  const addStudent = (e) =>
    act("student", async () => {
      e.preventDefault();
      const s = await api.createStudent({
        student_id: newStudent.student_id.trim(),
        display_name: newStudent.display_name.trim() || null,
      });
      await refresh();
      select(s.student_id);
      setNewStudent({ student_id: "", display_name: "" });
    });

  const saveConsent = (e) =>
    act("consent", async () => {
      e.preventDefault();
      await api.recordConsent(current, { ai_processing: consent.ai_processing, given_by: consent.given_by.trim() });
      await refresh();
    });

  const removeStudent = (e) =>
    act("delete", async () => {
      e.preventDefault();
      const id = current;
      await api.deleteStudent(id);
      setConfirmDelete("");
      setUploaded(null);
      setImageResult(null);
      setProcessed(null);
      setTarget("");
      setDeleted(id);
      await refresh();
    });

  const uploadTest = (e) =>
    act("test", async () => {
      e.preventDefault();
      let result;
      if (isCsv) {
        const form = new FormData();
        form.append("file", testFile);
        form.append("student_id", current);
        form.append("assessment_id", csvMeta.assessment_id.trim());
        form.append("taken_at", new Date(csvMeta.taken_at).toISOString());
        if (csvMeta.title.trim()) form.append("title", csvMeta.title.trim());
        form.append("blueprint_id", csvMeta.kind === "homework" ? "JEE_MAIN_HOMEWORK" : "JEE_MAIN_2025");
        result = await api.uploadSittingCsv(form);
      } else {
        let payload;
        try {
          payload = JSON.parse(await readText(testFile));
        } catch {
          throw new Error(`${testFile.name} is not valid JSON. Export the test as JSON or CSV.`);
        }
        if (payload.student_id !== current) {
          throw new Error(`This file belongs to student ${payload.student_id}, but ${current} is selected.`);
        }
        result = await api.uploadSitting(payload);
      }
      setUploaded(result);
      setTarget(result.assessment_id);
      sittings.reload();
    });

  const uploadImages = (e) =>
    act("images", async () => {
      e.preventDefault();
      const form = new FormData();
      images.forEach((f) => form.append("files", f));
      setImageResult(await api.uploadRoughWork(current, testId, form));
    });

  const analyse = () =>
    act("analyse", async () => {
      setProcessed(await api.process(current, testId));
    });

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Upload a test</h1>
          <p>Results, then rough-work photos, then analyse.</p>
        </div>
      </div>
      <ErrorNote error={error} />
      <div className="stack" style={{ marginTop: 12 }}>
        <Step n={1} title="Student" done={!!current}>
          {students.length ? (
            <label className="field" style={{ maxWidth: 320 }}>
              Upload for
              <select value={current} onChange={(e) => select(e.target.value)}>
                {students.map((s) => (
                  <option key={s.student_id} value={s.student_id}>{s.display_name || s.student_id} ({s.student_id})</option>
                ))}
              </select>
            </label>
          ) : null}
          {student ? (
            <div className={`note ${student.consent_ai_processing ? "ok" : "attention"}`}>
              {student.consent_ai_processing
                ? `AI analysis is on for ${student.display_name || student.student_id} (consent from ${student.consent_given_by}).`
                : `AI analysis is off for ${student.display_name || student.student_id}: results and photos stay on this server and are analysed by rules only.`}
            </div>
          ) : null}
          <Fold title="Add a new student" open={!students.length}>
            <form className="form-grid" onSubmit={addStudent}>
              <label className="field">Student ID<input required pattern="[A-Za-z0-9_\-]{1,64}" value={newStudent.student_id}
                onChange={(e) => setNewStudent({ ...newStudent, student_id: e.target.value })} placeholder="S103" /></label>
              <label className="field">Name <span className="faint">optional</span><input value={newStudent.display_name}
                onChange={(e) => setNewStudent({ ...newStudent, display_name: e.target.value })} /></label>
              <div><button type="submit" className="secondary" disabled={!!busy}>{busy === "student" ? "Adding…" : "Add student"}</button></div>
            </form>
          </Fold>
          {student ? (
            <Fold title="Change AI consent" open={!student.consent_given_by}>
            <form className="stack" onSubmit={saveConsent} aria-label="AI analysis consent">
              <div className="form-grid">
                <label className="field">Consent given by
                  <input required value={consent.given_by} placeholder="self, or parent: name"
                    onChange={(e) => setConsent({ ...consent, given_by: e.target.value })} />
                </label>
                <label className="check">
                  <input type="checkbox" checked={consent.ai_processing}
                    onChange={(e) => setConsent({ ...consent, ai_processing: e.target.checked })} />
                  Allow sending this student's results and rough-work photos to {aiName} for analysis. For students under 18, a parent or guardian gives consent.
                </label>
                <div><button type="submit" className="secondary" disabled={!!busy}>{busy === "consent" ? "Saving…" : "Save consent"}</button></div>
              </div>
            </form>
            </Fold>
          ) : null}
        </Step>

        <Step n={2} title="Test results" done={!!uploaded}>
          <form className="stack" onSubmit={uploadTest}>
            <label className="field">
              Results file <span className="faint">JSON (full export) or CSV (one row per question)</span>
              <input type="file" accept=".json,.csv,application/json,text/csv" required
                onChange={(e) => setTestFile(e.target.files[0] || null)} />
            </label>
            {isCsv ? (
              <div className="form-grid">
                <label className="field">Test ID<input required value={csvMeta.assessment_id}
                  onChange={(e) => setCsvMeta({ ...csvMeta, assessment_id: e.target.value })} placeholder="MOCK_03" /></label>
                <label className="field">Taken on<input type="datetime-local" required value={csvMeta.taken_at}
                  onChange={(e) => setCsvMeta({ ...csvMeta, taken_at: e.target.value })} /></label>
                <label className="field">Title <span className="faint">optional</span><input value={csvMeta.title}
                  onChange={(e) => setCsvMeta({ ...csvMeta, title: e.target.value })} /></label>
                <label className="field">Type
                  <select value={csvMeta.kind} onChange={(e) => setCsvMeta({ ...csvMeta, kind: e.target.value })}>
                    <option value="mock">Timed test (JEE Main mock)</option>
                    <option value="homework">Homework (untimed)</option>
                  </select>
                </label>
              </div>
            ) : null}
            <div><button type="submit" disabled={!current || !testFile || !!busy}>{busy === "test" ? "Uploading…" : "Upload results"}</button></div>
          </form>
          {uploaded ? (
            <div className="note ok">
              {uploaded.created ? "Uploaded" : "Already uploaded (no changes)"} {uploaded.assessment_id}: {uploaded.questions} questions,{" "}
              {uploaded.attempted} answered, {uploaded.rough_work_refs} rough-work photos expected.
              {uploaded.warnings?.map((w) => <div key={w}>{w}</div>)}
            </div>
          ) : null}
        </Step>

        <Step n={3} title="Rough work photos" done={!!imageResult?.stored?.length}>
          <p className="muted">Name each photo after its question, like <code>Q14.jpg</code> (<code>Q14_p2.jpg</code> for a second page).</p>
          <form className="stack" onSubmit={uploadImages}>
            <div className="form-grid">
              <label className="field">For test
                <select value={testId} onChange={(e) => setTarget(e.target.value)} disabled={!sittings.data?.length}>
                  {(sittings.data || []).map((s) => <option key={s.assessment_id} value={s.assessment_id}>{s.title || s.assessment_id}</option>)}
                </select>
              </label>
              <label className="field">Photos <span className="faint">JPG or PNG, up to 10 MB each</span>
                <input type="file" multiple accept="image/jpeg,image/png" onChange={(e) => setImages([...e.target.files])} />
              </label>
            </div>
            <div><button type="submit" disabled={!testId || !images.length || !!busy}>{busy === "images" ? "Uploading photos…" : `Upload ${images.length || ""} photos`}</button></div>
          </form>
          {imageResult ? (
            <div className={`note ${imageResult.failed.length || imageResult.unmatched.length ? "attention" : "ok"}`}>
              {imageResult.stored.length} stored
              {imageResult.unmatched.length ? `; no matching question for ${imageResult.unmatched.join(", ")}` : ""}
              {imageResult.failed.map((f) => <div key={f.filename}>{f.filename}: {f.detail}</div>)}
            </div>
          ) : null}
        </Step>

        <Step n={4} title="Analyse" done={!!processed}>
          <p className="muted">
            Reads the rough work {ai?.ai_configured ? `with ${aiName}` : "(when an AI provider is configured)"}, labels every question and updates the profile.
          </p>
          <div><button type="button" onClick={analyse} disabled={!testId || !!busy}>{busy === "analyse" ? "Analysing…" : `Analyse ${testId || "test"}`}</button></div>
          {processed ? (
            <div className="note ok">
              Scored {processed.score.marks} / {processed.score.max_marks}. {processed.vision.analysed} rough-work photos read
              {processed.vision.waiting ? (processed.ai_blocked ? `, ${processed.vision.waiting} not sent to the AI` : `, ${processed.vision.waiting} waiting for the AI model`) : ""}
              {processed.vision.failed ? `, ${processed.vision.failed} could not be read (open the report to try again)` : ""}.{" "}
              {processed.ai_blocked ? <><br />AI is off for this student: {processed.ai_blocked}.{" "}</> : null}
              <Link to={`/reports/${processed.assessment_id}`}>Open the report</Link>
            </div>
          ) : null}
        </Step>

        {deleted ? <div className="note ok">Deleted {deleted} and all of their data.</div> : null}
        <Fold panel className="accent-sky" title="Settings" summary="access token, delete a student">
        {student ? (
          <Fold title="Delete this student's data">
            <form className="stack" onSubmit={removeStudent}>
              <p className="muted">
                Permanently deletes {student.display_name || student.student_id}, every test, photo, report and plan.
                This cannot be undone. Type <strong>{student.student_id}</strong> to confirm.
              </p>
              <div className="row">
                <input value={confirmDelete} onChange={(e) => setConfirmDelete(e.target.value)} aria-label="Student ID to confirm" />
                <button type="submit" className="danger" disabled={confirmDelete !== student.student_id || !!busy}>
                  {busy === "delete" ? "Deleting…" : "Delete student"}
                </button>
              </div>
            </form>
          </Fold>
        ) : null}
        <Fold title="Access token" summary="only needed when the server requires sign-in">
          <form className="row" onSubmit={(e) => { e.preventDefault(); setToken(token.trim()); refresh(); }}>
            <input type="password" value={token} onChange={(e) => setTokenInput(e.target.value)} placeholder="Paste token" style={{ minWidth: 260 }} />
            <button type="submit" className="secondary">Save token</button>
          </form>
        </Fold>
        </Fold>
      </div>
    </>
  );
}
