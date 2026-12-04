import { Suspense, lazy, useEffect, useMemo, useState } from "react";
import { Link, NavLink, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { ErrorNote, Loading } from "./components/ui.jsx";
import {
  IconBell, IconChevron, IconClose, IconGrid, IconMenu, IconSearch, IconUpload,
} from "./components/icons.jsx";
import { useApi } from "./hooks/useApi.js";
import { api } from "./services/api.js";
import ReadingProgress from "./components/ReadingProgress.jsx";
import AiSwitch from "./components/AiSwitch.jsx";
import { StudentProvider, useStudent } from "./state/student.jsx";

// Pages load on first visit, so the charting and graph libraries are not in the first download.
const DashboardPage = lazy(() => import("./pages/DashboardPage.jsx"));
const UploadPage = lazy(() => import("./pages/UploadPage.jsx"));
const ReportPage = lazy(() => import("./pages/ReportPage.jsx"));
const ReportList = lazy(() => import("./pages/ReportPage.jsx").then((mod) => ({ default: mod.ReportList })));
const MindmapPage = lazy(() => import("./pages/MindmapPage.jsx"));
const StrategyPage = lazy(() => import("./pages/StrategyPage.jsx"));
const ProgressPage = lazy(() => import("./pages/ProgressPage.jsx"));
const PapersPage = lazy(() => import("./pages/PapersPage.jsx"));
const PaperImportPage = lazy(() => import("./pages/PaperImportPage.jsx"));
const PerformanceDashboardPage = lazy(() => import("./pages/PerformanceDashboardPage.jsx"));

// CoreSync is the working module: every existing page lives under it.
// Student pages first, then the teacher tools.
const CORE_PAGES = [
  { to: "/", label: "Dashboard", end: true },
  { to: "/overview", label: "Test overview" },
  { to: "/reports", label: "Reports" },
  { to: "/mindmap", label: "Mindmap" },
  { to: "/strategy", label: "Next test plan" },
  { to: "/progress", label: "Progress" },
  { to: "/papers", label: "Papers", teacher: true },
  { to: "/upload", label: "Upload", teacher: true },
];


function Sidebar({ open, onClose }) {
  const [coreOpen, setCoreOpen] = useState(true);
  return (
    <aside className={`sidebar${open ? " open" : ""}`} aria-label="Modules">
      <div className="side-brand">
        <Link to="/" className="brand" onClick={onClose}>brillianse.ai</Link>
        <span>Welcome, student!</span>
        <button type="button" className="icon-btn side-close" onClick={onClose} aria-label="Close menu"><IconClose /></button>
      </div>
      <nav className="side-nav">
        <div className="side-label">Modules</div>
        <button
          type="button"
          className="mod current"
          aria-expanded={coreOpen}
          onClick={() => setCoreOpen((o) => !o)}
        >
          <IconGrid /> <span>CoreSync</span>
          <IconChevron className={`chev${coreOpen ? " up" : ""}`} size={16} />
        </button>
        {coreOpen ? (
          <div className="sub-nav">
            {CORE_PAGES.map((n, i) => (
              <span key={n.to} style={{ display: "contents" }}>
                {n.teacher && !CORE_PAGES[i - 1]?.teacher ? <span className="sub-sep">Teacher</span> : null}
                <NavLink to={n.to} end={n.end} onClick={onClose} className={({ isActive }) => `sub${isActive ? " active" : ""}`}>
                  {n.label}
                </NavLink>
              </span>
            ))}
          </div>
        ) : null}
      </nav>
      <div className="side-cards">
        <div className="side-card upload-card">
          <IconUpload size={22} />
          <strong>Upload your test</strong>
          <span className="faint">Supported: JSON, CSV, rough-work JPG/PNG</span>
          <Link to="/upload" className="button green small" onClick={onClose}>Upload</Link>
        </div>
      </div>
    </aside>
  );
}

function StudentMenu() {
  const { students, current, select } = useStudent();
  const me = students.find((s) => s.student_id === current);
  const name = me?.display_name || current || "?";
  const initials = name.replace(/\(.*\)/, "").trim().split(/\s+/).map((w) => w[0]).slice(0, 2).join("").toUpperCase();
  return (
    <div className="student-menu">
      <span className="avatar" aria-hidden="true">{initials}</span>
      {students.length ? (
        <label className="student-switch">
          <span className="sr-only">Student</span>
          <select value={current} onChange={(e) => select(e.target.value)}>
            {students.map((s) => (
              <option key={s.student_id} value={s.student_id}>{s.display_name || s.student_id}</option>
            ))}
          </select>
          <IconChevron size={16} />
        </label>
      ) : null}
    </div>
  );
}

/** Quick jump: matches page names and the current student's tests. */
function SearchBox() {
  const { current } = useStudent();
  const navigate = useNavigate();
  const sittings = useApi(() => api.sittings(current), [current], { skip: !current });
  const [q, setQ] = useState("");
  const [focus, setFocus] = useState(false);
  const targets = useMemo(
    () => [
      ...CORE_PAGES.map((p) => ({ label: p.label, to: p.to, kind: "Page" })),
      ...(sittings.data || []).map((s) => ({ label: s.title || s.assessment_id, id: s.assessment_id, to: `/reports/${s.assessment_id}`, kind: "Test" })),
    ],
    [sittings.data],
  );
  // "mock 02", "MOCK_02" and "mock02" all find test MOCK_02, by its title or its id.
  const norm = (x) => String(x || "").toLowerCase().replace(/[\s_\-]+/g, "");
  const term = norm(q);
  const hits = term ? targets.filter((t) => norm(t.label).includes(term) || norm(t.id).includes(term)).slice(0, 6) : [];
  const go = (to) => { setQ(""); navigate(to); };
  return (
    <form className="search" role="search" onSubmit={(e) => { e.preventDefault(); if (hits[0]) go(hits[0].to); }}>
      <input
        type="search" placeholder="Search pages and tests" aria-label="Search pages and tests" value={q}
        onChange={(e) => setQ(e.target.value)} onFocus={() => setFocus(true)} onBlur={() => setTimeout(() => setFocus(false), 150)}
      />
      <IconSearch />
      {focus && term ? (
        <ul className="search-hits">
          {hits.length ? hits.map((h) => (
            <li key={h.kind + h.to}><button type="button" onClick={() => go(h.to)}>{h.label}<span className="faint">{h.kind}</span></button></li>
          )) : <li className="faint" style={{ padding: "8px 12px" }}>No matches</li>}
        </ul>
      ) : null}
    </form>
  );
}

function Shell() {
  const { error, students, current } = useStudent();
  const [menu, setMenu] = useState(false);
  const { pathname } = useLocation();
  useEffect(() => setMenu(false), [pathname]);
  const name = (students.find((s) => s.student_id === current)?.display_name || "").replace(/\s*\(.*\)/, "");
  return (
    <div className="app">
      <Sidebar open={menu} onClose={() => setMenu(false)} />
      {menu ? <div className="scrim" onClick={() => setMenu(false)} /> : null}
      <div className="main-col">
        <header className="topbar">
          <button type="button" className="icon-btn menu-btn" onClick={() => setMenu(true)} aria-label="Open menu"><IconMenu /></button>
          <span className="greet">Hi{name ? `, ${name}` : ""}</span>
          <SearchBox />
          <AiSwitch />
          <Link to="/progress" className="icon-btn bell" aria-label="Progress updates" title="Progress updates"><IconBell /></Link>
          <StudentMenu />
          {/* Long reading pages show how far down the page you are, along the bottom of this bar. */}
          {/^\/reports\/[^/]+$/.test(pathname) ? <ReadingProgress key={pathname} slim label="Report read" /> : null}
        </header>
        <main className="content">
          <ErrorNote error={error}>Could not load students.</ErrorNote>
          <Suspense fallback={<Loading what="Loading page" />}>
            <Routes>
              <Route path="/" element={<DashboardPage />} />
              <Route path="/upload" element={<UploadPage />} />
              <Route path="/reports" element={<ReportList />} />
              <Route path="/reports/:aid" element={<ReportPage />} />
              <Route path="/overview" element={<PerformanceDashboardPage />} />
              <Route path="/overview/:aid" element={<PerformanceDashboardPage />} />
              <Route path="/papers" element={<PapersPage />} />
              <Route path="/papers/:importId" element={<PaperImportPage />} />
              <Route path="/mindmap" element={<MindmapPage />} />
              <Route path="/strategy" element={<StrategyPage />} />
              <Route path="/progress" element={<ProgressPage />} />
              <Route path="*" element={<p className="muted">That page does not exist. Use the menu on the left.</p>} />
            </Routes>
          </Suspense>
        </main>
      </div>
    </div>
  );
}

export default function App() {
  return (
    <StudentProvider>
      <Shell />
    </StudentProvider>
  );
}
