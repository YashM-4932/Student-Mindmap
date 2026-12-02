import { Suspense, lazy } from "react";
import { NavLink, Route, Routes } from "react-router-dom";
import { ErrorNote, Loading } from "./components/ui.jsx";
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

const NAV = [
  { to: "/", label: "Dashboard", end: true },
  { to: "/overview", label: "Test overview" },
  { to: "/reports", label: "Reports" },
  { to: "/mindmap", label: "Mindmap" },
  { to: "/strategy", label: "Next test plan" },
  { to: "/progress", label: "Progress" },
  { to: "/papers", label: "Papers" },
  { to: "/upload", label: "Upload" },
];

function StudentSwitch() {
  const { students, current, select } = useStudent();
  if (!students.length) return null;
  return (
    <label className="student-switch">
      Student
      <select value={current} onChange={(e) => select(e.target.value)}>
        {students.map((s) => (
          <option key={s.student_id} value={s.student_id}>{s.display_name || s.student_id}</option>
        ))}
      </select>
    </label>
  );
}

function Shell() {
  const { error } = useStudent();
  return (
    <div>
      <header className="topbar">
        <NavLink to="/" className="brand">Student <span>Mindmap</span></NavLink>
        <nav aria-label="Main">
          {NAV.map((n) => (
            <span key={n.to} style={{ display: "contents" }}>
              {/* Student pages first, then the teacher tools. */}
              {n.to === "/papers" ? <span className="nav-sep" aria-hidden="true" /> : null}
              <NavLink to={n.to} end={n.end} className={({ isActive }) => (isActive ? "active" : "")}>
                {n.label}
              </NavLink>
            </span>
          ))}
        </nav>
        <StudentSwitch />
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
          <Route path="*" element={<p className="muted">That page does not exist. Use the menu above.</p>} />
        </Routes>
        </Suspense>
      </main>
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
