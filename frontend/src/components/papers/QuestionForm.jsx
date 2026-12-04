import { useEffect, useMemo, useState } from "react";
import MathPreview from "./MathPreview.jsx";

const LOW = 0.7;
const SOURCE_LABEL = { printed: "printed", bank: "bank", teacher: "teacher", extracted: "read by AI", rule: "rule", blueprint: "blueprint" };

function Badge({ meta }) {
  if (!meta || !meta.source) return null;
  const low = meta.source === "extracted" && (meta.confidence ?? 1) < LOW;
  return (
    <span className={`pi-badge ${meta.source}${low ? " low" : ""}`}
          title={meta.confidence !== undefined ? `confidence ${Math.round(meta.confidence * 100)}%` : undefined}>
      {SOURCE_LABEL[meta.source] || meta.source}{low ? " · check" : ""}
    </span>
  );
}

function initial(f) {
  return {
    question_text: f.question_text || "",
    options: { A: "", B: "", C: "", D: "", ...(f.options || {}) },
    correct_answer: f.correct_answer ?? "",
    numerical_tolerance: f.numerical_tolerance ?? 0,
    key_status: f.key_status || "normal",
    accepted_answers: (f.accepted_answers || []).join(", "),
    subtopic: f.subtopic || "",
    difficulty: f.difficulty || "",
    expected_time_seconds: f.expected_time_seconds ?? "",
  };
}

/** Editable draft of one question. Only changed fields are sent, so untouched AI values keep their source. */
export default function QuestionForm({ draft, taxonomy, busy, onSave }) {
  const f = draft.fields;
  const meta = draft.field_meta || {};
  const [v, setV] = useState(() => initial(f));
  useEffect(() => setV(initial(draft.fields)), [draft]);
  const isMcq = f.question_type === "mcq_single";

  const subtopics = useMemo(
    () => Object.entries(taxonomy || {}).filter(([, t]) => !f.subject || t.subject === f.subject),
    [taxonomy, f.subject],
  );

  function changes() {
    const base = initial(f);
    const out = {};
    if (v.question_text !== base.question_text) out.question_text = v.question_text;
    if (isMcq && JSON.stringify(v.options) !== JSON.stringify(base.options)) {
      out.options = Object.fromEntries(Object.entries(v.options).map(([k, x]) => [k, x || null]));
    }
    if (String(v.correct_answer) !== String(base.correct_answer)) out.correct_answer = String(v.correct_answer).trim() || null;
    if (Number(v.numerical_tolerance) !== Number(base.numerical_tolerance)) out.numerical_tolerance = Number(v.numerical_tolerance) || 0;
    if (v.key_status !== base.key_status) out.key_status = v.key_status;
    if (v.accepted_answers !== base.accepted_answers) {
      out.accepted_answers = v.accepted_answers.split(",").map((x) => x.trim()).filter(Boolean);
    }
    if (v.subtopic !== base.subtopic) out.subtopic = v.subtopic || null;
    if (v.difficulty !== base.difficulty) out.difficulty = v.difficulty || null;
    if (String(v.expected_time_seconds) !== String(base.expected_time_seconds)) {
      out.expected_time_seconds = v.expected_time_seconds === "" ? null : Number(v.expected_time_seconds);
    }
    return out;
  }

  function submit(approve) {
    onSave(changes(), approve);
  }

  useEffect(() => {
    function onKey(e) {
      if (e.target.closest("input, textarea, select")) return;
      if (e.key === "a" || e.key === "A") submit(true);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const set = (k) => (e) => setV({ ...v, [k]: e.target.value });
  const tax = taxonomy && v.subtopic ? taxonomy[v.subtopic] : null;

  return (
    <form className="pi-form" onSubmit={(e) => { e.preventDefault(); submit(false); }}>
      <div className="spread">
        <h2>{draft.question_id} <span className="faint">printed {meta._printed?.label ? `${meta._printed.label} ` : ""}no. {draft.printed_number || "?"} · section {draft.section_id || "none"} · {f.subject} · {isMcq ? "MCQ" : "numerical"}</span></h2>
        <span className={`pill ${draft.review_status === "approved" ? "correct" : "attention"}`}>{draft.review_status}</span>
      </div>

      {draft.issues.length > 0 && (
        <ul className="pi-issues">
          {draft.issues.map((i, n) => (
            <li key={n} className={i.severity}>{i.severity === "blocker" ? "Must fix: " : "Check: "}{i.message}</li>
          ))}
        </ul>
      )}

      <label>Question text <Badge meta={meta.question_text} />
        <textarea rows={5} value={v.question_text} onChange={set("question_text")} />
        <MathPreview text={v.question_text} />
      </label>
      {f.has_diagram && <p className="faint">Has a diagram: see the highlighted box on the page.</p>}

      {isMcq && (
        <fieldset className="pi-options">
          <legend>Options <Badge meta={meta.options} /></legend>
          {["A", "B", "C", "D"].map((k) => (
            <label key={k}>{k}
              <input value={v.options[k] || ""} onChange={(e) => setV({ ...v, options: { ...v.options, [k]: e.target.value } })} />
              {v.options[k] && /[$\\^_]/.test(v.options[k]) && <span />}
              <MathPreview text={v.options[k]} label={`${k} reads`} />
            </label>
          ))}
        </fieldset>
      )}

      <div className="form-grid">
        <label>Answer <Badge meta={meta.correct_answer} />
          <input value={v.correct_answer} onChange={set("correct_answer")} placeholder={isMcq ? "A–D" : "number"} />
        </label>
        {!isMcq && (
          <label>Tolerance ±
            <input type="number" step="any" min="0" value={v.numerical_tolerance} onChange={set("numerical_tolerance")} />
          </label>
        )}
        <label>Key status <Badge meta={meta.key_status} />
          <select value={v.key_status} onChange={set("key_status")}>
            <option value="normal">Normal</option>
            <option value="multiple_correct">More than one correct</option>
            <option value="bonus">Bonus (all get marks)</option>
            <option value="dropped">Dropped (not scored)</option>
          </select>
        </label>
        {v.key_status === "multiple_correct" && (
          <label>Also accepted
            <input value={v.accepted_answers} onChange={set("accepted_answers")} placeholder="C, D" />
          </label>
        )}
      </div>

      <div className="form-grid">
        <label>Subtopic <Badge meta={meta.subtopic} />
          <select value={v.subtopic} onChange={set("subtopic")}>
            <option value="">Choose…</option>
            {subtopics.map(([name, t]) => <option key={name} value={name}>{t.chapter} › {t.topic} › {name}</option>)}
          </select>
        </label>
        <label>Difficulty <Badge meta={meta.difficulty} />
          <select value={v.difficulty} onChange={set("difficulty")}>
            <option value="">Not set</option>
            <option value="easy">Easy</option>
            <option value="medium">Moderate</option>
            <option value="hard">Tough</option>
          </select>
        </label>
        <label>Expected time (s)
          <input type="number" min="1" value={v.expected_time_seconds} onChange={set("expected_time_seconds")} placeholder="default by difficulty" />
        </label>
      </div>
      {tax && <p className="faint">{tax.subject} › {tax.chapter} › {tax.topic}</p>}

      <div className="row">
        <button type="submit" className="button secondary" disabled={busy}>Save</button>
        <button type="button" className="button" disabled={busy} onClick={() => submit(true)}>Save and approve (A)</button>
      </div>
    </form>
  );
}
