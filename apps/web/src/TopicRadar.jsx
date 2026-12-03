import { useId } from "react";
import { useInView } from "./motion";

/**
 * Radar ("spider") view of the dashboard's per-topic average scores (0-1).
 * Draws only topics that have a stored average; returns null for fewer than
 * three, where a radar shape would be meaningless. Topics flagged `low_data`
 * (fewer than 3 attempts) get a hollow vertex, mirroring the hatched bars.
 * Dashed rings mark the evaluator's 40% / 60% band boundaries.
 */
export default function TopicRadar({ topics = [], size = 240, maxAxes = 8 }) {
  const [ref, inView] = useInView();
  const uid = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const items = topics
    .filter((t) => typeof t.avg_score === "number" && !Number.isNaN(t.avg_score))
    .slice(0, maxAxes);
  if (items.length < 3) return null;

  const c = size / 2;
  const R = size / 2 - 42;
  const ang = (i) => -Math.PI / 2 + (i / items.length) * Math.PI * 2;
  const pt = (i, v) => [c + Math.cos(ang(i)) * R * v, c + Math.sin(ang(i)) * R * v];
  const poly = (v) => items.map((_, i) => pt(i, v).join(",")).join(" ");
  const shape = items.map((t, i) => pt(i, Math.max(0.02, Math.min(1, t.avg_score))).join(",")).join(" ");
  const gid = `radar-${uid}`;
  const label = (t) => (t.label || t.topic || "").replace(/_/g, " ");
  const short = (s) => (s.length > 14 ? `${s.slice(0, 13)}…` : s);

  return (
    <div ref={ref} className={`topic-radar${inView ? " is-inview" : ""}`}>
      <svg viewBox={`0 0 ${size} ${size}`} width="100%" style={{ maxWidth: size + 40 }} role="img"
        aria-label={`Average score per topic: ${items.map((t) => `${label(t)} ${Math.round(t.avg_score * 100)}%`).join(", ")}`}>
        <defs>
          <radialGradient id={gid}>
            <stop offset="0%" stopColor="var(--accent)" stopOpacity="0.15" />
            <stop offset="100%" stopColor="var(--accent-3, var(--accent-2))" stopOpacity="0.45" />
          </radialGradient>
        </defs>
        {[0.2, 0.4, 0.6, 0.8, 1].map((v) => (
          <polygon key={v} points={poly(v)} className={`radar-ring${v === 0.4 || v === 0.6 ? " band" : ""}`} />
        ))}
        {items.map((_, i) => {
          const [x, y] = pt(i, 1);
          return <line key={i} x1={c} y1={c} x2={x} y2={y} className="radar-spoke" />;
        })}
        <polygon points={shape} fill={`url(#${gid})`} className="radar-shape" />
        {items.map((t, i) => {
          const [x, y] = pt(i, Math.max(0.02, Math.min(1, t.avg_score)));
          const [lx, ly] = pt(i, 1.2);
          const anchor = Math.abs(lx - c) < 6 ? "middle" : lx > c ? "start" : "end";
          return (
            <g key={t.topic || i} className="radar-vertex" style={{ "--i": i }}>
              <title>{`${label(t)}: ${Math.round(t.avg_score * 100)}% average${t.low_data ? " (fewer than 3 attempts)" : ""}`}</title>
              <circle cx={x} cy={y} r="4" className={t.low_data ? "radar-dot low" : "radar-dot"} />
              <text x={lx} y={ly + 3} textAnchor={anchor} className="radar-label" aria-hidden="true">{short(label(t))}</text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}
