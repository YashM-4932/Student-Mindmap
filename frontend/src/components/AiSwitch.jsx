import { useCallback, useEffect, useState } from "react";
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

/** Header pill: is the AI API working, plus a switch to turn AI use on or off. */
export default function AiSwitch() {
  const [status, setStatus] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  const load = useCallback(() => {
    api.aiStatus().then((s) => { setStatus(s); setError(null); }).catch((e) => setError(e));
  }, []);

  useEffect(() => {
    load();
    const t = setInterval(load, 60000); // the last AI call's result changes as the app works
    return () => clearInterval(t);
  }, [load]);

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
  const look = error ? { text: "AI status unknown", tone: "off" } : STATES[status.state] || STATES.off;
  const last = status?.last_call;
  const title = error
    ? `Could not read the AI status: ${error.message}`
    : [
      `${status.provider} · ${status.model}`,
      status.state === "off" ? "Switched off: reports and plans use the built-in rules, photos are not read." : "",
      last ? `Last AI call: ${last.task}, ${last.status}${last.at ? `, ${when(last.at)}` : ""}` : "No AI calls yet",
      last?.status === "error" && last.detail ? last.detail : "",
    ].filter(Boolean).join("\n");

  return (
    <div className={`ai-pill ${look.tone}`} title={title}>
      <span className="ai-dot" aria-hidden="true" />
      <span className="ai-text">{look.text}</span>
      {status ? (
        <button
          type="button" role="switch" aria-checked={status.enabled} aria-label="Use AI"
          className={`ai-toggle${status.enabled ? " on" : ""}`} onClick={toggle} disabled={busy}
        >
          <span />
        </button>
      ) : null}
    </div>
  );
}
