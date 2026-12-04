import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  AnswerSheet, DIAGNOSIS, DiagnosisPill, Empty, ErrorNote, Fold, Loading, NeedStudent, SheetLegend, difficultyLabel, fmtDate, isMissingTest, MissingTest, mmss, pct,
} from "../components/ui.jsx";
import { useApi } from "../hooks/useApi.js";
import { api, getToken } from "../services/api.js";
import { useStudent } from "../state/student.jsx";

/** Fetches the image with the API token (if any) so it also works when auth is switched on. */
function RoughWorkImage({ url, alt }) {
  const [src, setSrc] = useState(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let objectUrl;
    let alive = true;
    const token = getToken();
    fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} })
      .then((r) => (r.ok ? r.blob() : Promise.reject(new Error(String(r.status)))))
      .then((b) => {
        objectUrl = URL.createObjectURL(b);
        if (alive) setSrc(objectUrl);
      })
      .catch(() => alive && setFailed(true));
    return () => {
      alive = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [url]);
  if (failed) return <p className="faint">The rough-work image could not be loaded.</p>;
  if (!src) return <Loading what="Loading rough work" />;
  return <img src={src} alt={alt} style={{ maxWidth: "100%", border: "1px solid #323a4b", borderRadius: 4 }} />;
}

function QuestionDetail({ item, diagnosis }) {
  const q = item.question;
  const a = item.attempt;
  const page = item.rough_work.find((r) => r.file_url);
  const pending = item.rough_work.find((r) => !r.file_url);
  return (
    <section className="panel" aria-live="polite">
      <div className="spread">
        <h2>{q.question_id}: {q.subtopic}</h2>
        {diagnosis ? <DiagnosisPill diagnosis={diagnosis.diagnosis} /> : null}
      </div>
      <p className="faint">{q.subject} / {q.chapter} / {q.topic}, {difficultyLabel(q.difficulty)}</p>
      <div className="grid-2" style={{ marginTop: 10 }}>
        <div>
          <table>
            <tbody>
              <tr><th>Your answer</th><td>{a.student_answer ?? "left blank"}</td></tr>
              <tr><th>Answer key</th><td>{q.correct_answer}</td></tr>
              <tr><th>Time spent</th><td className="num">{mmss(a.time_spent_seconds)} (benchmark {mmss(q.expected_time_seconds)})</td></tr>
              <tr><th>Opened</th><td className="num">{a.visits === 1 ? "once" : `${a.visits} times`}; answer changed {a.answer_changes === 0 ? "never" : a.answer_changes === 1 ? "once" : `${a.answer_changes} times`}</td></tr>
              {diagnosis ? (
                <tr><th>Why</th><td>{diagnosis.rationale} <span className="faint">({pct(diagnosis.confidence)} confidence{diagnosis.eligible_for_memory ? "" : ", not used for your profile"})</span></td></tr>
              ) : null}
            </tbody>
          </table>
        </div>
        <div>
          {page ? (
            <>
              <RoughWorkImage url={page.file_url} alt={`Rough work for ${q.question_id}`} />
              <p className="faint">
                {page.status === "analyzed"
                  ? "Rough work read and used for the label."
                  : page.status === "unreadable"
                    ? "Rough work was too hard to read, so it was not used."
                    : "Rough work uploaded, not read yet."}
              </p>
            </>
          ) : pending ? (
            <p className="muted">Rough work is expected ({pending.filename}) but has not been uploaded.</p>
          ) : (
            <p className="muted">No rough work for this question.</p>
          )}
        </div>
      </div>
    </section>
  );
}

function Feedback({ report, onGenerate, busy }) {
  const fb = report.feedback;
  return (
    <section className="panel accent-rose">
      <div className="spread">
        <h2>Feedback</h2>
        <button type="button" className={fb ? "secondary" : ""} onClick={onGenerate} disabled={busy}>
          {busy ? "Writing feedback…" : fb ? "Write it again" : "Write feedback"}
        </button>
      </div>
      {!fb ? (
        <p className="muted">Get a short explanation of what went wrong and what to practise, linked to your questions.</p>
      ) : (
        <>
          <p>{fb.report.summary}</p>
          {fb.report.next_steps.length ? (
            <>
              <h3 style={{ marginTop: 14 }}>What to do next</h3>
              <ul className="lead-list">{fb.report.next_steps.map((s, i) => <li key={i}>{s}</li>)}</ul>
            </>
          ) : null}
          {fb.report.findings.length ? (
          <Fold title="Why" className="fold-group"
            summary={`${fb.report.findings.length} findings behind these steps, each with its evidence`}>
          {fb.report.findings.map((f, i) => (
            <Fold key={i}
              title={<span className={`pill ${DIAGNOSIS[f.type]?.tone || ""}`}>{DIAGNOSIS[f.type]?.label || f.type.replace(/_/g, " ")}</span>}
              summary={<span style={{ color: "var(--ink)" }}>{f.recommendation}</span>}>
              <p className="muted">{f.finding}</p>
              {f.estimated_time_saved_seconds ? (
                <p className="faint">Could save {mmss(f.estimated_time_saved_seconds)}.</p>
              ) : null}
              {f.better_approaches?.length ? (
                <p className="faint">
                  Faster method:{" "}
                  {f.better_approaches.map((b) => `${b.question_id}: ${b.better_approach.replace(/_/g, " ")}`
                    + (b.approach_used ? ` instead of ${b.approach_used.replace(/_/g, " ")}` : "")).join("; ")}
                </p>
              ) : null}
              {f.question_ids.length ? (
                <div>{f.question_ids.map((q) => <span className="chip" key={q}>{q}</span>)}</div>
              ) : null}
            </Fold>
          ))}
          </Fold>
          ) : null}
          <p className="faint" style={{ marginTop: 10 }}>
            {fb.source === "ai"
              ? `Written by AI (${fb.model}) from your results; every number comes from the analysis.`
              : "Generated from your results by rules (the AI model was not available)."}
          </p>
        </>
      )}
    </section>
  );
}

export function ReportList() {
  const { current } = useStudent();
  const sittings = useApi(() => api.sittings(current), [current], { skip: !current });
  if (!current) return <NeedStudent />;
  return (
    <>
      <div className="page-head"><h1>Reports</h1></div>
      <ErrorNote error={sittings.error} />
      {sittings.loading ? <Loading /> : null}
      {sittings.data && !sittings.data.length ? (
        <Empty title="No tests yet" action={<Link className="button" to="/upload">Upload a test</Link>}>
          Upload a mock test to get a question-by-question report.
        </Empty>
      ) : null}
      {sittings.data?.length ? (
        <section className="panel scroll-x">
          <table>
            <thead><tr><th>Test</th><th>Date</th><th>Answered</th><th>Correct</th></tr></thead>
            <tbody>
              {sittings.data.map((s) => (
                <tr key={s.assessment_id}>
                  <td><Link to={`/reports/${s.assessment_id}`}>{s.title || s.assessment_id}</Link></td>
                  <td>{fmtDate(s.taken_at)}</td>
                  <td className="num">{s.attempted} / {s.questions}</td>
                  <td className="num">{s.correct}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      ) : null}
    </>
  );
}

export default function ReportPage() {
  const { aid } = useParams();
  const { current } = useStudent();
  const detail = useApi(() => api.sitting(current, aid), [current, aid], { skip: !current });
  const report = useApi(() => api.report(current, aid), [current, aid], { skip: !current });
  const [busy, setBusy] = useState("");
  const [actionError, setActionError] = useState(null);
  const [selected, setSelected] = useState(null);
  const [filter, setFilter] = useState("all");
  // Rows lower on the page open the question panel near the answer sheet, so scroll to it.
  const jumpPending = useRef(false);
  useEffect(() => {
    if (!jumpPending.current || !selected) return;
    jumpPending.current = false;
    document.getElementById("q-detail")?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, [selected]);
  const jump = (q) => {
    setSelected(q);
    jumpPending.current = true;
  };

  const diagnoses = useMemo(
    () => Object.fromEntries((report.data?.diagnoses || []).map((d) => [d.question_id, d])),
    [report.data],
  );

  if (!current) return <NeedStudent />;

  async function run(kind, fn) {
    setBusy(kind);
    setActionError(null);
    try {
      await fn();
      report.reload();
      detail.reload();
    } catch (e) {
      setActionError(e);
    } finally {
      setBusy("");
    }
  }

  const notProcessed = report.error?.status === 404 && !detail.error;
  // The render right after the student is picked has no data and no error yet: treat it as loading.
  const pending = (r) => r.loading || (!r.data && !r.error);
  if (pending(detail) || pending(report)) return <Loading what="Loading report" />;
  if (isMissingTest(detail.error)) return <MissingTest id={aid} />;
  if (detail.error) return <ErrorNote error={detail.error} />;
  const items = detail.data.items;

  if (notProcessed) {
    return (
      <>
        <div className="page-head"><h1>{detail.data.title || aid}</h1></div>
        <ErrorNote error={actionError} />
        <Empty
          title="This test hasn't been analysed yet"
          action={
            <button type="button" onClick={() => run("analyse", () => api.process(current, aid))} disabled={!!busy}>
              {busy ? "Analysing…" : "Analyse this test"}
            </button>
          }
        >
          Analysis reads any uploaded rough work, labels every question and updates your profile.
        </Empty>
      </>
    );
  }
  if (report.error) return <ErrorNote error={report.error} />;

  const d = report.data.digest;
  const s = d.score;
  const sections = detail.data.blueprint.sections;
  const shown = items.filter((it) => filter === "all" || diagnoses[it.question.question_id]?.diagnosis === filter);
  const counts = d.diagnoses;
  const selectedItem = items.find((it) => it.question.question_id === selected);
  const waiting = report.data.processing?.vision?.waiting;
  const failedReads = report.data.processing?.vision?.failed;
  const aiBlocked = report.data.processing?.ai_blocked;
  const sectionRows = sections
    .map((sec) => ({ sec, v: d.sections[sec.section_id] }))
    .filter((r) => r.v && r.v.attempted);
  const best = [...sectionRows].sort((a, b) => (b.v.accuracy ?? 0) - (a.v.accuracy ?? 0))[0];
  const worstSink = d.time_sinks[0];
  const sectionSummary = [
    best ? `Best: ${best.sec.subject} ${best.sec.question_type === "numerical" ? "numerical" : "MCQ"} ${pct(best.v.accuracy)}` : null,
    worstSink ? `slowest: ${worstSink.question_id} (${mmss(worstSink.time_spent_seconds)})` : null,
  ].filter(Boolean).join(", ");

  return (
    <>
      <div className="page-head">
        <div>
          <h1>{detail.data.title || aid}</h1>
          <p>{fmtDate(detail.data.taken_at)}</p>
        </div>
        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
          <Link className="button" to={`/overview/${encodeURIComponent(aid)}`}>Test overview</Link>
          <button type="button" className="secondary" onClick={() => run("analyse", () => api.process(current, aid))} disabled={!!busy}>
            {busy === "analyse" ? "Analysing…" : "Analyse again"}
          </button>
        </div>
      </div>
      <ErrorNote error={actionError} />
      {waiting || failedReads ? (
        <div className="note attention" style={{ marginBottom: 16 }}>
          {aiBlocked ? <p style={{ margin: "0 0 6px" }}>AI is off for this student: {aiBlocked}.</p> : null}
          {waiting ? `${waiting} rough-work image${waiting === 1 ? " is" : "s are"} waiting to be read. ` : ""}
          {failedReads ? `${failedReads} rough-work image${failedReads === 1 ? "" : "s"} could not be read by the AI. ` : ""}
          Labels for those questions use timing data only.
          {failedReads && !aiBlocked ? (
            <div style={{ marginTop: 8 }}>
              <button type="button" className="secondary" disabled={!!busy} onClick={() => run("analyse", () => api.process(current, aid))}>
                {busy === "analyse" ? "Reading…" : "Try reading them again"}
              </button>
            </div>
          ) : null}
        </div>
      ) : aiBlocked ? (
        <div className="note attention" style={{ marginBottom: 16 }}>AI is off for this student: {aiBlocked}.</div>
      ) : null}

      <section className="panel score-hero">
        <div>
          <div className="score-big">{s.marks}<small> / {s.max_marks}</small></div>
          <div className="score-lines">
            <span>{pct(s.accuracy)} accuracy</span>
            <span>{s.correct} correct, {s.incorrect} wrong</span>
            <span>{s.unanswered} not answered</span>
          </div>
        </div>
        <div className="stack">
          <AnswerSheet sections={sections} items={items}
            diagnoses={Object.fromEntries(Object.entries(diagnoses).map(([k, v]) => [k, v.diagnosis]))}
            selected={selected} onSelect={(q) => setSelected(q === selected ? null : q)} />
          <SheetLegend />
        </div>
      </section>

      {selectedItem ? (
        <div id="q-detail" style={{ marginTop: 16, scrollMarginTop: 16 }}>
          <QuestionDetail item={selectedItem} diagnosis={diagnoses[selected]} />
        </div>
      ) : (
        <p className="faint" style={{ marginTop: 8 }}>Select a bubble to see that question's evidence.</p>
      )}

      <div style={{ marginTop: 16 }}>
        <Feedback report={report.data} busy={busy === "feedback"}
          onGenerate={() => run("feedback", () => api.generateFeedback(current, aid, Boolean(report.data?.feedback)))} />
      </div>

      <Fold panel className="accent-sky" title="Sections and time" summary={sectionSummary}>
      <p className="muted">
        {s.unanswered} left blank, {s.not_visited} never opened.
        Final quarter of the paper: {pct(d.final_segment.accuracy)} accuracy vs {pct(d.final_segment.earlier_accuracy)} earlier.
      </p>
      <div className="grid-2">
        <section className="scroll-x">
          <h3 style={{ marginBottom: 6 }}>By section</h3>
          <table>
            <thead><tr><th>Section</th><th>Marks</th><th>Accuracy</th><th>Time</th></tr></thead>
            <tbody>
              {sections.map((sec) => {
                const v = d.sections[sec.section_id];
                return v ? (
                  <tr key={sec.section_id}>
                    <td>{sec.subject} {sec.question_type === "numerical" ? "numerical" : "MCQ"}</td>
                    <td className="num">{v.marks}</td>
                    <td className="num">{pct(v.accuracy)} <span className="faint">({v.correct}/{v.attempted})</span></td>
                    <td className="num">{mmss(v.time_seconds)}</td>
                  </tr>
                ) : null;
              })}
            </tbody>
          </table>
        </section>
        <section className="scroll-x">
          <h3 style={{ marginBottom: 6 }}>Biggest time sinks</h3>
          {d.time_sinks.length ? (
            <table>
              <thead><tr><th>Question</th><th>Time</th><th>Over by</th><th>Result</th></tr></thead>
              <tbody>
                {d.time_sinks.slice(0, 6).map((t) => (
                  <tr key={t.question_id}>
                    <td><button type="button" className="secondary" style={{ padding: "1px 8px" }} onClick={() => jump(t.question_id)}>{t.question_id}</button> <span className="faint">{t.topic.split("/").pop()}</span></td>
                    <td className="num">{mmss(t.time_spent_seconds)}</td>
                    <td className="num">{mmss(t.excess_seconds)}</td>
                    <td>{t.outcome}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <p className="muted">No question took more than twice its benchmark time.</p>
          )}
        </section>
      </div>
      </Fold>

      <Fold panel className="accent-amber" title="Every question" summary={`${items.length} questions with answer, time and label`}>
        <div className="spread">
          <span />
          <div className="tabs" role="group" aria-label="Filter questions">
            <button type="button" aria-pressed={filter === "all"} onClick={() => setFilter("all")}>All ({items.length})</button>
            {Object.entries(counts).map(([k, n]) => (
              <button type="button" key={k} aria-pressed={filter === k} onClick={() => setFilter(k)}>
                {DIAGNOSIS[k]?.label || k} ({n})
              </button>
            ))}
          </div>
        </div>
        <div className="scroll-x" style={{ marginTop: 10 }}>
          <table>
            <thead><tr><th>Q</th><th>Topic</th><th>Answer</th><th>Time</th><th>Label</th><th>Why</th></tr></thead>
            <tbody>
              {shown.map((it) => {
                const q = it.question;
                const dg = diagnoses[q.question_id];
                return (
                  <tr key={q.question_id} onClick={() => jump(q.question_id)} style={{ cursor: "pointer" }}>
                    <td>{q.question_id}</td>
                    <td>{q.subtopic}<div className="faint">{q.subject}, {difficultyLabel(q.difficulty)}</div></td>
                    <td className="num">{it.attempt.student_answer ?? "–"} <span className="faint">/ {q.correct_answer}</span></td>
                    <td className="num">{mmss(it.attempt.time_spent_seconds)}</td>
                    <td>{dg ? <DiagnosisPill diagnosis={dg.diagnosis} /> : null}</td>
                    <td className="muted" style={{ maxWidth: 360 }}>{dg?.rationale}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Fold>
    </>
  );
}
