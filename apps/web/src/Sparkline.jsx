import { useId } from "react";
import { useInView } from "./motion";

/**
 * Tiny decorative trend line for KPI tiles. Plots exactly the values passed
 * (e.g. the dashboard's stored per-session averages); renders nothing for
 * fewer than two points. aria-hidden because the tile's text already states
 * the number -- this only adds shape.
 */
export default function Sparkline({ values = [], max, min = 0, color = "var(--accent)", height = 34 }) {
  const [ref, inView] = useInView();
  const uid = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const pts = values.filter((v) => typeof v === "number" && !Number.isNaN(v));
  if (pts.length < 2) return null;

  const W = 120, H = height, pad = 3;
  const hi = typeof max === "number" ? max : Math.max(...pts, min + 1e-6);
  const lo = min;
  const x = (i) => pad + (i / (pts.length - 1)) * (W - pad * 2);
  const y = (v) => pad + (H - pad * 2) * (1 - (v - lo) / Math.max(1e-6, hi - lo));
  const line = pts.map((v, i) => `${i ? "L" : "M"} ${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join(" ");
  const area = `${line} L ${x(pts.length - 1).toFixed(1)} ${H} L ${x(0).toFixed(1)} ${H} Z`;
  const gid = `spark-${uid}`;

  return (
    <div ref={ref} className={`sparkline${inView ? " is-inview" : ""}`} aria-hidden="true">
      <svg viewBox={`0 0 ${W} ${H}`} width="100%" height={H} preserveAspectRatio="none">
        <defs>
          <linearGradient id={gid} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={color} stopOpacity="0.35" />
            <stop offset="100%" stopColor={color} stopOpacity="0" />
          </linearGradient>
        </defs>
        <path d={area} fill={`url(#${gid})`} className="sparkline-area" />
        <path d={line} fill="none" stroke={color} strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"
          vectorEffect="non-scaling-stroke" pathLength="1" className="sparkline-line" />
      </svg>
    </div>
  );
}
