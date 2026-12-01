import { Background, Controls, Handle, Position, ReactFlow } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { useMemo, useState } from "react";
import { ErrorNote, Loading, MasteryBar, NeedStudent, masteryColor, pct } from "../components/ui.jsx";
import { useApi } from "../hooks/useApi.js";
import { api } from "../services/api.js";
import { useStudent } from "../state/student.jsx";

const X = { subject: 0, chapter: 250, topic: 500, subtopic: 750 };
const ROW = 58;

function MasteryNode({ data, selected }) {
  const n = data.node;
  const known = n.attempts > 0;
  return (
    <div
      className={`mm-node level-${n.level}${selected ? " selected" : ""}`}
      style={{ borderColor: masteryColor(known ? n.mastery : null), borderLeftWidth: 6 }}
    >
      {n.level !== "subject" ? <Handle type="target" position={Position.Left} style={{ opacity: 0 }} /> : null}
      <div>{n.name}</div>
      <div className="mm-meta">
        <span>{known ? `${n.attempts} answered` : "no answers yet"}</span>
        <span>{known ? pct(n.mastery) : ""}</span>
      </div>
      {n.children.length ? <Handle type="source" position={Position.Right} style={{ opacity: 0 }} /> : null}
    </div>
  );
}
const nodeTypes = { mastery: MasteryNode };

function layout(roots) {
  const nodes = [];
  const edges = [];
  let next = 0;
  function place(n, parent) {
    let y;
    if (!n.children.length) {
      y = next;
      next += ROW;
    } else {
      const ys = n.children.map((c) => place(c, n.key));
      y = (ys[0] + ys[ys.length - 1]) / 2;
    }
    nodes.push({ id: n.key, type: "mastery", position: { x: X[n.level], y }, data: { node: n } });
    if (parent) {
      edges.push({ id: `${parent}->${n.key}`, source: parent, target: n.key, type: "smoothstep",
        style: { stroke: "#c4cfdf", strokeWidth: 1.5 } });
    }
    return y;
  }
  roots.forEach((r) => {
    place(r, null);
    next += ROW / 2;
  });
  return { nodes, edges };
}

export default function MindmapPage() {
  const { current } = useStudent();
  const map = useApi(() => api.mindmap(current), [current], { skip: !current });
  const profile = useApi(() => api.profile(current), [current], { skip: !current });
  const [chosen, setSubject] = useState("");
  const [selected, setSelected] = useState(null);

  const roots = map.data?.tree || [];
  // One subject at a time by default: the whole syllabus at once is too small to read.
  const subject = chosen || roots[0]?.name || "all";
  const shown = subject === "all" ? roots : roots.filter((r) => r.name === subject);
  const { nodes, edges } = useMemo(() => layout(shown), [shown]);
  const skill = (profile.data?.skills || []).find((s) => s.skill_key === selected);

  if (!current) return <NeedStudent />;
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Concept mindmap</h1>
          <p>Every chapter, topic and subtopic in the syllabus, coloured by how reliably you answer it.</p>
        </div>
        <div className="tabs" role="group" aria-label="Subject">
          {[...roots.map((r) => r.name), "all"].map((s) => (
            <button type="button" key={s} aria-pressed={subject === s} onClick={() => { setSubject(s); setSelected(null); }}>
              {s === "all" ? "All subjects" : s}
            </button>
          ))}
        </div>
      </div>
      <ErrorNote error={map.error || profile.error} />
      {map.loading ? <Loading what="Building the mindmap" /> : null}
      <div className="legend" style={{ marginBottom: 10 }}>
        <span><span className="bubble" style={{ background: "#c8332b", borderColor: "#c8332b" }} />Below 45%</span>
        <span><span className="bubble" style={{ background: "#e0a21b", borderColor: "#e0a21b" }} />45–65%</span>
        <span><span className="bubble" style={{ background: "#1d7a6c", borderColor: "#1d7a6c" }} />65% and above</span>
        <span><span className="bubble" style={{ background: "#c9d1de", borderColor: "#c9d1de" }} />No answers yet</span>
      </div>
      <div className="grid-2" style={{ gridTemplateColumns: "minmax(0, 3fr) minmax(220px, 1fr)", marginTop: 0 }}>
        <div className="flow-wrap">
          {nodes.length ? (
            <ReactFlow
              key={subject}
              nodes={nodes}
              edges={edges}
              nodeTypes={nodeTypes}
              fitView
              minZoom={0.2}
              nodesDraggable={false}
              nodesConnectable={false}
              onNodeClick={(_, node) => setSelected(node.id)}
              onPaneClick={() => setSelected(null)}
            >
              <Background color="#dce3ee" gap={24} />
              <Controls showInteractive={false} />
            </ReactFlow>
          ) : null}
        </div>
        <aside className="panel side-panel" aria-live="polite">
          {!selected ? (
            <p className="muted">Select a box to see the numbers behind its colour.</p>
          ) : (
            <>
              <h2>{selected.split("/").pop()}</h2>
              <p className="faint">{selected.split("/").slice(0, -1).join(" / ") || "Subject"}</p>
              {skill ? (
                <table style={{ marginTop: 10 }}>
                  <tbody>
                    <tr><th>Mastery</th><td><MasteryBar value={skill.mastery} /> <span className="num">{pct(skill.mastery)}</span></td></tr>
                    <tr><th>Answered</th><td className="num">{skill.attempts} ({skill.correct} correct)</td></tr>
                    <tr><th>Change</th><td className="num">{skill.trend == null ? "–" : `${skill.trend >= 0 ? "+" : ""}${(skill.trend * 100).toFixed(1)} points last test`}</td></tr>
                    <tr><th>Speed</th><td className="num">{skill.avg_time_ratio == null ? "–" : `${skill.avg_time_ratio.toFixed(2)}x the benchmark time`}</td></tr>
                    <tr><th>Concept gaps</th><td className="num">{skill.conceptual_errors}</td></tr>
                    <tr><th>Calculation slips</th><td className="num">{skill.computational_errors}</td></tr>
                  </tbody>
                </table>
              ) : (
                <p className="muted" style={{ marginTop: 8 }}>No answered questions here yet.</p>
              )}
              <p className="faint" style={{ marginTop: 10 }}>Mastery is (correct + 1) / (answered + 2), so a topic needs several answers before it moves far from 50%.</p>
            </>
          )}
        </aside>
      </div>
    </>
  );
}
