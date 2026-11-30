import { useEffect, useRef, useState } from "react";

export default function DifficultyTracker({ current = 3, history = [], max = 5 }) {
  const labels = ["Easy", "Medium-Low", "Medium", "Medium-Hard", "Hard"];
  const colors = ["var(--success)", "#7bcf6b", "var(--warn)", "#ff8c4f", "var(--danger)"];

  // Briefly pulse the dots when the level actually changes, so the candidate
  // notices the RL controller moving them up or down.
  const prevRef = useRef(current);
  const [justChanged, setJustChanged] = useState(null); // "up" | "down" | null
  useEffect(() => {
    if (prevRef.current !== current) {
      setJustChanged(current > prevRef.current ? "up" : "down");
      prevRef.current = current;
      const t = setTimeout(() => setJustChanged(null), 900);
      return () => clearTimeout(t);
    }
  }, [current]);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <span style={{ fontSize: 11, color: "var(--text-3)", textTransform: "uppercase", letterSpacing: "0.05em", fontFamily: "Syne", fontWeight: 600 }}>
          Difficulty
        </span>
        <span style={{ fontSize: 12, color: colors[current - 1], fontWeight: 700, fontFamily: "Syne", display: "flex", alignItems: "center", gap: 4 }}>
          {justChanged && <span aria-hidden="true">{justChanged === "up" ? "▲" : "▼"}</span>}
          {labels[current - 1] || "—"}
        </span>
      </div>

      {/* Level dots: filled ● up to the current level, hollow ○ beyond it */}
      <div className={`diff-dots ${justChanged ? "diff-dots-pulse" : ""}`} style={{ display: "flex", gap: 7, alignItems: "center" }} role="meter" aria-valuemin={1} aria-valuemax={max} aria-valuenow={current} aria-label={`Difficulty level ${current} of ${max}: ${labels[current - 1] || ""}`}>
        {Array.from({ length: max }, (_, i) => {
          const filled = i < current;
          const isCurrent = i === current - 1;
          return (
            <span key={i} style={{
              width: 13, height: 13, borderRadius: "50%",
              background: filled ? colors[i] : "transparent",
              border: filled ? "none" : "2px solid var(--surface-2)",
              transition: "background 0.4s ease, transform 0.3s ease",
              transform: isCurrent && justChanged ? "scale(1.35)" : "scale(1)",
              boxShadow: isCurrent ? `0 0 8px ${colors[i]}` : "none",
            }} />
          );
        })}
      </div>

      {/* History sparkline */}
      {history.length > 1 && (
        <svg width="100%" height={24} style={{ marginTop: 4 }}>
          {history.map((v, i) => {
            const x = (i / (history.length - 1)) * 100;
            const y = 100 - (v / max) * 100;
            const nextX = history[i + 1] !== undefined ? ((i + 1) / (history.length - 1)) * 100 : null;
            const nextY = history[i + 1] !== undefined ? 100 - (history[i + 1] / max) * 100 : null;
            return (
              <g key={i}>
                {nextX !== null && (
                  <line
                    x1={`${x}%`} y1={`${y}%`}
                    x2={`${nextX}%`} y2={`${nextY}%`}
                    stroke="var(--accent)" strokeWidth={1.5} strokeOpacity={0.5}
                  />
                )}
                <circle cx={`${x}%`} cy={`${y}%`} r={2.5}
                  fill={colors[v - 1] || "var(--accent)"} />
              </g>
            );
          })}
        </svg>
      )}
    </div>
  );
}
