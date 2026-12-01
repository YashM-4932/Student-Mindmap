import { useState } from "react";
import { Link } from "react-router-dom";
import { Empty, ErrorNote, Loading, NeedStudent, SUBJECT_COLORS, fmtDate, mmss, pct } from "../components/ui.jsx";
import { useApi } from "../hooks/useApi.js";
import { api } from "../services/api.js";
import { useStudent } from "../state/student.jsx";

const TRAIT_NAMES = {
  overinvestment: "Over-investing time", premature_skipping: "Skipping too soon", repeated_revisiting: "Revisiting",
  negative_review: "Changing right answers", fatigue: "Late-paper fatigue", subject_switching: "Jumping between subjects",
  previous_plan: "Last plan",
};

function Timeline({ plan }) {
  const total = plan.duration_minutes;
  return (
    <div>
      <div className="timeline" role="img" aria-label="Time plan by section">
        {plan.sections.map((s) => (
          <div key={s.section_id} style={{ width: `${(100 * s.minutes) / total}%`, background: SUBJECT_COLORS[s.subject] || "#55617a" }}
            title={`${s.subject} ${s.question_type}: ${s.minutes} min for ${s.questions} questions`}>
            <strong>{s.subject.slice(0, 4)} {s.question_type === "numerical" ? "num." : "MCQ"}</strong>
            <span>{s.minutes} min</span>
          </div>
        ))}
        <div className="review" style={{ width: `${(100 * plan.review_minutes) / total}%` }} title="Review">
          <strong>Review</strong><span>{plan.review_minutes} min</span>
        </div>
      </div>
      <p className="faint" style={{ marginTop: 6 }}>Left to right is the order to work in. Boxes add up to {total} minutes.</p>
    </div>
  );
}

function PlanView({ s }) {
  const { plan, predicted, explanation } = s;
  const whyFor = Object.fromEntries((explanation.rules || []).map((r) => [r.rule_id, r.why]));
  return (
    <section className="panel stack">
      <div className="spread">
        <h2>{s.exam_label || "Plan for the next test"}</h2>
        <span className="faint">Made {fmtDate(s.created_at)} from {s.based_on_sittings} test{s.based_on_sittings === 1 ? "" : "s"}</span>
      </div>
      {s.confidence === "low" ? (
        <div className="note attention">Based on only {s.based_on_sittings} test{s.based_on_sittings === 1 ? "" : "s"}: treat this plan as a starting point.</div>
      ) : null}
      <p>{explanation.overview}</p>
      {plan.usual_start && plan.usual_start !== plan.section_order[0] ? (
        <p className="faint">You usually start with {plan.usual_start}; this plan starts with {plan.section_order[0]}.</p>
      ) : null}
      <Timeline plan={plan} />
      <div className="grid-3">
        <div>
          <h3>Expected marks</h3>
          <p className="score-big" style={{ fontSize: "2rem", marginTop: 4 }}>{predicted.marks}</p>
          <p className="faint">likely {predicted.low} to {predicted.high}, about {predicted.questions_attempted} questions answered</p>
        </div>
        <div>
          <h3>Your time caps</h3>
          <table>
            <tbody>
              {Object.entries(plan.time_caps_seconds).map(([d, sec]) => (
                <tr key={d}><td>{d}</td><td className="num">{mmss(sec)}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
        <div>
          <h3>Subjects</h3>
          <table>
            <tbody>
              {plan.section_order.map((subj) => (
                <tr key={subj}><td>{subj}</td><td className="num">{pct(plan.subjects[subj].mastery)} mastery</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
      <div>
        <h3>Rules</h3>
        {plan.rules.map((r) => (
          <div className="finding" key={r.id}>
            <strong>{r.rule}</strong>
            {whyFor[r.id] && whyFor[r.id] !== r.rule ? <p className="muted">{whyFor[r.id]}</p> : null}
            {r.id === "mcq_guessing" ? (
              <p className="faint">
                Expected marks for a blind guess: {r.numbers.expected_marks_random_guess}; after ruling out one option:{" "}
                {r.numbers.after_eliminating_one}
                {r.numbers.your_fast_answer_accuracy != null
                  ? `; your quick answers are right ${pct(r.numbers.your_fast_answer_accuracy)} of the time`
                  : ""}.
              </p>
            ) : null}
            {r.topics ? <p className="faint">Topics: {r.topics.map((t) => t.split("/").pop()).join(", ")}</p> : null}
          </div>
        ))}
      </div>
      {plan.question_picks ? (
        <div>
          <h3>Question picks for {plan.question_picks.assessment_id}</h3>
          <p className="faint">{plan.question_picks.rule}</p>
          <p style={{ marginTop: 6 }}><strong>First pass ({plan.question_picks.first_pass.length}):</strong>{" "}
            {plan.question_picks.first_pass.join(", ") || "none"}</p>
          <p style={{ marginTop: 6 }}><strong>Second pass ({plan.question_picks.second_pass.length}):</strong>{" "}
            {plan.question_picks.second_pass.join(", ") || "none"}</p>
        </div>
      ) : null}
      {plan.warnings.length ? (
        <div>
          <h3>Watch out for</h3>
          {plan.warnings.map((w) => (
            <p key={w.trait} style={{ marginTop: 6 }}><strong>{TRAIT_NAMES[w.trait] || w.trait}:</strong> {w.warning}</p>
          ))}
        </div>
      ) : null}
      {explanation.closing ? <p className="muted">{explanation.closing}</p> : null}
      <p className="faint">{s.source === "ai" ? "Explained by AI; every number above was computed from your results." : "Explanation generated from rules (the AI model was not available)."}</p>
    </section>
  );
}

function Evaluation({ s }) {
  const ev = s.evaluation;
  const a = ev.adherence;
  const o = ev.outcome;
  return (
    <div className="finding">
      <div className="spread">
        <strong>{s.exam_label || `Plan from ${fmtDate(s.created_at)}`}, then {ev.assessment_id}</strong>
        <span className={`pill ${a.score >= 0.7 ? "correct" : "attention"}`}>followed {pct(a.score)}</span>
      </div>
      <p>
        Section order {a.section_order_followed ? "followed" : `not followed (you went ${a.actual_order.join(", ")})`}.
        Time per section matched {pct(a.time_adherence)}; {pct(a.time_cap_adherence)} of questions stayed within their cap.
      </p>
      <p>
        Scored {o.marks} against an expected {o.predicted.low} to {o.predicted.high} ({o.vs_prediction} the range).
        {o.difficulty_adjusted_delta != null
          ? ` Accuracy was ${(o.difficulty_adjusted_delta * 100).toFixed(1)} points ${o.difficulty_adjusted_delta >= 0 ? "above" : "below"} what your earlier mastery predicted for this paper.`
          : ""}
      </p>
      {ev.targeted_weaknesses.length ? (
        <p className="muted">Weak topics: {ev.targeted_weaknesses.map((w) => `${w.topic.split("/").pop()} ${w.result}`).join("; ")}.</p>
      ) : null}
      <p className="faint">{ev.interpretation}</p>
    </div>
  );
}

export default function StrategyPage() {
  const { current } = useStudent();
  const list = useApi(() => api.strategies(current), [current], { skip: !current });
  const progress = useApi(() => api.progress(current), [current], { skip: !current });
  const papers = useApi(() => api.paperImports(), []);
  const [label, setLabel] = useState("");
  const [paper, setPaper] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  if (!current) return <NeedStudent />;

  async function make(e) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.createStrategy(current, { exam_label: label.trim() || null, assessment_id: paper || null });
      list.reload();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  const plans = list.data || [];
  const latest = plans.find((p) => p.status === "pending") || null;
  const evaluated = plans.filter((p) => p.evaluation);
  const tests = progress.data?.length || 0;

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Plan the next test</h1>
          <p>A section order, time boxes and rules worked out from your past tests.</p>
        </div>
        <form className="row" onSubmit={make}>
          <input value={label} onChange={(e) => setLabel(e.target.value)} placeholder="Test name (optional)" aria-label="Test name" />
          <select value={paper} onChange={(e) => setPaper(e.target.value)} aria-label="Upcoming paper">
            <option value="">Any JEE Main paper</option>
            {(papers.data || []).filter((p) => p.status === "published").map((p) => (
              <option key={p.id} value={p.assessment_id}>{p.assessment_id}{p.title ? ` – ${p.title}` : ""}</option>
            ))}
          </select>
          <button type="submit" disabled={busy || !tests}>{busy ? "Making the plan…" : latest ? "Make a new plan" : "Make a plan"}</button>
        </form>
      </div>
      <ErrorNote error={error || list.error} />
      {list.loading || progress.loading ? <Loading /> : null}
      {!progress.loading && !tests ? (
        <Empty title="Analyse a test first" action={<Link className="button" to="/upload">Upload a test</Link>}>
          The plan is built from your analysed tests, so it needs at least one.
        </Empty>
      ) : null}
      {latest ? <PlanView s={latest} /> : null}
      {evaluated.length ? (
        <section className="panel" style={{ marginTop: 16 }}>
          <h2>How earlier plans went</h2>
          {evaluated.map((s) => <Evaluation key={s.id} s={s} />)}
        </section>
      ) : null}
    </>
  );
}
