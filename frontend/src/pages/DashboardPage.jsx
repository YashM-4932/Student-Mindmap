import { Link } from "react-router-dom";
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { HeroGrid, TOOLTIP } from "../components/HeroCards.jsx";
import {
  AnswerSheet, Empty, ErrorNote, Fold, Loading, MasteryBar, NeedStudent, PATTERNS, fmtDate, pct,
} from "../components/ui.jsx";
import { useApi } from "../hooks/useApi.js";
import { api } from "../services/api.js";
import { useStudent } from "../state/student.jsx";

function LatestTest({ sid, progress }) {
  const latest = progress[progress.length - 1];
  const detail = useApi(() => api.sitting(sid, latest.assessment_id), [sid, latest.assessment_id]);
  const report = useApi(() => api.report(sid, latest.assessment_id), [sid, latest.assessment_id]);
  const s = latest.score;
  const diagnoses = Object.fromEntries((report.data?.diagnoses || []).map((d) => [d.question_id, d.diagnosis]));
  return (
    <section className="panel score-hero" aria-label="Latest test">
      <div>
        <h2>{latest.title || latest.assessment_id}</h2>
        <p className="faint">{fmtDate(latest.taken_at)}</p>
        <div className="score-big" style={{ marginTop: 14 }}>
          {s.marks}
          <small> / {s.max_marks}</small>
        </div>
        <div className="score-lines">
          <span>{pct(s.accuracy)} accuracy on {s.attempted} answered</span>
          <span>{s.unanswered} not answered</span>
        </div>
        <Link className="button secondary" style={{ marginTop: 14 }} to={`/reports/${latest.assessment_id}`}>
          Open the full report
        </Link>
      </div>
      <div>
        {detail.loading ? <Loading what="Loading answer sheet" /> : null}
        <ErrorNote error={detail.error} />
        {detail.data ? (
          <AnswerSheet mini sections={detail.data.blueprint.sections} items={detail.data.items} diagnoses={diagnoses} />
        ) : null}
      </div>
    </section>
  );
}

const topicName = (t) => t.name ?? t.skill_key.split("/").pop(); // skill_key is an id path; name is for display

function TopicRow({ t }) {
  return (
    <div className="topic-row">
      <div>
        {topicName(t)}
        <div className="path">{t.skill_key.split("/")[0]}, {t.attempts} answered</div>
      </div>
      <MasteryBar value={t.mastery} />
      <span className="num">{pct(t.mastery)}</span>
    </div>
  );
}

const statusTone = (st) => (st === "open" ? "wrong" : st === "improving" || st === "resolved" ? "correct" : "");
const statusText = (st) => (st === "candidate" ? "seen once" : st);

export default function DashboardPage() {
  const { current, students } = useStudent();
  const progress = useApi(() => api.progress(current), [current], { skip: !current });
  const profile = useApi(() => api.profile(current), [current], { skip: !current });
  const sittings = useApi(() => api.sittings(current), [current], { skip: !current });

  if (!current) return <NeedStudent />;
  const name = students.find((s) => s.student_id === current)?.display_name || current;
  const loading = progress.loading || profile.loading || sittings.loading;
  const topics = (profile.data?.skills || []).filter((s) => s.level === "topic" && s.attempts >= 2);
  const weak = [...topics].sort((a, b) => a.mastery - b.mastery).slice(0, 6);
  const strong = [...topics].sort((a, b) => b.mastery - a.mastery).slice(0, 4);
  const insights = (profile.data?.insights || []).filter((i) => i.status !== "resolved").slice(0, 6);
  const processed = progress.data || [];
  const unprocessed = (sittings.data || []).filter((s) => !processed.some((p) => p.assessment_id === s.assessment_id));
  const first = processed[0]?.score.marks;
  const last = processed[processed.length - 1]?.score.marks;

  return (
    <>
      <div className="hero-head">
        <h1 className="gradient-text">brillianse.ai: an interactive universe of learning tracks, mentoring, and evolution.</h1>
        <p className="muted">Unlock a connected realm of learning, progress, and future-ready intelligence.</p>
      </div>
      <ErrorNote error={progress.error || profile.error || sittings.error} />
      {loading ? <Loading /> : null}

      {!loading && processed.length === 0 ? (
        <Empty
          title={unprocessed.length ? "Your tests are waiting to be analysed" : "No tests yet"}
          action={<Link className="button" to="/upload">{unprocessed.length ? "Analyse a test" : "Upload a test"}</Link>}
        >
          {unprocessed.length
            ? "Run the analysis to see marks, mistakes and patterns for each question."
            : "Upload a mock test to see where marks were lost and what to practise."}
        </Empty>
      ) : null}

      {processed.length ? (
        <>
          <HeroGrid sid={current} progress={processed} topics={topics} skills={profile.data?.skills || []} />
          <div className="page-head section-head">
            <div>
              <h2>{name}</h2>
              <p>{processed.length} analysed test{processed.length === 1 ? "" : "s"}</p>
            </div>
            <div className="row">
              <Link className="button secondary" to="/upload">Upload a test</Link>
              <Link className="button" to="/strategy">Plan the next test</Link>
            </div>
          </div>
          {unprocessed.length ? (
            <div className="note attention" style={{ marginBottom: 16 }}>
              {unprocessed.length} test{unprocessed.length === 1 ? " is" : "s are"} not analysed yet:{" "}
              {unprocessed.map((s, n) => (
                <span key={s.assessment_id}>{n ? ", " : ""}<Link to={`/reports/${s.assessment_id}`}>{s.title || s.assessment_id}</Link></span>
              ))}
            </div>
          ) : null}
          <LatestTest sid={current} progress={processed} />
          <div className="grid-2">
            <section className="panel">
              <h2>Topics to work on</h2>
              {weak.length ? (
                <>
                  {weak.slice(0, 3).map((t) => <TopicRow key={t.skill_key} t={t} />)}
                  {weak.length > 3 || strong.length ? (
                    <Fold title="More" summary={`${Math.max(weak.length - 3, 0)} more weak topics, plus your strongest`}>
                      {weak.slice(3).map((t) => <TopicRow key={t.skill_key} t={t} />)}
                      {strong.length ? (
                        <p className="faint" style={{ marginTop: 8 }}>Strongest: {strong.map(topicName).join(", ")}</p>
                      ) : null}
                    </Fold>
                  ) : null}
                </>
              ) : (
                <p className="muted">Topics appear here once you have answered at least two questions in them.</p>
              )}
            </section>
            <section className="panel">
              <h2>Habits to fix</h2>
              {insights.length ? (
                insights.map((i) => (
                  <Fold key={i.id}
                    title={PATTERNS[i.pattern_id] || i.pattern_id}
                    summary={<span className={`pill ${statusTone(i.status)}`}>{statusText(i.status)}</span>}>
                    <p className="muted">{i.summary}</p>
                    <p className="faint">Seen in {i.frequency} test{i.frequency === 1 ? "" : "s"}{i.scope !== "global" ? `, ${i.scope_label ?? i.scope}` : ""}</p>
                  </Fold>
                ))
              ) : (
                <p className="muted">No recurring patterns yet. They appear after a pattern shows up in two tests.</p>
              )}
            </section>
          </div>

          <Fold panel className="accent-sky" title="Marks over time"
            summary={processed.length > 1 ? `${first} → ${last} across ${processed.length} tests` : `${last} on your only test`}>
            <div style={{ height: 200 }}>
              <ResponsiveContainer>
                <LineChart data={processed.map((p) => ({ name: p.assessment_id, marks: p.score.marks }))}>
                  <CartesianGrid stroke="var(--grid)" vertical={false} />
                  <XAxis dataKey="name" tick={{ fontSize: 12, fill: "var(--ink-soft)" }} />
                  <YAxis domain={[0, 300]} tick={{ fontSize: 12, fill: "var(--ink-soft)" }} width={36} />
                  <Tooltip contentStyle={TOOLTIP} />
                  <Line dataKey="marks" stroke="var(--blue)" strokeWidth={2} dot={{ r: 4, fill: "var(--blue)" }} isAnimationActive={false} />
                </LineChart>
              </ResponsiveContainer>
            </div>
            <div className="scroll-x" style={{ marginTop: 8 }}>
              <table>
                <thead>
                  <tr><th>Test</th><th>Date</th><th>Marks</th><th>Accuracy</th><th /></tr>
                </thead>
                <tbody>
                  {[...processed].reverse().map((p) => (
                    <tr key={p.assessment_id}>
                      <td>{p.title || p.assessment_id}</td>
                      <td>{fmtDate(p.taken_at)}</td>
                      <td className="num">{p.score.marks} / {p.score.max_marks}</td>
                      <td className="num">{pct(p.score.accuracy)}</td>
                      <td><Link to={`/reports/${p.assessment_id}`}>Report</Link></td>
                    </tr>
                  ))}
                  {unprocessed.map((s) => (
                    <tr key={s.assessment_id}>
                      <td>{s.title || s.assessment_id}</td>
                      <td>{fmtDate(s.taken_at)}</td>
                      <td colSpan={2} className="muted">Not analysed yet</td>
                      <td><Link to={`/reports/${s.assessment_id}`}>Analyse</Link></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p style={{ marginTop: 8 }}><Link to="/progress">See all progress</Link></p>
          </Fold>
        </>
      ) : null}
    </>
  );
}
