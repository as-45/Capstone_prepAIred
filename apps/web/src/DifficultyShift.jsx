import { useEffect, useRef, useState } from "react";
import { formatDifficultyReason } from "./ui";
import "./DifficultyStaircase.css";

const LEVEL_LABEL = ["Easy", "Medium-Low", "Medium", "Medium-Hard", "Hard"];

/**
 * Transient toast shown when the difficulty level the interview room
 * received over the WebSocket actually changes. It only restates what the
 * backend sent (new level + its own reason text, via the existing
 * formatDifficultyReason); it never invents a justification, and shows
 * nothing when the level stays the same.
 */
export default function DifficultyShift({ difficulty, decision, max = 5, duration = 4800 }) {
  const prevRef = useRef(difficulty);
  // The decision arrives in the same WS message as the new level; read it via a
  // ref so the effect below only fires when the level itself changes.
  const decisionRef = useRef(decision);
  decisionRef.current = decision;
  const [shift, setShift] = useState(null); // { from, to, dir, detail, key }
  const [leaving, setLeaving] = useState(false);

  useEffect(() => {
    const prev = prevRef.current;
    prevRef.current = difficulty;
    if (typeof difficulty !== "number" || typeof prev !== "number" || prev === difficulty) return undefined;
    const d = decisionRef.current;
    const fmt = d ? formatDifficultyReason(d.action, d.reason) : null;
    setLeaving(false);
    setShift({
      from: prev,
      to: difficulty,
      dir: difficulty > prev ? "up" : "down",
      detail: fmt?.detail || "",
      key: Date.now(),
    });
    const t1 = setTimeout(() => setLeaving(true), duration);
    const t2 = setTimeout(() => setShift(null), duration + 280);
    return () => { clearTimeout(t1); clearTimeout(t2); };
  }, [difficulty, duration]);

  if (!shift) return null;

  const color = shift.dir === "up" ? "var(--accent-3, var(--accent))" : "var(--accent-2)";
  const title = shift.dir === "up"
    ? `Stepped up to ${LEVEL_LABEL[shift.to - 1] || `level ${shift.to}`}`
    : `Eased to ${LEVEL_LABEL[shift.to - 1] || `level ${shift.to}`}`;

  return (
    <div
      key={shift.key}
      className={`dshift ${shift.dir}${leaving ? " leaving" : ""}`}
      style={{ "--dshift-c": color }}
      role="status"
      aria-live="polite"
      onClick={() => setLeaving(true)}
    >
      <span className="dshift-icon" aria-hidden="true">{shift.dir === "up" ? "▲" : "▼"}</span>
      <div style={{ minWidth: 0 }}>
        <div className="dshift-title">{title}</div>
        {shift.detail && <div className="dshift-detail">{shift.detail}</div>}
      </div>
      <span className="dshift-levels" aria-hidden="true">
        {Array.from({ length: max }, (_, i) => <span key={i} className={i < shift.to ? "on" : ""} />)}
      </span>
    </div>
  );
}
