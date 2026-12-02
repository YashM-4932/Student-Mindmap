import { useMemo, useState } from "react";
import BubbleMap from "../components/mindmap/BubbleMap.jsx";
import { ErrorNote, Fold, Loading, MasteryBar, NeedStudent, pct } from "../components/ui.jsx";
import { useApi } from "../hooks/useApi.js";
import { api } from "../services/api.js";
import { useStudent } from "../state/student.jsx";

const ALL = "__all__";

/** Find a node and the path to it. */
function findPath(nodes, key, path = []) {
  for (const n of nodes) {
    if (n.key === key) return [...path, n];
    const hit = findPath(n.children || [], key, [...path, n]);
    if (hit) return hit;
  }
  return null;
}

export default function MindmapPage() {
  const { current, students } = useStudent();
  const map = useApi(() => api.mindmap(current), [current], { skip: !current });
  const profile = useApi(() => api.profile(current), [current], { skip: !current });
  const [focusKey, setFocusKey] = useState(null);
  const [selected, setSelected] = useState(null);

  const roots = map.data?.tree || [];
  const name = students.find((s) => s.student_id === current)?.display_name || current;

  // "All subjects" is a made-up centre whose branches are the subjects.
  const all = useMemo(() => {
    const attempts = roots.reduce((n, r) => n + (r.attempts || 0), 0);
    const mastery = attempts ? roots.reduce((n, r) => n + (r.mastery || 0) * (r.attempts || 0), 0) / attempts : null;
    return { key: ALL, name: name || "All subjects", level: "root", attempts, mastery, children: roots };
  }, [roots, name]);

  // One subject at a time by default: the whole syllabus at once is a lot to read.
  const key = focusKey || roots[0]?.key || ALL;
  const path = key === ALL ? [all] : [all, ...(findPath(roots, key) || [])];
  const center = path[path.length - 1];
  const selPath = selected ? findPath(roots, selected) : null;
  const selNode = selPath?.[selPath.length - 1];
  const skill = (profile.data?.skills || []).find((s) => s.skill_key === selected);

  const focus = (node) => { setFocusKey(node ? node.key : (path[path.length - 2]?.key ?? ALL)); setSelected(null); };

  if (!current) return <NeedStudent />;
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Concept mindmap</h1>
          <p>Click a ring to open or fold it, double-click to zoom in, drag to move around.</p>
        </div>
        <div className="tabs" role="group" aria-label="Subject">
          {roots.map((r) => (
            <button type="button" key={r.key} aria-pressed={path[1]?.key === r.key}
              onClick={() => { setFocusKey(r.key); setSelected(null); }}>
              {r.name}
            </button>
          ))}
          <button type="button" aria-pressed={key === ALL} onClick={() => { setFocusKey(ALL); setSelected(null); }}>All subjects</button>
        </div>
      </div>
      <ErrorNote error={map.error || profile.error} />
      {map.loading ? <Loading what="Building the mindmap" /> : null}

      <div className="spread" style={{ marginBottom: 10 }}>
        <nav className="bm-crumbs" aria-label="Where you are">
          {path.map((n, i) => (
            <span key={n.key}>
              {i ? <span className="faint"> › </span> : null}
              {i < path.length - 1
                ? <button type="button" className="linklike" onClick={() => { setFocusKey(n.key); setSelected(null); }}>{n.key === ALL ? "All subjects" : n.name}</button>
                : <strong>{n.key === ALL ? "All subjects" : n.name}</strong>}
            </span>
          ))}
        </nav>
        <div className="legend">
          <span>Ring around each bubble:</span>
          <span><span className="bubble" style={{ background: "#ff5a52", borderColor: "#ff5a52" }} />Below 45%</span>
          <span><span className="bubble" style={{ background: "#f5b83d", borderColor: "#f5b83d" }} />45–65%</span>
          <span><span className="bubble" style={{ background: "#2fd08a", borderColor: "#2fd08a" }} />65% and above</span>
          <span><span className="bubble" style={{ background: "#3a4150", borderColor: "#3a4150" }} />No answers yet</span>
        </div>
      </div>

      <div className="bm-layout">
        {roots.length ? (
          <BubbleMap center={center} selected={selected} onSelect={(n) => setSelected(n ? n.key : null)} onFocus={focus} />
        ) : <div />}
        <aside className="panel bm-info accent-violet" aria-live="polite">
          {!selNode ? (
            <>
              <h2>{center.key === ALL ? "All subjects" : center.name}</h2>
              <p className="muted">
                {center.attempts ? `${pct(center.mastery)} mastery from ${center.attempts} answers.` : "No answers here yet."}
              </p>
              <p className="faint" style={{ marginTop: 10 }}>Click any bubble to see the numbers behind its ring.</p>
            </>
          ) : (
            <>
              <h2>{selNode.name}</h2>
              {selNode.mapped === false && <p className="faint">Not in the topic list yet: a teacher can add it or map it to an existing topic.</p>}
              <p className="faint">{selPath.slice(0, -1).map((n) => n.name).join(" / ") || "Subject"}</p>
              {skill ? (
                <>
                  <table style={{ marginTop: 10 }}>
                    <tbody>
                      <tr><th>Mastery</th><td><MasteryBar value={skill.mastery} /> <span className="num">{pct(skill.mastery)}</span></td></tr>
                      <tr><th>Answered</th><td className="num">{skill.attempts} ({skill.correct} correct)</td></tr>
                    </tbody>
                  </table>
                  <Fold title="More detail">
                    <table>
                      <tbody>
                        <tr><th>Change</th><td className="num">{skill.trend == null ? "–" : `${skill.trend >= 0 ? "+" : ""}${(skill.trend * 100).toFixed(1)} points over last 3 tests`}</td></tr>
                        <tr><th>Speed</th><td className="num">{skill.avg_time_ratio == null ? "–" : `${skill.avg_time_ratio.toFixed(2)}x the benchmark time`}</td></tr>
                        <tr><th>Concept gaps</th><td className="num">{skill.conceptual_errors}</td></tr>
                        <tr><th>Calculation slips</th><td className="num">{skill.computational_errors}</td></tr>
                      </tbody>
                    </table>
                    <p className="faint">Mastery is (correct + 1) / (answered + 2), so a topic needs several answers before it moves far from 50%.</p>
                  </Fold>
                </>
              ) : (
                <p className="muted" style={{ marginTop: 8 }}>No answered questions here yet.</p>
              )}
              {selNode.children?.length ? (
                <button type="button" className="secondary" style={{ marginTop: 12 }} onClick={() => focus(selNode)}>
                  Zoom into {selNode.name}
                </button>
              ) : null}
            </>
          )}
        </aside>
      </div>
    </>
  );
}
