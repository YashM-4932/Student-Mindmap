import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../services/api.js";

const STATES = {
  ok: { text: "AI connected", tone: "ok" },
  down: { text: "AI down", tone: "bad" },
  off: { text: "AI off", tone: "off" },
  not_configured: { text: "AI not set up", tone: "off" },
};

const when = (iso) => {
  if (!iso) return "";
  const d = new Date(iso.endsWith("Z") || /[+-]\d\d:\d\d$/.test(iso) ? iso : `${iso}Z`);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
};

/** Form to replace the AI API key. The key is only sent to the server; it is never shown back. */
function KeyForm({ status, onSaved }) {
  const [key, setKey] = useState("");
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState(null);

  async function save(e) {
    e.preventDefault();
    if (!key.trim() || busy) return;
    setBusy(true);
    setNote(null);
    try {
      const s = await api.setAiKey(key.trim());
      setKey("");
      setNote({ ok: true, text: `${s.message || "Key saved"} (ends ${s.key_hint || "…"})` });
      onSaved(s);
    } catch (err) {
      setNote({ ok: false, text: err.message });
    } finally {
      setBusy(false);
    }
  }

  const provider = status.provider === "groq" ? "Groq" : "Anthropic";
  return (
    <form className="ai-key" onSubmit={save}>
      <label className="field">
        New {provider} API key
        <span className="ai-key-row">
          <input
            type={show ? "text" : "password"} value={key} onChange={(e) => setKey(e.target.value)}
            autoComplete="off" spellCheck={false} placeholder={status.key_hint ? `current key ends ${status.key_hint}` : "paste the key"}
          />
          <button type="button" className="secondary small-btn" onClick={() => setShow((v) => !v)} aria-pressed={show}>
            {show ? "Hide" : "Show"}
          </button>
        </span>
      </label>
      <button type="submit" disabled={busy || !key.trim()}>{busy ? "Checking the key…" : "Check and save"}</button>
      <p className="faint">The key is checked with {provider} first (no tokens used) and saved only if it works.</p>
      {note ? <p className={note.ok ? "ai-ok" : "ai-err"} role="status">{note.text}</p> : null}
    </form>
  );
}

/** Header pill: is the AI API working, a switch to turn AI use on or off, and a key form. */
export default function AiSwitch() {
  const [status, setStatus] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [open, setOpen] = useState(false);
  const box = useRef(null);

  const load = useCallback(() => {
    api.aiStatus().then((s) => { setStatus(s); setError(null); }).catch((e) => setError(e));
  }, []);

  useEffect(() => {
    load();
    const t = setInterval(load, 60000); // the last AI call's result changes as the app works
    return () => clearInterval(t);
  }, [load]);

  useEffect(() => {
    if (!open) return undefined;
    const away = (e) => { if (box.current && !box.current.contains(e.target)) setOpen(false); };
    const esc = (e) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", esc); };
  }, [open]);

  async function toggle() {
    if (!status || busy) return;
    setBusy(true);
    try {
      setStatus(await api.setAi(!status.enabled));
      setError(null);
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }

  if (!status && !error) return null;
  // A 404 means the server is older than this page: it has not been restarted since the update.
  const stale = error?.status === 404;
  const look = error
    ? { text: stale ? "Restart server" : "AI status unknown", tone: "off" }
    : STATES[status.state] || STATES.off;
  const last = status?.last_call;

  return (
    <div className="ai-wrap" ref={box}>
      <div className={`ai-pill ${look.tone}`}>
        <button type="button" className="ai-open" onClick={() => setOpen((o) => !o)} aria-expanded={open} aria-haspopup="dialog">
          <span className="ai-dot" aria-hidden="true" />
          <span className="ai-text">{look.text}</span>
        </button>
        {status ? (
          <button
            type="button" role="switch" aria-checked={status.enabled} aria-label="Use AI"
            className={`ai-toggle${status.enabled ? " on" : ""}`} onClick={toggle} disabled={busy}
          >
            <span />
          </button>
        ) : null}
      </div>
      {open ? (
        <div className="ai-pop" role="dialog" aria-label="AI settings">
          {error ? (
            <>
              <strong>{stale ? "The server needs a restart" : "Could not read the AI status"}</strong>
              <p className="muted">
                {stale
                  ? "The backend running now was started before the AI switch was added. Stop it and start it again, then reload this page."
                  : error.message}
              </p>
            </>
          ) : (
            <>
              <strong>{look.text}</strong>
              <p className="muted">
                {status.provider} · {status.model}{status.key_hint ? ` · key ends ${status.key_hint}` : ""}
              </p>
              {status.state === "off" ? (
                <p className="muted">Switched off: reports and plans use the built-in rules, and rough-work photos are not read.</p>
              ) : null}
              <p className="faint">
                {last ? `Last AI call: ${last.task}, ${last.status}${last.at ? `, ${when(last.at)}` : ""}` : "No AI calls yet."}
              </p>
              {last?.status === "error" && last.detail ? <p className="faint ai-err">{last.detail}</p> : null}
              <KeyForm status={status} onSaved={setStatus} />
            </>
          )}
        </div>
      ) : null}
    </div>
  );
}
