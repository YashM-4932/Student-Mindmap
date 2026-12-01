import { Link } from "react-router-dom";
import {
  Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import { DIAGNOSIS, Empty, ErrorNote, Loading, NeedStudent, PATTERNS, SUBJECT_COLORS, fmtDate } from "../components/ui.jsx";
import { useApi } from "../hooks/useApi.js";
import { api } from "../services/api.js";
import { useStudent } from "../state/student.jsx";

const DIAG_COLORS = {
  correct_efficient: "#1d7a6c", method_inefficiency: "#7fb8ad", conceptual_gap: "#c8332b",
  computational_slip: "#e06a5f", submission_error: "#9e2a23", approach_thrashing: "#e0a21b",
  risky_guess: "#f0c66b", insufficient_evidence: "#d9a6a1", skipped: "#c4cfdf",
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

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Progress</h1>
          <p>{rows.length} analysed tests from {fmtDate(rows[0].taken_at)} to {fmtDate(rows[rows.length - 1].taken_at)}.</p>
        </div>
      </div>
      <ErrorNote error={progress.error || profile.error} />
      <div className="grid-2" style={{ marginTop: 0 }}>
        <section className="panel">
          <h2>Marks and accuracy</h2>
          <div style={{ height: 240 }}>
            <ResponsiveContainer>
              <LineChart data={scoreData}>
                <CartesianGrid stroke="#dce3ee" vertical={false} />
                <XAxis dataKey="name" tick={{ fontSize: 12 }} />
                <YAxis yAxisId="m" domain={[0, 300]} tick={{ fontSize: 12 }} width={36} />
                <YAxis yAxisId="a" orientation="right" domain={[0, 100]} unit="%" tick={{ fontSize: 12 }} width={44} />
                <Tooltip />
                <Legend />
                <Line yAxisId="m" dataKey="marks" name="Marks" stroke="#1e2a44" strokeWidth={2} isAnimationActive={false} />
                <Line yAxisId="a" dataKey="accuracy" name="Accuracy %" stroke="#1d7a6c" strokeDasharray="4 3" isAnimationActive={false} />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </section>
        <section className="panel">
          <h2>Accuracy by subject</h2>
          <div style={{ height: 240 }}>
            <ResponsiveContainer>
              <LineChart data={subjectData}>
                <CartesianGrid stroke="#dce3ee" vertical={false} />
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
        </section>
      </div>
      <section className="panel" style={{ marginTop: 16 }}>
        <h2>What happened to each question</h2>
        <div style={{ height: 280 }}>
          <ResponsiveContainer>
            <BarChart data={diagData}>
              <CartesianGrid stroke="#dce3ee" vertical={false} />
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
      </section>
      <section className="panel scroll-x" style={{ marginTop: 16 }}>
        <h2>Patterns</h2>
        {insights.length ? (
          <table>
            <thead><tr><th>Pattern</th><th>Where</th><th>Status</th><th>Tests</th><th>First seen</th><th>Last seen</th><th>Evidence</th></tr></thead>
            <tbody>
              {insights.map((i) => (
                <tr key={i.id}>
                  <td>{PATTERNS[i.pattern_id] || i.pattern_id}<div className="faint">{i.summary}</div></td>
                  <td>{i.scope === "global" ? "Whole paper" : i.scope.split("/").pop()}</td>
                  <td><span className={`pill ${i.status === "open" ? "wrong" : i.status === "resolved" || i.status === "improving" ? "correct" : ""}`}>{i.status === "candidate" ? "seen once" : i.status}</span></td>
                  <td className="num">{i.frequency}</td>
                  <td>{fmtDate(i.first_seen_at)}</td>
                  <td>{fmtDate(i.last_seen_at)}</td>
                  <td>{i.evidence_refs.slice(0, 4).map((r) => <span className="chip" key={`${r.assessment_id}-${r.question_id}`}>{r.assessment_id} {r.question_id}</span>)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p className="muted">No patterns yet.</p>
        )}
      </section>
    </>
  );
}
