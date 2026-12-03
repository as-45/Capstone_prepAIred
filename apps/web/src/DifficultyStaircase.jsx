import { useId } from "react";
import { useInView } from "./motion";
import "./DifficultyStaircase.css";

const LEVEL_LABEL = ["Easy", "Medium-Low", "Medium", "Medium-Hard", "Hard"];

function scoreTone(score) {
  if (typeof score !== "number" || Number.isNaN(score)) return null;
  return score >= 0.6 ? "var(--success)" : score >= 0.4 ? "var(--warn)" : "var(--danger)";
}

/**
 * Step chart of difficulty levels (1..max) in the order they were served.
 * Only plots the values it is given -- `levels` is either the live
 * difficulty history from the interview WebSocket or the per-question
 * `difficulty` stored in the session report. Optional `scores` (same length,
 * 0-1) colour each step's dot by the evaluator band; nothing is inferred.
 *
 * The newest step is drawn as its own segment so that, during a live session,
 * only the latest change animates in.
 */
export default function DifficultyStaircase({
  levels = [],
  scores,
  max = 5,
  height = 120,
  stepLabel = (i) => `Q${i + 1}`,
  onStepClick,
  ariaLabel = "Difficulty level by step",
}) {
  const [ref, inView] = useInView();
  const uid = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const bgId = `dstair-bg-${uid}`;
  const lineId = `dstair-line-${uid}`;
  const pts = levels
    .map((v, i) => ({ v: typeof v === "number" ? Math.max(1, Math.min(max, v)) : null, i }))
    .filter((p) => p.v !== null);
  if (pts.length === 0) return null;

  // Width grows with the number of steps; the SVG scales proportionally
  // (no aspect distortion of dots/labels).
  const W = Math.max(280, levels.length * 44);
  const H = height;
  const padL = 18, padR = 10, padT = 10, padB = 18;
  const n = Math.max(1, levels.length);
  const stepW = (W - padL - padR) / n;
  const y = (v) => padT + (H - padT - padB) * (1 - (v - 1) / Math.max(1, max - 1));
  const xStart = (i) => padL + i * stepW;

  // Horizontal tread per step, vertical riser between steps.
  const segs = [];
  let prev = null;
  for (const p of pts) {
    const x0 = xStart(p.i), x1 = xStart(p.i) + stepW, yy = y(p.v);
    let d = "";
    if (prev) d += `M ${xStart(prev.i) + stepW} ${y(prev.v)} L ${x0} ${y(prev.v)} L ${x0} ${yy} `;
    d += `${d ? "L" : "M"} ${x0} ${yy} L ${x1} ${yy}`;
    segs.push({ d, p });
    prev = p;
  }
  const head = segs.slice(0, -1).map((s) => s.d).join(" ");
  const tail = segs[segs.length - 1];
  const last = pts[pts.length - 1];

  const summary = pts.map((p) => p.v).join(", ");

  return (
    <div ref={ref} className={`dstair${inView ? " is-inview" : ""}`}>
      <svg viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label={`${ariaLabel}: ${summary}`} style={{ height: "auto", maxHeight: H * 1.6 }}>
        <defs>
          <linearGradient id={bgId} x1="0" y1="1" x2="0" y2="0">
            <stop offset="0%" stopColor="var(--success)" stopOpacity="0.10" />
            <stop offset="50%" stopColor="var(--warn)" stopOpacity="0.08" />
            <stop offset="100%" stopColor="var(--danger)" stopOpacity="0.12" />
          </linearGradient>
          <linearGradient id={lineId} gradientUnits="userSpaceOnUse" x1="0" y1={H - padB} x2="0" y2={padT}>
            <stop offset="0%" stopColor="var(--success)" />
            <stop offset="50%" stopColor="var(--warn)" />
            <stop offset="100%" stopColor="var(--danger)" />
          </linearGradient>
        </defs>
        <rect x={padL} y={padT} width={W - padL - padR} height={H - padT - padB} rx="6" fill={`url(#${bgId})`} />
        {Array.from({ length: max }, (_, k) => (
          <g key={k}>
            <line x1={padL} x2={W - padR} y1={y(k + 1)} y2={y(k + 1)} className="dstair-grid" />
            <text x={padL - 6} y={y(k + 1) + 3} className="dstair-axis" textAnchor="end">{k + 1}</text>
          </g>
        ))}
        {head && <path d={head} className="dstair-path" stroke={`url(#${lineId})`} pathLength="1" />}
        <path key={`tail-${levels.length}`} d={tail.d} className="dstair-path dstair-tail" stroke={`url(#${lineId})`} pathLength="1" />
        {pts.map((p) => {
          const tone = scoreTone(scores?.[p.i]);
          const cx = xStart(p.i) + stepW / 2;
          const clickable = typeof onStepClick === "function";
          return (
            <g key={p.i} className={`dstair-step${clickable ? " clickable" : ""}`} style={{ "--i": p.i }}
              onClick={clickable ? () => onStepClick(p.i) : undefined}>
              <title>{`${stepLabel(p.i)} · level ${p.v} (${LEVEL_LABEL[p.v - 1] || p.v})${typeof scores?.[p.i] === "number" ? ` · score ${Math.round(scores[p.i] * 100)}%` : ""}`}</title>
              <circle cx={cx} cy={y(p.v)} r={tone ? 4.5 : 3.5} fill={tone || "var(--surface)"} stroke={tone ? "var(--bg)" : `url(#${lineId})`} strokeWidth="1.5" className="dstair-dot" />
              {n <= 16 && <text x={cx} y={H - 5} className="dstair-axis" textAnchor="middle">{stepLabel(p.i)}</text>}
            </g>
          );
        })}
        <circle cx={xStart(last.i) + stepW / 2} cy={y(last.v)} r="9" className="dstair-pulse" />
      </svg>
    </div>
  );
}
