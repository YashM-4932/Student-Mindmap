import { useEffect, useRef, useState } from "react";
import { Bar, BarChart, CartesianGrid, LabelList, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { DIAGNOSIS, Fold, PATTERNS, SUBJECT_COLORS, mmss, pct } from "../ui.jsx";
import { getToken } from "../../services/api.js";
import { XIcon } from "./icons.jsx";

const SERIES = { correct: "#2fd08a", incorrect: "#ff5a52", blank: "#6f7889" };
const TITLES = {
  score: "Score breakdown",
  questionwise: "Question by question",
  marks_left: "Where your marks went",
  top_skill: "Chapters in this test",
  test_chapters: "Chapters in this test",
  avg_time: "Time and pacing",
  positive_habits: "What you did well",
  negative_habits: "Habits that cost you",
};
// Matrix order: outcome rows, time columns. Tone is for the cell tint only; the label carries meaning.
const MATRIX = [
  ["perfect", "good"], ["slow_correct", "warn"], ["not_visited", ""], ["skipped", ""],
  ["wasted", "bad"], ["incorrect", "bad"], ["overtimed", "bad"], ["confused", "warn"],
];
const DIFFICULTY = { easy: "Easy", medium: "Moderate", hard: "Tough" };

const accText = (row) => (row.attempted ? `${pct(row.accuracy)} (${row.correct}/${row.attempted})` : "no attempts");

/** "80% (8/10)" bars; faded when the sample is small, so 1/1 never looks like mastery. */
function AccuracyBars({ rows, nameOf = (r) => r.name, highlight }) {
  return (
    <div className="pd-bars">
      {rows.map((r) => (
        <div className={`row${r.small_sample ? " small" : ""}`} key={r.name}
          title={r.small_sample ? "Few attempts: treat this accuracy with care" : undefined}>
          <span className="name">{highlight === r.name ? "★ " : ""}{nameOf(r)}</span>
          <span className="track"><span className="fill" style={{ width: `${Math.round((r.accuracy || 0) * 100)}%`, background: SERIES.correct }} /></span>
          <span className="val">{accText(r)}</span>
        </div>
      ))}
    </div>
  );
}

function QPill({ id, onQuestion }) {
  return <button type="button" className="pd-pill" onClick={() => onQuestion(id)}>{id}</button>;
}

function RoughWorkModal({ url, onClose }) {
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
  return (
    <div className="pd-modal" role="dialog" aria-modal="true" aria-label="Rough work" onClick={onClose}>
      {failed ? <p>The rough-work image could not be loaded.</p> : src ? <img src={src} alt="Rough work" /> : <p>Loading…</p>}
    </div>
  );
}

// ----------------------------------------------------------------------------- sections

function ScoreSection({ d }) {
  return (
    <>
      <div className="pd-panel">
        <h3 style={{ marginTop: 0 }}>By subject</h3>
        <table>
          <thead><tr><th>Subject</th><th className="num">Marks</th><th className="num">Accuracy</th><th className="num">Unanswered</th></tr></thead>
          <tbody>
            {d.subjects.map((r) => (
              <tr key={r.name}>
                <td>{r.name}</td>
                <td className="num">{r.marks}</td>
                <td className="num">{accText(r)}</td>
                <td className="num">{r.unattempted + r.not_visited}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="pd-panel">
        <h3 style={{ marginTop: 0 }}>By difficulty</h3>
        <AccuracyBars rows={d.difficulty} nameOf={(r) => DIFFICULTY[r.name] || r.name} />
        <p className="faint" style={{ marginTop: 6 }}>
          Accuracy = correct / attempted. Faded rows have fewer than {d.thresholds.min_sample} attempts.
          Difficulty labels come from the question bank.
        </p>
      </div>
    </>
  );
}

function QuestionwiseSection({ d, focus, onQuestion }) {
  const [cat, setCat] = useState(null);
  const [img, setImg] = useState(null);
  const focusRef = useRef(null);
  useEffect(() => {
    if (focus && focusRef.current) focusRef.current.scrollIntoView({ block: "center" });
  }, [focus]);
  const shown = d.questions.filter((q) => !cat || q.category === cat);
  return (
    <>
      <div className="pd-matrix" role="group" aria-label="Filter by category">
        {MATRIX.map(([key, tone]) => {
          const c = d.categories[key];
          return (
            <button type="button" key={key} className={`pd-cell ${tone}`} aria-pressed={cat === key}
              onClick={() => setCat(cat === key ? null : key)}>
              <b>{c.count}</b><span>{c.label}</span>
            </button>
          );
        })}
      </div>
      <p className="faint" style={{ margin: "8px 0" }}>
        Fast = under {Math.round(d.thresholds.fast_ratio.medium * 100)}% of the allotted time (Moderate); overtime = over
        the allotted time. Tap a box to filter.
      </p>
      <div className="pd-panel" style={{ padding: "4px 8px" }}>
        <table>
          <thead><tr><th>Q</th><th>Topic</th><th className="num">Time / allotted</th><th>Result</th></tr></thead>
          <tbody>
            {shown.map((q) => {
              const dg = q.diagnosis && q.diagnosis.label !== "correct_efficient" ? q.diagnosis : null;
              const pages = d.rough_work[q.question_id] || [];
              return (
                <tr key={q.question_id} ref={focus === q.question_id ? focusRef : null}
                  style={focus === q.question_id ? { background: "rgba(47, 208, 138, 0.12)" } : undefined}>
                  <td>{q.question_id}</td>
                  <td>
                    {q.subtopic}
                    <div className="faint">{q.subject}, {DIFFICULTY[q.difficulty]}</div>
                    {q.initial_answer && q.initial_answer !== q.student_answer ? (
                      <div className="faint">changed {q.initial_answer} → {q.student_answer ?? "blank"}</div>
                    ) : null}
                  </td>
                  <td className="num">{mmss(q.spent_seconds)} / {mmss(q.allotted_seconds)}</td>
                  <td>
                    <span className="pd-pill static">{d.categories[q.category].label}</span>
                    {dg ? (
                      <span className="pd-pill static gold" title={`${dg.rationale} (${pct(dg.confidence)} confidence)`}>
                        {DIAGNOSIS[dg.label]?.label || dg.label}{dg.confidence < 0.6 ? "?" : ""}
                      </span>
                    ) : null}
                    {pages.length ? (
                      <button type="button" className="pd-pill" onClick={() => setImg(pages[0])}>rough work</button>
                    ) : null}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="faint" style={{ marginTop: 6 }}>
        Gold labels come from the AI reading of your rough work, checked by rules. A “?” means low confidence.
      </p>
      {img ? <RoughWorkModal url={img} onClose={() => setImg(null)} /> : null}
    </>
  );
}

function MarksLeftSection({ d, onQuestion }) {
  const left = d.marks_left;
  const sum = d.summary;
  return (
    <>
      <div className="pd-panel">
        <h3 style={{ marginTop: 0 }}>1. Where did I lose marks?</h3>
        {sum.where_lost.length ? (
          <table>
            <tbody>
              {sum.where_lost.map((c) => (
                <tr key={c.cause}>
                  <td>{c.label}<div>{c.question_ids.map((q) => <QPill key={q} id={q} onQuestion={onQuestion} />)}</div></td>
                  <td className="num"><b>{c.marks}</b> marks</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : <p>No incorrect answers in this test.</p>}
        <p className="faint" style={{ marginTop: 6 }}>Marks below full credit on each wrong answer. Each question counted once.</p>
      </div>
      <div className="pd-panel">
        <h3 style={{ marginTop: 0 }}>2. What exam-taking habit hurt me?</h3>
        <p>{sum.habit_that_hurt || "Nothing stood out in this test."}</p>
        <h3>3. What should I change next time?</h3>
        <p style={{ color: "var(--ink)" }}>{sum.change_next_time || "Keep the same approach and check the question list for single mistakes."}</p>
      </div>
      <div className="pd-panel">
        <h3 style={{ marginTop: 0 }}>Recoverable marks</h3>
        {sum.headline ? <p>{sum.headline}</p> : <p>No recoverable marks were identified.</p>}
        <table style={{ marginTop: 8 }}>
          <tbody>
            {left.confirmed.map((x) => (
              <tr key={x.question_id}>
                <td><QPill id={x.question_id} onQuestion={onQuestion} /> <span className="pd-tag exact">exact</span><div className="faint">{x.basis}</div></td>
                <td className="num">+{x.marks}</td>
              </tr>
            ))}
            {left.estimated.map((x) => (
              <tr key={x.question_id}>
                <td><QPill id={x.question_id} onQuestion={onQuestion} /> <span className="pd-tag est">estimated</span><div className="faint">{x.basis}</div></td>
                <td className="num">+{x.marks}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="faint" style={{ marginTop: 6 }}>{left.basis}</p>
      </div>
    </>
  );
}

function ChaptersSection({ d }) {
  const rows = [...d.chapters].sort((a, b) => (b.accuracy ?? -1) - (a.accuracy ?? -1) || b.attempted - a.attempted);
  return (
    <div className="pd-panel">
      <AccuracyBars rows={rows} nameOf={(r) => r.name.split("/").pop()} highlight={d.top_chapter?.name} />
      <p className="faint" style={{ marginTop: 6 }}>
        ★ marks your top chapter: the highest accuracy among chapters with at least 3 attempts.
      </p>
    </div>
  );
}

function CurveTooltip({ active, payload }) {
  if (!active || !payload?.length) return null;
  const s = payload[0].payload;
  return (
    <div className="pd-tooltip">
      <strong>Minutes {s.start_minute}–{s.end_minute}</strong>
      <div>{s.correct} correct, {s.incorrect} incorrect</div>
      <div>Accuracy {pct(s.accuracy)}{s.small_sample ? " (few answers)" : ""}</div>
      <div>Net marks {s.net_marks}</div>
    </div>
  );
}

function TimeSection({ d, onQuestion }) {
  const t = d.time;
  const curve = d.curve.intervals.map((s) => ({ ...s, label: `${s.start_minute}–${s.end_minute}`, accLabel: s.answered ? pct(s.accuracy) : "" }));
  const fl = d.first_look;
  const mv = d.subject_movement;
  const subjColor = SUBJECT_COLORS;
  const totalSeg = mv.segments.reduce((n, s) => n + (s.active_seconds ?? s.questions), 0) || 1;
  return (
    <>
      <div className="pd-panel">
        <table>
          <tbody>
            <tr><td>Average per attempted question</td><td className="num">{mmss(t.avg_seconds_per_attempted)}</td></tr>
            <tr><td>Total time on questions you got right</td><td className="num">{mmss(t.on_correct_seconds)}</td></tr>
            <tr><td>Total time on questions you got wrong</td><td className="num">{mmss(t.on_incorrect_seconds)}</td></tr>
            <tr><td>Total time on questions you left blank</td><td className="num">{mmss(t.on_unanswered_seconds)}</td></tr>
            {t.total_active_seconds != null ? (
              <tr><td>Total time on all questions</td><td className="num">{mmss(t.total_active_seconds)}</td></tr>
            ) : null}
          </tbody>
        </table>
      </div>

      <h3>Every {d.curve.interval_minutes} minutes</h3>
      <div className="pd-legend">
        <span><i style={{ background: SERIES.correct }} />Correct</span>
        <span><i style={{ background: SERIES.incorrect }} />Incorrect</span>
        <span>Accuracy above each bar</span>
      </div>
      <div style={{ height: 210 }}>
        <ResponsiveContainer>
          <BarChart data={curve} margin={{ top: 18, right: 4, left: -18, bottom: 0 }}>
            <CartesianGrid stroke="#232937" vertical={false} />
            <XAxis dataKey="label" tick={{ fill: "#a3abb9", fontSize: 11 }} axisLine={false} tickLine={false} />
            <YAxis allowDecimals={false} tick={{ fill: "#a3abb9", fontSize: 11 }} axisLine={false} tickLine={false} />
            <Tooltip content={<CurveTooltip />} cursor={{ fill: "rgba(255,255,255,.04)" }} />
            <Bar dataKey="correct" stackId="a" fill={SERIES.correct} stroke="#0f131b" strokeWidth={1} isAnimationActive={false} />
            <Bar dataKey="incorrect" stackId="a" fill={SERIES.incorrect} stroke="#0f131b" strokeWidth={1} radius={[4, 4, 0, 0]} isAnimationActive={false}>
              <LabelList dataKey="accLabel" position="top" fill="#eef1f6" fontSize={11} />
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </div>
      <p className="faint">{d.curve.basis}{d.curve.answers_without_timestamp ? ` ${d.curve.answers_without_timestamp} answers had no save time and are not shown.` : ""}</p>
      {d.curve.note ? <p style={{ marginTop: 6 }}>{d.curve.note.text}</p> : null}

      <h3>Time sinks</h3>
      {t.stuck.length ? (
        <div className="pd-panel" style={{ padding: "4px 8px" }}>
          <table>
            <thead><tr><th>Q</th><th>Chapter</th><th className="num">Spent / allotted</th><th>Result</th></tr></thead>
            <tbody>
              {t.stuck.map((q) => (
                <tr key={q.question_id}>
                  <td><QPill id={q.question_id} onQuestion={onQuestion} /></td>
                  <td>{q.chapter}<div className="faint">{DIFFICULTY[q.difficulty]}, opened {q.visits}×</div></td>
                  <td className="num">{mmss(q.spent_seconds)} / {mmss(q.allotted_seconds)}</td>
                  <td>{q.outcome === "unattempted" ? "left blank" : "incorrect"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <p>No question went over time without being solved.</p>}

      <Fold title="First look" summary={fl.complete ? `all opened by ${mmss(fl.completed_at_seconds)}` : `opened ${fl.viewed} of ${fl.questions}`}>
      <div className="pd-panel">
        <p>
          {fl.complete
            ? `You had opened all ${fl.questions} questions by ${mmss(fl.completed_at_seconds)}.`
            : `First look incomplete: you opened ${fl.viewed} of ${fl.questions} questions.`}
          {fl.attempted ? ` First-look accuracy ${pct(fl.accuracy)} (${fl.correct}/${fl.attempted}).` : ""}
        </p>
        <p className="faint" style={{ marginTop: 4 }}>{fl.basis}</p>
      </div>
      </Fold>

      <Fold title="Subject movement" summary={`${mv.total_switches} switch${mv.total_switches === 1 ? "" : "es"}`}>
      <div className="pd-panel">
        <div className="pd-timeline" aria-hidden="true">
          {mv.segments.map((s, i) => (
            <span key={i} title={`${s.subject}: ${s.questions} question${s.questions === 1 ? "" : "s"}`}
              style={{ flex: (s.active_seconds ?? s.questions) / totalSeg, background: subjColor[s.subject] }} />
          ))}
        </div>
        <div className="pd-legend">
          {Object.entries(subjColor).map(([k, c]) => <span key={k}><i style={{ background: c }} />{k}</span>)}
        </div>
        <p>
          {mv.total_switches} subject switch{mv.total_switches === 1 ? "" : "es"}
          {mv.rapid_switches !== null ? `, ${mv.rapid_switches} within ${Math.round(d.thresholds.rapid_switch_seconds / 60)} minutes of returning to an unanswered question` : ""}.
          {" "}Switching is not wrong in itself; quick exits after returning are worth a look.
        </p>
        {mv.note ? <p className="faint" style={{ marginTop: 4 }}>{mv.note}</p> : null}
      </div>
      </Fold>
    </>
  );
}

function HabitsSection({ items, recurring, onQuestion, positive }) {
  return (
    <>
      {items.length ? items.map((h) => (
        <div className="pd-habit" key={h.id}>
          <strong>{h.title}</strong>
          <p>{h.detail}</p>
          {h.action ? <p className="action">{h.action}</p> : null}
          <div>{h.question_ids.map((q) => <QPill key={q} id={q} onQuestion={onQuestion} />)}</div>
        </div>
      )) : <p>{positive ? "Nothing stood out in this test yet." : "No costly habits showed up in this test."}</p>}
      {!positive && recurring?.length ? (
        <>
          <h3>Seen across your tests</h3>
          {recurring.map((i) => (
            <div className="pd-habit" key={i.id}>
              <strong>{PATTERNS[i.pattern_id] || i.pattern_id}</strong>
              <p>{i.summary}</p>
              <div>
                {i.evidence_refs.slice(0, 8).map((r) => (
                  <span key={`${r.assessment_id}-${r.question_id}`} className="pd-pill static">{r.assessment_id} {r.question_id}</span>
                ))}
              </div>
            </div>
          ))}
        </>
      ) : null}
    </>
  );
}

// ----------------------------------------------------------------------------- drawer

export default function DrillDrawer({ data, card, focus, onClose, onQuestion }) {
  const closeRef = useRef(null);
  useEffect(() => {
    const onKey = (e) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    closeRef.current?.focus();
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  let body = null;
  if (card === "score") body = <ScoreSection d={data} />;
  else if (card === "questionwise") body = <QuestionwiseSection d={data} focus={focus} onQuestion={onQuestion} />;
  else if (card === "marks_left") body = <MarksLeftSection d={data} onQuestion={onQuestion} />;
  else if (card === "top_skill" || card === "test_chapters") body = <ChaptersSection d={data} />;
  else if (card === "avg_time") body = <TimeSection d={data} onQuestion={onQuestion} />;
  else if (card === "positive_habits") body = <HabitsSection positive items={data.habits.positive} onQuestion={onQuestion} />;
  else if (card === "negative_habits") {
    body = <HabitsSection items={data.habits.negative} recurring={data.recurring_patterns} onQuestion={onQuestion} />;
  }

  return (
    <>
      <div className="pd-scrim" onClick={onClose} />
      <aside className="pd-drawer" role="dialog" aria-modal="true" aria-label={TITLES[card] || "Details"}>
        <div className="pd-drawer-head">
          <h2>{TITLES[card] || "Details"}</h2>
          <button type="button" ref={closeRef} className="pd-iconbtn" onClick={onClose} aria-label="Close">
            <XIcon size={20} />
          </button>
        </div>
        {body}
      </aside>
    </>
  );
}
