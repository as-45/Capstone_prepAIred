import { useCountUp } from "./ui";

// `delay` (seconds, optional) staggers the entrance, arc draw and count-up so
// several rings can reveal in sequence; 0 keeps the original timing.
export default function ScoreRing({ score = 0, size = 96, label = "", color = "var(--accent)", delay = 0 }) {
  const r = (size / 2) - 8;
  const circ = 2 * Math.PI * r;
  const fill = circ * (1 - score / 100);
  const animatedScore = useCountUp(score, { delay: Math.round(delay * 1000) + (delay > 0 ? 150 : 0) });

  return (
    <div className={`score-ring-wrap${delay > 0 ? " staged" : ""}`} style={{ "--ring-delay": `${delay}s` }}>
      <svg width={size} height={size} style={{ transform: "rotate(-90deg)", overflow: "visible" }}>
        <circle cx={size / 2} cy={size / 2} r={r} fill="none"
          stroke="var(--surface-2)" strokeWidth={7} />
        <circle cx={size / 2} cy={size / 2} r={r} fill="none"
          stroke={color} strokeWidth={7}
          strokeDasharray={circ}
          strokeDashoffset={fill}
          strokeLinecap="round"
          className="score-ring-arc"
          style={{
            "--circ": circ,
            transition: "stroke-dashoffset 1s cubic-bezier(.4,0,.2,1)",
            filter: `drop-shadow(0 0 6px ${color})`,
          }}
        />
      </svg>
      <div style={{ marginTop: -size / 2 - 4, textAlign: "center" }}>
        <div style={{ fontFamily: "Syne", fontWeight: 800, fontSize: size * 0.22, color }}>
          {animatedScore}
        </div>
        {label && <div style={{ fontSize: 11, color: "var(--text-3)", marginTop: 2 }}>{label}</div>}
      </div>
    </div>
  );
}
