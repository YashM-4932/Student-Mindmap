// Dashboard card grid in the brillianse.ai style. Every card shows the student's real data,
// except Roadmap, which is a design placeholder and is labelled "Sample".
import { Link } from "react-router-dom";
import {
  Area, AreaChart, PolarAngleAxis, PolarGrid, PolarRadiusAxis, Radar, RadarChart, ResponsiveContainer, Tooltip,
} from "recharts";
import { useApi } from "../hooks/useApi.js";
import { api } from "../services/api.js";
import { IconDiamond, IconMap, IconReport, IconStar, IconTarget } from "./icons.jsx";
import { SUBJECT_COLORS, pct } from "./ui.jsx";

export const TOOLTIP = {
  background: "#151a24", border: "1px solid #2a3140", borderRadius: 8, color: "#eef1f6", fontSize: 12,
};

// skill_key is an id path; the API sends a display name with each skill.
const displayName = (s) => s.name ?? s.label ?? s.skill_key.split("/").pop();

const hm = (sec) => {
  const m = Math.round(sec / 60);
  return m >= 60 ? `${Math.floor(m / 60)} hr ${m % 60} min` : `${m} min`;
};

function Card({ title, extra, className = "", children }) {
  return (
    <section className={`hcard ${className}`} aria-label={title}>
      <header className="hcard-head">
        <h3>{title}</h3>
        {extra}
      </header>
      {children}
    </section>
  );
}

/* ------------------------------------------------------------------ score gauge */
function lerp(a, b, t) {
  return Math.round(a + (b - a) * t);
}
const STOPS = [[255, 59, 48], [255, 149, 0], [255, 214, 10], [52, 199, 89], [45, 212, 191]];
function gaugeColor(t) {
  const x = t * (STOPS.length - 1);
  const i = Math.min(Math.floor(x), STOPS.length - 2);
  const f = x - i;
  return `rgb(${STOPS[i].map((c, k) => lerp(c, STOPS[i + 1][k], f)).join(",")})`;
}

function ScoreGauge({ latest }) {
  const s = latest.score;
  const frac = Math.max(0, Math.min(1, s.marks / s.max_marks));
  const cx = 110, cy = 110, r = 84, start = 135, sweep = 270, n = 48;
  const pt = (deg) => [cx + r * Math.cos((deg * Math.PI) / 180), cy + r * Math.sin((deg * Math.PI) / 180)];
  const segs = [];
  for (let i = 0; i < n; i += 1) {
    const a0 = start + (sweep * i) / n, a1 = start + (sweep * (i + 1)) / n + 0.6;
    const [x0, y0] = pt(a0), [x1, y1] = pt(a1);
    segs.push(<path key={i} d={`M${x0} ${y0} A${r} ${r} 0 0 1 ${x1} ${y1}`} stroke={gaugeColor(i / (n - 1))} />);
  }
  const [kx, ky] = pt(start + sweep * frac);
  const band = frac >= 0.6 ? "Strong" : frac >= 0.4 ? "On track" : "Needs work";
  return (
    <Card title="Latest score" extra={<Link to={`/reports/${latest.assessment_id}`} className="hlink">Report</Link>}>
      <div className="gauge">
        <svg viewBox="0 0 220 200" role="img" aria-label={`${s.marks} of ${s.max_marks} marks, ${band}`}>
          <path d={`M${pt(start)[0]} ${pt(start)[1]} A${r} ${r} 0 1 1 ${pt(start + sweep)[0]} ${pt(start + sweep)[1]}`} stroke="#1c2230" strokeWidth="22" fill="none" strokeLinecap="round" />
          <g fill="none" strokeWidth="12" strokeLinecap="butt">{segs}</g>
          <circle cx={kx} cy={ky} r="8" fill="#fff" stroke="#0b0d12" strokeWidth="3" />
        </svg>
        <div className="gauge-val">
          <strong>{s.marks}</strong>
          <span>of {s.max_marks}</span>
          <em style={{ color: gaugeColor(frac) }}>{band}</em>
        </div>
      </div>
    </Card>
  );
}

/* ------------------------------------------------------------------ area cards */
function AreaCard({ title, big, sub, data, dataKey, color, id, fmt, to }) {
  return (
    <Card title={title} extra={to ? <Link to={to} className="hlink">Open</Link> : null}>
      <div className="big-num">{big}</div>
      {sub ? <p className="faint">{sub}</p> : null}
      <div className="area">
        <ResponsiveContainer>
          <AreaChart data={data} margin={{ top: 8, right: 0, bottom: 0, left: 0 }}>
            <defs>
              <linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor={color} stopOpacity={0.55} />
                <stop offset="100%" stopColor={color} stopOpacity={0} />
              </linearGradient>
            </defs>
            <Tooltip contentStyle={TOOLTIP} formatter={(v) => [fmt ? fmt(v) : v, ""]} labelFormatter={(l, p) => p?.[0]?.payload?.label || l} separator="" />
            <Area type="monotone" dataKey={dataKey} stroke={color} strokeWidth={2} fill={`url(#${id})`} isAnimationActive={false} />
          </AreaChart>
        </ResponsiveContainer>
      </div>
    </Card>
  );
}

/* ------------------------------------------------------------------ focus (today's sparks) */
const SUBJECT_ORDER = ["Mathematics", "Physics", "Chemistry"];
function FocusCard({ topics, detail }) {
  const weakest = [...topics].sort((a, b) => a.mastery - b.mastery)[0];
  const bySubject = {};
  let used = 0;
  for (const it of detail?.items || []) {
    const t = it.attempt.time_spent_seconds || 0;
    bySubject[it.question.subject] = (bySubject[it.question.subject] || 0) + t;
    used += t;
  }
  const total = Math.max(used, (detail?.blueprint?.duration_minutes || 0) * 60);
  const parts = [
    ...SUBJECT_ORDER.filter((k) => bySubject[k]).map((k) => ({ label: k, sec: bySubject[k], color: SUBJECT_COLORS[k] })),
    { label: "Unused or review time", sec: total - used, color: "#2fd08a" },
  ].filter((p) => p.sec > 0);
  return (
    <Card title="Today's focus" extra={<Link to="/mindmap" className="hlink">Mindmap</Link>}>
      {weakest ? (
        <>
          <p className="tiny">Practise topic</p>
          <div className="focus-name">{displayName(weakest)}</div>
          <div className="focus-stats">
            <div><p className="tiny">Mastery</p><strong>{pct(weakest.mastery)}</strong></div>
            <div><p className="tiny">Answered so far</p><strong>{weakest.attempts} questions</strong></div>
          </div>
        </>
      ) : (
        <p className="muted">Your focus topic appears after two answers in a topic.</p>
      )}
      {parts.length && total ? (
        <>
          <p className="tiny" style={{ marginTop: 14 }}>Time split, latest test</p>
          <div className="stack-bar" role="img" aria-label="Time split by subject in the latest test">
            {parts.map((p) => <span key={p.label} style={{ width: `${(100 * p.sec) / total}%`, background: p.color }} />)}
          </div>
          <ul className="stack-legend">
            {parts.map((p) => (
              <li key={p.label}><i style={{ background: p.color }} />{p.label}<span>{Math.round((100 * p.sec) / total)}%</span></li>
            ))}
          </ul>
        </>
      ) : null}
    </Card>
  );
}

/* ------------------------------------------------------------------ roadmap (placeholder) */
const RINGS = [
  { label: "Silver", days: 30, color: "#3b82f6", value: 0.72, Icon: IconStar },
  { label: "Diamond", days: 60, color: "#e040fb", value: 0.8, Icon: IconDiamond },
  { label: "Gold", days: 90, color: "#ffd60a", value: 0.85, Icon: IconDiamond },
];
function RoadmapCard() {
  const r = 44, c = 2 * Math.PI * r;
  return (
    <Card title="Roadmap" extra={<span className="preview-tag">Sample</span>}>
      <div className="rings">
        {RINGS.map((g) => (
          <div className="ring" key={g.label}>
            <svg viewBox="0 0 110 110" aria-hidden="true">
              <circle cx="55" cy="55" r={r} stroke="#1f2430" strokeWidth="11" fill="none" />
              <circle cx="55" cy="55" r={r} stroke={g.color} strokeWidth="11" fill="none" strokeLinecap="round"
                strokeDasharray={`${c * g.value} ${c}`} transform="rotate(-90 55 55)" />
            </svg>
            <div className="ring-in"><g.Icon size={16} style={{ color: g.color }} /><strong>{g.label}</strong></div>
            <span className="faint">{g.days} Day</span>
          </div>
        ))}
      </div>
    </Card>
  );
}

/* ------------------------------------------------------------------ chapter radar */
const short = (n, max = 16) => {
  const t = n.replace(/ and /g, " & ");
  return t.length > max ? `${t.slice(0, max - 1).trim()}…` : t;
};
const narrow = () => typeof window !== "undefined" && window.innerWidth < 480;
function RadarCard({ skills }) {
  const chapters = skills
    .filter((s) => s.level === "chapter")
    .sort((a, b) => b.attempts - a.attempts)
    .slice(0, 8)
    .map((s) => ({ name: short(displayName(s), narrow() ? 11 : 16), mastery: Math.round(s.mastery * 100), target: 65, subject: s.skill_key.split("/")[0] }));
  return (
    <Card title="Chapter mastery" className="tall" extra={<Link to="/mindmap" className="hlink">Mindmap</Link>}>
      {chapters.length >= 3 ? (
        <div className="radar">
          <ResponsiveContainer>
            <RadarChart data={chapters} outerRadius={narrow() ? "52%" : "62%"} margin={narrow() ? { top: 10, right: 44, bottom: 10, left: 44 } : { top: 10, right: 30, bottom: 10, left: 30 }}>
              <PolarGrid stroke="#2a3140" />
              <PolarAngleAxis dataKey="name" tick={{ fill: "#a3abb9", fontSize: 10 }} />
              <PolarRadiusAxis domain={[0, 100]} tick={false} axisLine={false} />
              <Radar name="Target 65%" dataKey="target" stroke="#3b82f6" fill="#3b82f6" fillOpacity={0.12} strokeDasharray="4 3" isAnimationActive={false} />
              <Radar name="Mastery" dataKey="mastery" stroke="#2fd08a" fill="#a3e635" fillOpacity={0.35} dot={{ r: 3, fill: "#2fd08a" }} isAnimationActive={false} />
              <Tooltip contentStyle={TOOLTIP} formatter={(v, n) => [`${v}%`, n]} />
            </RadarChart>
          </ResponsiveContainer>
          <div className="legend small"><span><i style={{ background: "#2fd08a" }} />Mastery</span><span><i style={{ background: "#3b82f6" }} />Target 65%</span></div>
        </div>
      ) : (
        <p className="muted">Chapter mastery appears after a few analysed questions.</p>
      )}
    </Card>
  );
}

/* ------------------------------------------------------------------ core tools */
function CoreTools({ latest }) {
  const tools = [
    { to: `/reports/${latest.assessment_id}`, Icon: IconReport, name: "Test report", text: "Question-by-question diagnosis of the latest test" },
    { to: "/mindmap", Icon: IconMap, name: "Mindmap", text: "Every chapter and topic, coloured by mastery" },
    { to: "/strategy", Icon: IconTarget, name: "Next test plan", text: "Section order and time budget for your next mock" },
  ];
  return (
    <Card title="Core tools" className="wide">
      <div className="tools">
        {tools.map((t) => (
          <Link key={t.name} to={t.to} className="tool">
            <span className="tool-ico"><t.Icon size={26} /></span>
            <span><strong>{t.name}</strong><span>{t.text}</span></span>
          </Link>
        ))}
      </div>
    </Card>
  );
}

export function HeroGrid({ sid, progress, topics, skills }) {
  const latest = progress[progress.length - 1];
  const detail = useApi(() => api.sitting(sid, latest.assessment_id), [sid, latest.assessment_id]);
  const items = (detail.data?.items || [])
    .filter((it) => it.attempt.visits)
    .sort((a, b) => (a.attempt.first_seen_order ?? 999) - (b.attempt.first_seen_order ?? 999));
  // Group the questions, in the order opened, into about 14 buckets so the curve reads as a trend.
  const size = Math.max(1, Math.ceil(items.length / 14));
  const timeData = [];
  for (let i = 0; i < items.length; i += size) {
    const group = items.slice(i, i + size);
    timeData.push({
      label: `Questions opened ${i + 1}–${i + group.length}`,
      sec: group.reduce((a, it) => a + (it.attempt.time_spent_seconds || 0), 0),
    });
  }
  const used = timeData.reduce((a, b) => a + b.sec, 0);
  const marksData = progress.map((p) => ({ label: p.title || p.assessment_id, marks: p.score.marks }));
  if (marksData.length === 1) marksData.unshift({ label: "Start", marks: 0 });
  const prev = progress.length > 1 ? progress[progress.length - 2].score.marks : null;
  const delta = prev === null ? null : latest.score.marks - prev;
  return (
    <div className="hero-grid">
      <ScoreGauge latest={latest} />
      <AreaCard
        title="Time on paper" id="g-time" color="#2fd08a" big={used ? hm(used) : "–"}
        sub="Time spent as the paper went on, in the order questions were opened" data={timeData} dataKey="sec" fmt={(v) => `${Math.round(v / 60 * 10) / 10} min`}
        to={`/reports/${latest.assessment_id}`}
      />
      <FocusCard topics={topics} detail={detail.data} />
      <RoadmapCard />
      <AreaCard
        title="Marks over time" id="g-marks" color="#3b82f6" big={`${latest.score.marks} marks`}
        sub={delta === null ? "Your first analysed test" : `${delta >= 0 ? "+" : ""}${delta} since the previous test`}
        data={marksData} dataKey="marks" to="/progress"
      />
      <RadarCard skills={skills} />
      <CoreTools latest={latest} />
    </div>
  );
}
