// API client. In dev, Vite proxies /api to FastAPI (see vite.config.js).
const BASE = import.meta.env.VITE_API_BASE_URL ?? "/api";
const TOKEN_KEY = "sm_api_token";

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

export function getToken() {
  try {
    return localStorage.getItem(TOKEN_KEY) || "";
  } catch {
    return "";
  }
}

export function setToken(value) {
  try {
    if (value) localStorage.setItem(TOKEN_KEY, value);
    else localStorage.removeItem(TOKEN_KEY);
  } catch {
    /* storage unavailable: token lasts for this page only */
  }
}

/** Where a validation error points: FastAPI's `loc` path, or the CSV checker's row/column. */
function placeOf(d) {
  const loc = (d.loc || []).slice(1).join(".");
  if (loc) return loc;
  const parts = [];
  if (d.row != null) parts.push(`row ${d.row}`);
  if (d.column) parts.push(`column ${d.column}`);
  return parts.join(", ");
}

export function messageFrom(status, data) {
  const detail = data && data.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .slice(0, 5)
      .map((d) => {
        if (!d.msg) return JSON.stringify(d);
        const where = placeOf(d);
        return where ? `${where}: ${d.msg}` : d.msg;
      })
      .join("; ");
  }
  if (status === 401) return "Sign-in required: add the access token on the Upload page.";
  if (status === 503 || status === 502 || status === 504) return "The server is busy or restarting. Try again in a moment.";
  if (status >= 500) {
    return "Something went wrong on the server, so nothing was saved. Try again in a moment; if it keeps failing, restart the backend and check its log.";
  }
  return `Request failed (${status})`;
}

async function request(path, { method = "GET", json, form } = {}) {
  const headers = {};
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  let body;
  if (json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(json);
  } else if (form) {
    body = form;
  }
  let res;
  try {
    res = await fetch(`${BASE}${path}`, { method, headers, body });
  } catch {
    throw new ApiError(0, "Cannot reach the server. Check that the backend is running on port 8000.");
  }
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = text;
  }
  if (!res.ok) throw new ApiError(res.status, messageFrom(res.status, data));
  return data;
}

/** Binary GET (page images): carries the token, returns an object URL. Revoke it when done. */
export async function fetchObjectUrl(path) {
  const headers = {};
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  const res = await fetch(`${BASE}${path}`, { headers });
  if (!res.ok) throw new ApiError(res.status, `Could not load image (${res.status})`);
  return URL.createObjectURL(await res.blob());
}

const enc = encodeURIComponent;
const imp = (id) => `/paper-imports/${enc(id)}`;
const sit = (sid, aid) => `/students/${enc(sid)}/sittings/${enc(aid)}`;

export const api = {
  health: () => request("/health"),
  aiStatus: () => request("/ai"),
  setAi: (enabled) => request("/ai", { method: "PUT", json: { enabled } }),
  setAiKey: (apiKey, provider) => request("/ai/key", { method: "PUT", json: { api_key: apiKey, provider } }),
  setAiProvider: (provider, model, baseUrl) =>
    request("/ai/provider", { method: "PUT", json: { provider, model, base_url: baseUrl } }),
  testAi: () => request("/ai/test", { method: "POST" }),
  students: () => request("/students"),
  student: (sid) => request(`/students/${enc(sid)}`),
  createStudent: (body) => request("/students", { method: "POST", json: body }),
  recordConsent: (sid, body) => request(`/students/${enc(sid)}/consent`, { method: "POST", json: body }),
  deleteStudent: (sid) => request(`/students/${enc(sid)}`, { method: "DELETE" }),
  sittings: (sid) => request(`/students/${enc(sid)}/sittings`),
  sitting: (sid, aid) => request(sit(sid, aid)),
  uploadSitting: (payload) => request("/sittings", { method: "POST", json: payload }),
  uploadSittingCsv: (form) => request("/sittings/csv", { method: "POST", form }),
  uploadRoughWork: (sid, aid, form) => request(`${sit(sid, aid)}/rough-work`, { method: "POST", form }),
  roughWork: (sid, aid) => request(`${sit(sid, aid)}/rough-work`),
  process: (sid, aid) => request(`${sit(sid, aid)}/process`, { method: "POST" }),
  report: (sid, aid) => request(`${sit(sid, aid)}/report`),
  // An existing report is returned as is; regenerate=true asks for a new one (a new AI call).
  generateFeedback: (sid, aid, regenerate = false) =>
    request(`${sit(sid, aid)}/feedback${regenerate ? "?regenerate=true" : ""}`, { method: "POST" }),
  profile: (sid) => request(`/students/${enc(sid)}/profile`),
  mindmap: (sid) => request(`/students/${enc(sid)}/mindmap`),
  progress: (sid) => request(`/students/${enc(sid)}/progress`),
  strategies: (sid) => request(`/students/${enc(sid)}/strategies`),
  createStrategy: (sid, body) => request(`/students/${enc(sid)}/strategy`, { method: "POST", json: body }),
  // Student dashboard (dashboard-update)
  dashboard: (sid, aid) => request(`${sit(sid, aid)}/dashboard`),
  postExamEvents: (sid, aid, events) => request(`${sit(sid, aid)}/events`, { method: "POST", json: { events } }),
  examEventAttempts: (sid, aid) => request(`${sit(sid, aid)}/events/attempts`),
  // Paper import (paper-import-update)
  paperImports: () => request("/paper-imports"),
  paperImport: (id) => request(imp(id)),
  createPaperImport: (body) => request("/paper-imports", { method: "POST", json: body }),
  paperDeletion: (id) => request(`${imp(id)}/deletion`),
  deletePaperImport: (id) => request(imp(id), { method: "DELETE" }),
  uploadPaperDocuments: (id, form) => request(`${imp(id)}/documents`, { method: "POST", form }),
  deletePaperDocument: (id, docId) => request(`${imp(id)}/documents/${enc(docId)}`, { method: "DELETE" }),
  extractPaper: (id, body = {}) => request(`${imp(id)}/extract`, { method: "POST", json: body }),
  setPaperBlueprint: (id, blueprintId) => request(`${imp(id)}/blueprint`, { method: "PUT", json: { blueprint_id: blueprintId } }),
  paperDrafts: (id) => request(`${imp(id)}/questions`),
  patchPaperDraft: (id, qid, body) => request(`${imp(id)}/questions/${enc(qid)}`, { method: "PATCH", json: body }),
  bulkPaperDrafts: (id, body) => request(`${imp(id)}/questions/bulk`, { method: "POST", json: body }),
  approveCleanDrafts: (id) => request(`${imp(id)}/approve-clean`, { method: "POST", json: {} }),
  paperKey: (id) => request(`${imp(id)}/key`),
  setPaperMarking: (id, body) => request(`${imp(id)}/marking`, { method: "PUT", json: body }),
  clearPaperMarking: (id) => request(`${imp(id)}/marking`, { method: "DELETE" }),
  rematchPaper: (id) => request(`${imp(id)}/rematch`, { method: "POST" }),
  approvePaperKey: (id, body = {}) => request(`${imp(id)}/approve-key`, { method: "POST", json: body }),
  publishPaper: (id, body = {}) => request(`${imp(id)}/publish`, { method: "POST", json: body }),
  paperTaxonomy: () => request("/paper-imports/taxonomy"),
  pageImagePath: (id, pageId) => `${imp(id)}/pages/${enc(pageId)}/image`,
  uploadResponsesCsv: (aid, form) => request(`/assessments/${enc(aid)}/responses/csv`, { method: "POST", form }),
  usage: (sid) => request(`/usage${sid ? `?student_id=${enc(sid)}` : ""}`),
};

export const getHealth = api.health;
