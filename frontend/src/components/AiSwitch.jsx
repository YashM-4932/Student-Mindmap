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

export const PROVIDER_LABELS = {
  gemini: "Google Gemini",
  groq: "Groq",
  anthropic: "Anthropic Claude",
  openai_compat: "Other OpenAI-compatible",
};
const PROVIDER_ORDER = ["gemini", "groq", "anthropic", "openai_compat"];

/** Short provider name for sentences ("… sent to Gemini (gemini-3.5-flash-lite)"). */
export function providerLabel(provider) {
  return { gemini: "Gemini", groq: "Groq", anthropic: "Anthropic", openai_compat: "an OpenAI-compatible provider" }[provider]
    || "the AI provider";
}

// Suggested models per provider; any other model name can be typed.
const MODEL_SUGGESTIONS = {
  gemini: [
    ["gemini-3.5-flash-lite", "default · best free daily limit"],
    ["gemini-3.8-flash", "hard pages · low daily limit"],
    ["gemini-4-hydrogen", "hard pages · low daily limit"],
    ["gemma-4-31b-it", "high volume · sometimes errors"],
    ["gemini-3.1-flash-lite", "overflow when the others are used up"],
  ],
  groq: [["qwen/qwen3.8-27b", "default"]],
  anthropic: [["claude-opus-5-5", "default"]],
  openai_compat: [],
};

/** Form to save an API key for one provider. The key is only sent to the server; it is never shown back. */
function KeyForm({ provider, info, onSaved }) {
  const [key, setKey] = useState("");
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState(null);

  useEffect(() => { setKey(""); setNote(null); }, [provider]);

  async function save(e) {
    e.preventDefault();
    if (!key.trim() || busy) return;
    setBusy(true);
    setNote(null);
    try {
      const s = await api.setAiKey(key.trim(), provider);
      setKey("");
      setNote({ ok: true, text: s.message || "Key saved" });
      onSaved(s);
    } catch (err) {
      setNote({ ok: false, text: err.message });
    } finally {
      setBusy(false);
    }
  }

  const name = PROVIDER_LABELS[provider];
  return (
    <form className="ai-key" onSubmit={save}>
      <label className="field">
        <span className="ai-key-label">
          {name} API key
          {info?.has_key ? <span className="ai-ok ai-saved">key saved</span> : <span className="faint">no key yet</span>}
        </span>
        <span className="ai-key-row">
          <input
            type={show ? "text" : "password"} value={key} onChange={(e) => setKey(e.target.value)}
            autoComplete="off" spellCheck={false} placeholder={info?.has_key ? "paste a new key to replace it" : "paste the key"}
          />
          <button type="button" className="secondary small-btn" onClick={() => setShow((v) => !v)} aria-pressed={show}>
            {show ? "Hide" : "Show"}
          </button>
        </span>
      </label>
      <button type="submit" disabled={busy || !key.trim()}>{busy ? "Checking the key…" : "Check and save key"}</button>
      <p className="faint">The key is checked with {name} first (no tokens used) and saved only if it works.</p>
      {note ? <p className={note.ok ? "ai-ok" : "ai-err"} role="status">{note.text}</p> : null}
    </form>
  );
}

/** Choose the provider and model (and a base URL for another OpenAI-compatible provider). */
function ProviderForm({ status, onSaved }) {
  const providers = status.providers || {};
  const [provider, setProvider] = useState(status.provider);
  const [model, setModel] = useState(providers[status.provider]?.model || "");
  const [baseUrl, setBaseUrl] = useState(status.base_url || "");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState(null);

  // Follow the server when the provider or model changes (saved here or elsewhere).
  useEffect(() => {
    setProvider(status.provider);
    setModel(status.model || "");
    setBaseUrl(status.base_url || "");
  }, [status.provider, status.model, status.base_url]);

  function pick(p) {
    setProvider(p);
    setModel(providers[p]?.model || MODEL_SUGGESTIONS[p]?.[0]?.[0] || "");
    setNote(null);
  }

  const current = provider === status.provider && model.trim() === status.model
    && (provider !== "openai_compat" || baseUrl.trim().replace(/\/+$/, "") === (status.base_url || ""));
  const hint = (MODEL_SUGGESTIONS[provider] || []).find(([id]) => id === model.trim())?.[1];

  async function use(e) {
    e.preventDefault();
    if (busy || !model.trim()) return;
    setBusy(true);
    setNote(null);
    try {
      const s = await api.setAiProvider(provider, model.trim(), provider === "openai_compat" ? baseUrl.trim() : undefined);
      setNote({ ok: true, text: s.message || "Saved" });
      onSaved(s);
    } catch (err) {
      setNote({ ok: false, text: err.message });
    } finally {
      setBusy(false);
    }
  }

  async function test() {
    setBusy(true);
    setNote(null);
    try {
      const s = await api.testAi();
      setNote({ ok: s.test_ok, text: s.test_ok ? `${PROVIDER_LABELS[s.provider]} key works` : s.message });
      onSaved(s);
    } catch (err) {
      setNote({ ok: false, text: err.message });
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <form className="ai-key" onSubmit={use}>
        <label className="field">
          Provider
          <select value={provider} onChange={(e) => pick(e.target.value)}>
            {PROVIDER_ORDER.map((p) => (
              <option key={p} value={p}>{PROVIDER_LABELS[p]}{providers[p]?.has_key ? "" : " (no key)"}</option>
            ))}
          </select>
        </label>
        <label className="field">
          Model
          <input
            list={`ai-models-${provider}`} value={model} onChange={(e) => setModel(e.target.value)}
            spellCheck={false} autoComplete="off" placeholder="choose or type a model name"
          />
          <datalist id={`ai-models-${provider}`}>
            {(MODEL_SUGGESTIONS[provider] || []).map(([id, h]) => <option key={id} value={id}>{h}</option>)}
          </datalist>
          <span className="faint">{hint || "Pick a suggestion or type any model name."}</span>
        </label>
        {provider === "openai_compat" ? (
          <label className="field">
            Base URL
            <input value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} spellCheck={false} placeholder="https://…/v1" />
          </label>
        ) : null}
        <span className="ai-actions">
          <button type="submit" disabled={busy || !model.trim() || current}>
            {current ? "In use" : busy ? "Saving…" : "Use this provider"}
          </button>
          {provider === status.provider && providers[provider]?.has_key ? (
            <button type="button" className="secondary" onClick={test} disabled={busy}>Test connection</button>
          ) : null}
        </span>
        {note ? <p className={note.ok ? "ai-ok" : "ai-err"} role="status">{note.text}</p> : null}
      </form>
      <KeyForm provider={provider} info={providers[provider]} onSaved={onSaved} />
    </>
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
                {PROVIDER_LABELS[status.provider] || status.provider} · {status.model}{status.key_hint ? ` · key ends ${status.key_hint}` : ""}
              </p>
              {status.state === "off" ? (
                <p className="muted">Switched off: reports and plans use the built-in rules, and rough-work photos are not read.</p>
              ) : null}
              <p className="faint">
                {last ? `Last AI call: ${last.task}, ${last.status}${last.at ? `, ${when(last.at)}` : ""}` : "No AI calls yet."}
              </p>
              {last?.status === "error" && last.detail ? <p className="faint ai-err">{last.detail}</p> : null}
              <ProviderForm status={status} onSaved={setStatus} />
            </>
          )}
        </div>
      ) : null}
    </div>
  );
}
