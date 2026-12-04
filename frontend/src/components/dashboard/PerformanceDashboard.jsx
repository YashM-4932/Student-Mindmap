import { Fold, fmtDate } from "../ui.jsx";
import "./dashboard.css";

/**
 * Overview of one test, in the same plain panel style as the rest of the app.
 * Every tile opens a detail drawer. Pure presentation: every number comes from
 * GET /api/students/{sid}/sittings/{aid}/dashboard (see PerformanceDashboardPage).
 */
function Tile({ cardKey, label, onOpen, children, sub }) {
  return (
    <button type="button" className="pd-tile" onClick={() => onOpen(cardKey)} aria-label={`${label}: open details`}>
      <span className="pd-tile-label">{label}</span>
      <span className="pd-tile-value">{children}</span>
      {sub ? <span className="pd-tile-sub">{sub}</span> : null}
      <span className="pd-tile-more" aria-hidden="true">Details ›</span>
    </button>
  );
}

const shortChapter = (name) => (name ? name.split("/").pop() : "–");
const fmt = (x) => (x === null || x === undefined ? "–" : Number(x).toFixed(1));
// Marks to one decimal, the same rounding as the "+N" total beside them (12.32 → 12.3, 5 → 5).
const fmtMarks = (x) => String(Math.round((x || 0) * 10) / 10);

export default function PerformanceDashboard({ data, onBack, onOpenCard, onOpenStrategy }) {
  const s = data.score;
  const left = data.marks_left;
  const attemptedAvg = data.time.avg_seconds_per_attempted;
  const pos = data.habits.positive.length;
  const neg = data.habits.negative.length;
  const recoverable = Math.round(((left.confirmed_marks || 0) + (left.estimated_marks || 0)) * 10) / 10;

  return (
    <div className="pd-root">
      <div className="page-head">
        <div>
          <h1>Test overview</h1>
          <p>{data.title}, {fmtDate(data.taken_at)}</p>
        </div>
        <div className="row">
          <button type="button" className="secondary" onClick={onBack}>Back to report</button>
          <button type="button" onClick={onOpenStrategy}>Plan the next test</button>
        </div>
      </div>

      <section className="panel pd-hero">
        <button type="button" className="pd-hero-block" onClick={() => onOpenCard("score")} aria-label="Score: open details">
          <span className="pd-tile-label">Score</span>
          <span className="score-big">{s.marks}<small> / {s.max_marks}</small></span>
          <span className="muted">
            {s.correct} correct, {s.incorrect} wrong, {s.unattempted + s.not_visited} not answered
          </span>
          <span className="pd-tile-more" aria-hidden="true">By subject and difficulty ›</span>
        </button>
        <button type="button" className="pd-hero-block" onClick={() => onOpenCard("marks_left")}
          aria-label="Marks you can recover: open details">
          <span className="pd-tile-label">Marks you can recover</span>
          <span className="score-big pd-recover">+{recoverable}</span>
          <span className="muted">
            {fmt(left.current_percent)}% now, {fmt(left.potential_percent)}% possible
            ({fmtMarks(left.confirmed_marks)} certain, {fmtMarks(left.estimated_marks)} estimated)
          </span>
          <span className="pd-tile-more" aria-hidden="true">Where the marks went ›</span>
        </button>
      </section>

      <div className="pd-tiles">
        <Tile cardKey="questionwise" label="Question by question" onOpen={onOpenCard}
          sub={`${s.not_visited} never opened`}>
          <span className="pd-c ok">{s.correct} right</span> · <span className="pd-c bad">{s.incorrect} wrong</span> ·{" "}
          <span className="pd-c">{s.unattempted + s.not_visited} blank</span>
        </Tile>
        <Tile cardKey="avg_time" label="Time per question" onOpen={onOpenCard} sub="average on answered questions">
          {attemptedAvg === null ? "–" : `${(attemptedAvg / 60).toFixed(1)} min`}
        </Tile>
        <Tile cardKey="test_chapters" label="Best chapter" onOpen={onOpenCard}
          sub={data.top_chapter ? `${data.top_chapter.correct}/${data.top_chapter.attempted} correct` : "needs more answers"}>
          {data.top_chapter ? shortChapter(data.top_chapter.name) : "–"}
        </Tile>
        <Tile cardKey="positive_habits" label="What went well" onOpen={onOpenCard}>
          {pos} habit{pos === 1 ? "" : "s"}
        </Tile>
        <Tile cardKey="negative_habits" label="Habits to fix" onOpen={onOpenCard}>
          {neg} habit{neg === 1 ? "" : "s"}
        </Tile>
        <Tile cardKey="overall_mindmap" label="All your chapters" onOpen={onOpenCard} sub="opens the mindmap">
          Strong and weak
        </Tile>
      </div>

      {data.data_notes.length ? (
        <Fold panel title="Notes about this data" summary={`${data.data_notes.length} note${data.data_notes.length === 1 ? "" : "s"}`}>
          {data.data_notes.map((n) => <p key={n} className="faint">{n}</p>)}
        </Fold>
      ) : null}
    </div>
  );
}
