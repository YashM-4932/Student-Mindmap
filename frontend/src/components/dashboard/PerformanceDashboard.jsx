import { Alert, Check, ChevronLeft, Hourglass, Plus, XIcon } from "./icons.jsx";
import "./dashboard.css";

/**
 * Dark bento dashboard for one test. Pure presentation: every number comes from
 * GET /api/students/{sid}/sittings/{aid}/dashboard (see PerformanceDashboardPage).
 */
function Card({ cardKey, className, label, onOpen, children }) {
  return (
    <button type="button" className={`pd-card ${className}`} onClick={() => onOpen(cardKey)}
      aria-label={`${label}: open details`}>
      {children}
      <Plus size={16} stroke={2.75} className="pd-plus" />
    </button>
  );
}

const shortChapter = (name) => (name ? name.split("/").pop() : "–");

export default function PerformanceDashboard({ data, onBack, onOpenCard, onOpenStrategy }) {
  const s = data.score;
  const left = data.marks_left;
  const attemptedAvg = data.time.avg_seconds_per_attempted;
  const pos = data.habits.positive.length;
  const neg = data.habits.negative.length;
  const fmt = (x) => (x === null || x === undefined ? "–" : Number(x).toFixed(1));

  return (
    <div className="pd-root">
      <div className="pd-wrap">
        <header className="pd-head">
          <button type="button" className="pd-iconbtn" onClick={onBack} aria-label="Back">
            <ChevronLeft size={24} />
          </button>
          <div>
            <h1>Marks and Overall Performance on {data.title}</h1>
            <p>{new Date(data.taken_at).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" })}</p>
          </div>
        </header>

        <div className="pd-grid">
          <Card cardKey="score" className="pd-c-score" label="Score" onOpen={onOpenCard}>
            <span className="pd-label">Score</span>
            <div className="pd-score"><span className="gold">{s.marks}</span>/{s.max_marks}</div>
          </Card>

          <Card cardKey="questionwise" className="pd-c-qw" label="Questionwise analysis" onOpen={onOpenCard}>
            <span className="pd-label">Questionwise Analysis</span>
            <div className="pd-badges">
              <span title="Correct"><span className="pd-dot ok"><Check size={12} stroke={3} /></span>{s.correct}</span>
              <span title="Incorrect"><span className="pd-dot bad"><XIcon size={12} stroke={3} /></span>{s.incorrect}</span>
              <span title="Unattempted (including not visited)">
                <span className="pd-dot blank"><Alert size={12} stroke={3} /></span>{s.unattempted + s.not_visited}
              </span>
            </div>
            <span className="pd-sub">{s.not_visited} never opened</span>
          </Card>

          <section className="pd-banner" aria-label="Predicted improvement">
            <h2>Predicted Improvement</h2>
            <div className="pd-banner-row">
              <div className="pd-cap">
                <p>Your current <b>SCORE</b></p>
                <small>Based on your test</small>
              </div>
              <div className="pd-rings">
                <span className="pd-spark" style={{ width: 4, height: 4, top: -4, background: "rgba(94,234,212,.8)" }} />
                <span className="pd-spark" style={{ width: 6, height: 6, top: "50%", background: "rgba(110,231,183,.7)" }} />
                <span className="pd-spark" style={{ width: 4, height: 4, bottom: 4, background: "rgba(103,232,249,.8)" }} />
                <div className="pd-ring now">{fmt(left.current_percent)}%</div>
                <div className="pd-ring then">{fmt(left.potential_percent)}%</div>
              </div>
              <div className="pd-cap">
                <p>Your potential <b>SCORE</b> with Strategy</p>
                <small>Marks you can recover</small>
              </div>
            </div>
            <p className="pd-split">
              <b>+{left.confirmed_marks}</b> confirmed · <b>+{left.estimated_marks}</b> estimated marks
            </p>
            <button type="button" className="pd-cta" onClick={onOpenStrategy}>Achieve</button>
            <button type="button" className="pd-iconbtn pd-plus-btn" onClick={() => onOpenCard("marks_left")}
              aria-label="Where the recoverable marks come from">
              <Plus size={16} stroke={2.75} />
            </button>
          </section>

          <Card cardKey="top_skill" className="pd-c-skill" label="Top skill" onOpen={onOpenCard}>
            <span className="pd-label">Your Top Skill Analysis</span>
            <span className="pd-skill">{data.top_chapter ? shortChapter(data.top_chapter.name) : "Not enough answers yet"}</span>
            {data.top_chapter ? (
              <span className="pd-sub">{data.top_chapter.correct}/{data.top_chapter.attempted} correct</span>
            ) : null}
          </Card>

          <Card cardKey="avg_time" className="pd-c-time" label="Average time spent" onOpen={onOpenCard}>
            <Hourglass className="pd-watermark" />
            <span className="pd-label">Average Time Spent</span>
            <span className="pd-big">{attemptedAvg === null ? "–" : (attemptedAvg / 60).toFixed(1)} mins</span>
            <span className="pd-sub">Per attempted question</span>
          </Card>

          <Card cardKey="positive_habits" className="pd-c-pos" label="Positive behaviours" onOpen={onOpenCard}>
            <span className="pd-label">Habit Score</span>
            <div className="pd-count"><b>{pos}</b><span>Positive</span></div>
            <span className="pd-sub" style={{ fontSize: 14, fontWeight: 700, color: "#fff" }}>{pos === 1 ? "behaviour" : "behaviours"}</span>
          </Card>

          <Card cardKey="negative_habits" className="pd-c-neg" label="Negative behaviours" onOpen={onOpenCard}>
            <span className="pd-label">Habit Score</span>
            <div className="pd-count"><b>{neg}</b><span>Negative</span></div>
            <span className="pd-sub" style={{ fontSize: 14, fontWeight: 700, color: "#fff" }}>{neg === 1 ? "behaviour" : "behaviours"}</span>
          </Card>

          <Card cardKey="test_chapters" className="pd-c-chap" label="Chapterwise analysis for this test" onOpen={onOpenCard}>
            <span className="pd-twoline">Chapterwise Analysis<br />For this Test</span>
          </Card>

          <Card cardKey="overall_mindmap" className="pd-c-map" label="Overall strong and weak chapters" onOpen={onOpenCard}>
            <span className="pd-twoline">Overall Strong/Weak<br />Chapters Analysis</span>
          </Card>
        </div>

        {data.data_notes.length ? (
          <div className="pd-notes">{data.data_notes.map((n) => <p key={n}>{n}</p>)}</div>
        ) : null}
      </div>
    </div>
  );
}
