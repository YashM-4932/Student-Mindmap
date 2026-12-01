/**
 * Exam-player event recorder (online tests).
 *
 * Drop this into the test-taking screen. It records what the analytics need — question views,
 * answer saves/clears, review marks, tab focus and idleness — with a monotonic clock, keeps a
 * copy in localStorage so a crash or refresh loses nothing, and posts batches to
 * POST /api/students/{sid}/sittings/{aid}/events. Retrying is safe: the server ignores
 * sequence numbers it already has.
 *
 *   const rec = createExamRecorder({ studentId, assessmentId });
 *   rec.start();
 *   rec.view("Q14");                       // whenever a question is shown
 *   rec.save("Q14", "B");                  // "Save & Next" with an answer
 *   rec.clear("Q14");                      // "Clear response"
 *   rec.markReview("Q14", true);
 *   await rec.submit();                    // on final submit (flushes everything)
 */
import { api } from "../services/api.js";

const IDLE_MS = 90_000; // no input for this long counts as away (calibrate on pilot data)
const FLUSH_EVERY_MS = 15_000;
const FLUSH_AT = 50; // events

export function createExamRecorder({ studentId, assessmentId, idleMs = IDLE_MS, send = api.postExamEvents }) {
  const storeKey = `sm_exam_events:${studentId}:${assessmentId}`;
  const stored = load();
  let seq = stored.seq;
  let pending = stored.pending; // events not yet acknowledged by the server
  let t0 = stored.t0; // wall-clock start, so a reload continues the same timeline
  let lastAnswer = stored.answers; // question_id -> answer, for previous_answer
  let idle = false;
  let idleTimer = null;
  let flushTimer = null;
  let flushing = null;
  let stopped = false;

  function load() {
    try {
      const raw = JSON.parse(localStorage.getItem(storeKey) || "null");
      if (raw) return raw;
    } catch {
      /* fall through */
    }
    return { seq: 0, pending: [], t0: null, answers: {} };
  }

  function persist() {
    try {
      localStorage.setItem(storeKey, JSON.stringify({ seq, pending, t0, answers: lastAnswer }));
    } catch {
      /* storage full or blocked: events still go to the server */
    }
  }

  const now = () => Math.max(0, Math.round(Date.now() - t0));

  function push(type, fields = {}) {
    if (stopped && type !== "exam_submit") return;
    pending.push({ seq: seq++, at_ms: now(), type, ...fields });
    persist();
    if (pending.length >= FLUSH_AT) flush();
  }

  async function flush() {
    if (flushing) return flushing;
    if (!pending.length) return null;
    const batch = pending.slice(0, 500);
    flushing = send(studentId, assessmentId, batch)
      .then(() => acknowledge(batch))
      .catch((err) => (err && err.status === 422 ? sendOneByOne(batch) : null))
      /* otherwise offline or server error: keep them and retry on the next flush */
      .finally(() => {
        flushing = null;
      });
    return flushing;
  }

  function acknowledge(events) {
    const done = new Set(events.map((e) => e.seq));
    pending = pending.filter((e) => !done.has(e.seq));
    persist();
  }

  // The server rejected the batch as invalid. One bad event must not block every later one
  // forever, so resend singly and drop only the events the server itself rejects.
  async function sendOneByOne(batch) {
    for (const e of batch) {
      try {
        // eslint-disable-next-line no-await-in-loop
        await send(studentId, assessmentId, [e]);
        acknowledge([e]);
      } catch (err) {
        if (!err || err.status !== 422) return; // offline again: retry the rest later
        console.warn("exam event rejected by the server and dropped", e, err.message);
        acknowledge([e]);
      }
    }
  }

  // ---- focus and idleness ------------------------------------------------------------
  const onVisibility = () => push(document.hidden ? "focus_lost" : "focus_gained");
  const onBlur = () => push("focus_lost");
  const onFocus = () => push("focus_gained");
  function onActivity() {
    if (idle) {
      idle = false;
      push("idle_end");
    }
    clearTimeout(idleTimer);
    idleTimer = setTimeout(() => {
      idle = true;
      push("idle_start");
    }, idleMs);
  }
  const ACTIVITY = ["mousemove", "mousedown", "keydown", "touchstart", "wheel"];

  return {
    start() {
      if (t0 === null) {
        t0 = Date.now();
        push("exam_start");
      }
      document.addEventListener("visibilitychange", onVisibility);
      window.addEventListener("blur", onBlur);
      window.addEventListener("focus", onFocus);
      ACTIVITY.forEach((e) => window.addEventListener(e, onActivity, { passive: true }));
      onActivity();
      flushTimer = setInterval(flush, FLUSH_EVERY_MS);
      flush(); // anything left over from before a reload
    },
    view(questionId) {
      push("question_view", { question_id: questionId });
    },
    save(questionId, answer) {
      const prev = lastAnswer[questionId] ?? null;
      if (answer === null || answer === undefined || answer === "") return this.clear(questionId);
      const value = String(answer);
      if (prev === value) return undefined;
      lastAnswer[questionId] = value;
      push("answer_save", { question_id: questionId, previous_answer: prev, new_answer: value });
      return undefined;
    },
    clear(questionId) {
      const prev = lastAnswer[questionId] ?? null;
      if (prev === null) return;
      lastAnswer[questionId] = null;
      push("answer_clear", { question_id: questionId, previous_answer: prev });
    },
    markReview(questionId, marked) {
      push(marked ? "mark_review" : "unmark_review", { question_id: questionId });
    },
    /** Final submit: records exam_submit, stops listening and sends everything. */
    async submit() {
      push("exam_submit");
      stopped = true;
      this.stop();
      for (let i = 0; i < 5 && pending.length; i += 1) {
        // eslint-disable-next-line no-await-in-loop
        await flush();
      }
      if (!pending.length) localStorage.removeItem(storeKey);
      return pending.length === 0;
    },
    stop() {
      clearTimeout(idleTimer);
      clearInterval(flushTimer);
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("blur", onBlur);
      window.removeEventListener("focus", onFocus);
      ACTIVITY.forEach((e) => window.removeEventListener(e, onActivity));
    },
    flush,
    pendingCount: () => pending.length,
  };
}
