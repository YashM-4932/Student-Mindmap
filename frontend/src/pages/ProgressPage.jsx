import { Link } from "react-router-dom";
import {
  Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import { DIAGNOSIS, Empty, ErrorNote, Fold, Loading, NeedStudent, PATTERNS, SUBJECT_COLORS, fmtDate } from "../components/ui.jsx";
import { useApi } from "../hooks/useApi.js";
import { api } from "../services/api.js";
import { useStudent } from "../state/student.jsx";

const DIAG_COLORS = {
  correct_efficient: "#2fd08a", method_inefficiency: "#1f8a5e", conceptual_gap: "#ff5a52",
  computational_slip: "#ff8a7a", submission_error: "#b4231c", approach_thrashing: "#f5b83d",
  risky_guess: "#ffd77a", insufficient_evidence: "#8f5a56", skipped: "#3a4356",
};

export default function ProgressPage() {
  const { current } = useStudent();
  const progress = useApi(() => api.progress(current), [current], { skip: !current });
  const profile = useApi(() => api.profile(current), [current], { skip: !current });
  if (!current) return <NeedStudent />;
  if (progress.loading || profile.loading) return <Loading />;
  const rows = progress.data || [];
  if (!rows.length) {
    return (
      <Empty title="No analysed tests yet" action={<Link className="button" to="/upload">Upload a test</Link>}>
        Progress appears once at least one test has been analysed.
      </Empty>
    );
  }
  const subjects = Object.keys(rows[0].subjects);
  const scoreData = rows.map((r) => ({ name: r.assessment_id, marks: r.score.marks, accuracy: Math.round(100 * (r.score.accuracy || 0)) }));
  const subjectData = rows.map((r) => ({
    name: r.assessment_id,
    ...Object.fromEntries(subjects.map((s) => [s, r.subjects[s]?.accuracy == null ? null : Math.round(100 * r.subjects[s].accuracy)])),
  }));
  const diagKeys = Object.keys(DIAG_COLORS).filter((k) => rows.some((r) => r.diagnoses[k]));
  const diagData = rows.map((r) => ({ name: r.assessment_id, ...r.diagnoses }));
  const insights = profile.data?.insights || [];
  const lastRow = rows[rows.length - 1];
  const subjectSummary = subjects
    .map((s) => `${s} ${lastRow.subjects[s]?.accuracy == null ? "–" : `${Math.round(100 * lastRow.subjects[s].accuracy)}%`}`)
    .join(", ") + " on the latest test";

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Progress</h1>
          <p>{rows.length} analysed test{rows.length === 1 ? "" : "s"} from {fmtDate(rows[0].taken_at)} to {fmtDate(rows[rows.length - 1].taken_at)}.</p>
        </div>
      </div>
      <ErrorNote error={progress.error || profile.error} />
      <section className="panel accent-teal">
          <h2>Marks and accuracy</h2>
          <div style={{ height: 240 }}>
            <ResponsiveContainer>
              <LineChart data={scoreData}>
                <CartesianGrid stroke="#232937" vertical={false} />
                <XAxis dataKey="name" tick={{ fontSize: 12 }} />
                <YAxis yAxisId="m" domain={[0, 300]} tick={{ fontSize: 12 }} width={36} />
                <YAxis yAxisId="a" orientation="right" domain={[0, 100]} unit="%" tick={{ fontSize: 12 }} width={44} />
                <Tooltip />
                <Legend />
                <Line yAxisId="m" dataKey="marks" name="Marks" stroke="#3b82f6" strokeWidth={2} isAnimationActive={false} />
                <Line yAxisId="a" dataKey="accuracy" name="Accuracy %" stroke="#2fd08a" strokeDasharray="4 3" isAnimationActive={false} />
              </LineChart>
            </ResponsiveContainer>
          </div>
      </section>
      <Fold panel className="accent-violet" title="Accuracy by subject" summary={subjectSummary}>
          <div style={{ height: 240 }}>
            <ResponsiveContainer>
              <LineChart data={subjectData}>
                <CartesianGrid stroke="#232937" vertical={false} />
                <XAxis dataKey="name" tick={{ fontSize: 12 }} />
                <YAxis domain={[0, 100]} unit="%" tick={{ fontSize: 12 }} width={44} />
                <Tooltip />
                <Legend />
                {subjects.map((s) => (
                  <Line key={s} dataKey={s} stroke={SUBJECT_COLORS[s]} strokeWidth={2} connectNulls isAnimationActive={false} />
                ))}
              </LineChart>
            </ResponsiveContainer>
          </div>
      </Fold>
      <Fold panel className="accent-amber" title="What happened to each question" summary="correct, slow, wrong and blank, test by test">
        <div style={{ height: 280 }}>
          <ResponsiveContainer>
            <BarChart data={diagData}>
              <CartesianGrid stroke="#232937" vertical={false} />
              <XAxis dataKey="name" tick={{ fontSize: 12 }} />
              <YAxis tick={{ fontSize: 12 }} width={36} />
              <Tooltip />
              <Legend />
              {diagKeys.map((k) => (
                <Bar key={k} dataKey={k} name={DIAGNOSIS[k]?.label || k} stackId="d" fill={DIAG_COLORS[k]} isAnimationActive={false} />
              ))}
            </BarChart>
          </ResponsiveContainer>
        </div>
      </Fold>
      <section className="panel accent-rose" style={{ marginTop: 16 }}>
        <h2>Patterns</h2>
        {insights.length ? (
          insights.map((i) => (
            <Fold key={i.id}
              title={PATTERNS[i.pattern_id] || i.pattern_id}
              summary={
                <>
                  <span className={`pill ${i.status === "open" ? "wrong" : i.status === "resolved" || i.status === "improving" ? "correct" : ""}`}>{i.status === "candidate" ? "seen once" : i.status}</span>{" "}
                  {i.frequency} test{i.frequency === 1 ? "" : "s"}
                </>
              }>
              <p className="muted">{i.summary}</p>
              <p className="faint">
                {i.scope === "global" ? "Whole paper" : (i.scope_label ?? i.scope).split("/").pop()}, first seen {fmtDate(i.first_seen_at)}, last seen {fmtDate(i.last_seen_at)}
              </p>
              {i.evidence_refs.length ? (
                <div>{i.evidence_refs.slice(0, 4).map((r) => <span className="chip" key={`${r.assessment_id}-${r.question_id}`}>{r.assessment_id} {r.question_id}</span>)}</div>
              ) : null}
            </Fold>
          ))
        ) : (
          <p className="muted">No patterns yet.</p>
        )}
      </section>
    </>
  );
}
