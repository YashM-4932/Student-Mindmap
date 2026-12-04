import { Link } from "react-router-dom";

export const SUBJECT_COLORS = { Mathematics: "#3b82f6", Physics: "#a78bfa", Chemistry: "#f5b83d" };

export const DIAGNOSIS = {
  correct_efficient: { label: "Correct", tone: "correct" },
  method_inefficiency: { label: "Correct but slow", tone: "attention" },
  conceptual_gap: { label: "Concept gap", tone: "wrong" },
  computational_slip: { label: "Calculation slip", tone: "wrong" },
  submission_error: { label: "Submitted the wrong answer", tone: "wrong" },
  approach_thrashing: { label: "Kept restarting", tone: "attention" },
  // Amber, not red: a risky guess can also be a lucky correct answer.
  risky_guess: { label: "Risky guess", tone: "attention" },
  insufficient_evidence: { label: "Wrong, cause unclear", tone: "wrong" },
  skipped: { label: "Left blank", tone: "" },
  // feedback-only finding types
  time_management: { label: "Time management", tone: "attention" },
  positive_pattern: { label: "What went well", tone: "correct" },
};

export const PATTERNS = {
  overinvestment: "Over-investing time",
  premature_skipping: "Skipping too soon",
  repeated_revisiting: "Revisiting repeatedly",
  negative_review: "Changing right answers",
  fatigue: "Late-paper fatigue",
  subject_switching: "Jumping between subjects",
  conceptual_gap: "Recurring concept gap",
  method_inefficiency: "Slow methods",
  computational_slips: "Calculation slips",
  submission_errors: "Submission mistakes",
  risky_guessing: "Risky guessing",
};

// One wording for difficulty everywhere (stored as easy / medium / hard).
export const DIFFICULTY_LABEL = { easy: "Easy", medium: "Moderate", hard: "Tough" };
export const difficultyLabel = (d) => DIFFICULTY_LABEL[d] || d || "–";

export const pct = (x, digits = 0) => (x === null || x === undefined ? "–" : `${(x * 100).toFixed(digits)}%`);
export const mmss = (s) => {
  if (s === null || s === undefined) return "–";
  const sec = Math.round(s);
  return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;
};
export const fmtDate = (iso) =>
  iso ? new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : "–";

export function masteryColor(m) {
  if (m === null || m === undefined) return "#3a4150";
  if (m < 0.45) return "#ff5a52";
  if (m < 0.65) return "#f5b83d";
  return "#2fd08a";
}

export function Loading({ what = "Loading" }) {
  return <p className="muted" role="status">{what}…</p>;
}

export function ErrorNote({ error, children }) {
  if (!error) return null;
  return (
    <div className="note error" role="alert">
      {children ? <strong>{children} </strong> : null}
      {error.message || String(error)}
    </div>
  );
}

/** A link to a test this student does not have (typed or old URL): say so, with a way back. */
export const isMissingTest = (error) => error?.status === 404 && /no sitting/i.test(error.message || "");

export function MissingTest({ id }) {
  return (
    <Empty title="Test not found" action={<Link className="button" to="/reports">See all your tests</Link>}>
      There is no test called {id} for this student. The link may be mistyped, or the test belongs to another student.
    </Empty>
  );
}

export function Empty({ title, children, action }) {
  return (
    <div className="panel empty">
      <h2>{title}</h2>
      <p>{children}</p>
      {action}
    </div>
  );
}

export function NeedStudent() {
  return (
    <Empty title="Pick a student first" action={<Link className="button" to="/upload">Add a student</Link>}>
      Choose a student in the top bar, or add one and upload their first test.
    </Empty>
  );
}

/**
 * Collapsible block: the title and a one-line summary stay visible, details open on click.
 * panel: render as a full panel (section level); otherwise a compact row inside a panel.
 */
export function Fold({ title, summary, open = false, panel = false, className = "", children }) {
  return (
    <details className={`fold${panel ? " panel" : " fold-row"} ${className}`} open={open || undefined}>
      <summary>
        <span className="fold-title">{title}</span>
        {summary ? <span className="fold-sum">{summary}</span> : null}
      </summary>
      <div className="fold-body">{children}</div>
    </details>
  );
}

export function MasteryBar({ value }) {
  return (
    <div className="mbar" aria-label={`mastery ${pct(value)}`}>
      <span style={{ width: `${Math.round((value || 0) * 100)}%`, background: masteryColor(value) }} />
    </div>
  );
}

export function DiagnosisPill({ diagnosis }) {
  const d = DIAGNOSIS[diagnosis] || { label: diagnosis, tone: "" };
  return <span className={`pill ${d.tone}`}>{d.label}</span>;
}

/** Outcome class of one question for the answer sheet. */
export function bubbleClass(attempt, diagnosis) {
  if (!attempt.visits) return "unseen";
  if (attempt.student_answer === null || attempt.student_answer === undefined) return "blank";
  if (attempt.is_correct) return diagnosis === "method_inefficiency" ? "slow" : "correct";
  return "wrong";
}

const OUTCOME_TEXT = { correct: "correct", slow: "correct but slow", wrong: "wrong", blank: "left blank", unseen: "never opened" };

/**
 * The answer sheet: one bubble per question, grouped by section as on the OMR sheet.
 * items: [{question, attempt}] from the sitting detail; diagnoses: {question_id: diagnosis}.
 */
export function AnswerSheet({ sections, items, diagnoses = {}, mini = false, selected, onSelect }) {
  const bySection = {};
  for (const it of items) (bySection[it.question.section_id] ||= []).push(it);
  return (
    <div className={`sheet${mini ? " mini" : ""}`}>
      {sections.map((s) => (
        <div className="sheet-section" key={s.section_id}>
          <div className="label">
            {s.subject} {s.question_type === "numerical" ? "num." : "MCQ"}
          </div>
          <div className="bubbles">
            {(bySection[s.section_id] || []).map((it) => {
              const q = it.question.question_id;
              const cls = bubbleClass(it.attempt, diagnoses[q]);
              const title = `${q}: ${it.question.subtopic}, ${OUTCOME_TEXT[cls]}, ${mmss(it.attempt.time_spent_seconds)}`;
              return mini ? (
                <span key={q} className={`bubble ${cls}`} title={title} />
              ) : (
                <button
                  key={q}
                  type="button"
                  className={`bubble ${cls}${selected === q ? " selected" : ""}`}
                  title={title}
                  aria-label={title}
                  onClick={() => onSelect && onSelect(q)}
                />
              );
            })}
          </div>
        </div>
      ))}
    </div>
  );
}

export function SheetLegend() {
  return (
    <div className="legend">
      <span><span className="bubble correct" />Correct</span>
      <span><span className="bubble slow" />Correct but slow</span>
      <span><span className="bubble wrong" />Wrong</span>
      <span><span className="bubble blank" />Left blank</span>
      <span><span className="bubble unseen" />Never opened</span>
    </div>
  );
}
