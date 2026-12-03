import { useEffect, useRef, useState } from "react";
import { useFocusMode } from "./game";
import "./game.css";

// Same grade -> band mapping the feedback card uses (A/B = "Strong").
const STRONG_GRADES = new Set(["A", "B"]);

/**
 * "Strong streak" combo for the current interview: counts consecutive feedback
 * results whose grade the feedback card already shows as "Strong". Shows no
 * raw score. Display only -- it watches the feedback the room already
 * received and never sends anything. Feedback without a grade is ignored.
 */
export default function ComboMeter({ feedback }) {
  const [focus] = useFocusMode();
  const [combo, setCombo] = useState(0);
  const lastRef = useRef(null);

  useEffect(() => {
    if (!feedback || feedback === lastRef.current) return;
    lastRef.current = feedback;
    const grade = String(feedback.grade || "").trim().toUpperCase();
    if (!grade) return;
    setCombo((c) => (STRONG_GRADES.has(grade) ? c + 1 : 0));
  }, [feedback]);

  if (focus || combo < 2) return null;
  return (
    <span key={combo} className={`combo-meter${combo >= 4 ? " hot" : ""}`} role="status" aria-live="polite"
      title={`${combo} strong answers in a row`}>
      <span className="combo-fire" aria-hidden="true">🔥</span>
      {`Strong streak ×${combo}`}
    </span>
  );
}
