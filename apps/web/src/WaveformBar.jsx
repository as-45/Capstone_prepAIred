import { useEffect, useMemo, useRef, useState } from "react";

const SAMPLE_MS = 55;

/**
 * Live mic waveform. While recording, the bars scroll right-to-left through a
 * short rolling history of the real 0-1 mic level that useVoiceRecorder
 * measures (newest sample on the right, mirrored around the centre line).
 * When idle, it shows a low, gently animated baseline. Same props as before.
 */
export default function WaveformBar({ level = 0, isActive = false, barCount = 20 }) {
  const timing = useMemo(
    () => Array.from({ length: barCount }, (_, i) => ({
      duration: 0.62 + (i % 5) * 0.07,
      delay: i * 0.04,
    })),
    [barCount]
  );

  const [history, setHistory] = useState(() => Array(barCount).fill(0));
  const lastSampleRef = useRef(0);

  // Sample the live level into a fixed-length ring (throttled so the scroll
  // speed doesn't depend on how often the recorder updates the level).
  useEffect(() => {
    if (!isActive) return;
    const now = typeof performance !== "undefined" ? performance.now() : Date.now();
    if (now - lastSampleRef.current < SAMPLE_MS) return;
    lastSampleRef.current = now;
    const v = Math.max(0, Math.min(1, Number(level) || 0));
    setHistory((h) => [...h.slice(h.length - barCount + 1), v]);
  }, [level, isActive, barCount]);

  // Reset to a flat line whenever recording stops.
  useEffect(() => {
    if (!isActive) setHistory(Array(barCount).fill(0));
  }, [isActive, barCount]);

  const bars = Array.from({ length: barCount }, (_, i) => {
    const phase = (i / barCount) * Math.PI * 2;
    const naturalFreq = 0.3 + Math.sin(phase) * 0.2;
    if (!isActive) return Math.max(0.08, naturalFreq * 0.1);
    const sample = history[i] ?? 0;
    // Shape: a slight taper towards the edges keeps the strip looking like a voice print.
    const taper = 0.55 + 0.45 * Math.sin((i / Math.max(1, barCount - 1)) * Math.PI);
    return Math.max(0.08, naturalFreq * 0.1 + sample * (0.5 + taper * 0.6));
  });

  return (
    <div className="waveform-bars" style={{
      display: "flex", alignItems: "center",
      gap: 3, height: 40, paddingTop: 4,
    }}>
      {bars.map((h, i) => (
        <div key={i} style={{
          flex: 1,
          height: `${Math.min(1, h) * 100}%`,
          minHeight: 3,
          borderRadius: 99,
          background: isActive
            ? "linear-gradient(to top, var(--accent), var(--accent-2), var(--accent-3, var(--accent-2)))"
            : "var(--border-hi)",
          filter: isActive ? "drop-shadow(0 0 4px var(--accent-glow))" : "none",
          opacity: isActive ? 0.55 + 0.45 * (i / Math.max(1, barCount - 1)) : 1,
          animationName: isActive ? "none" : "waveform",
          animationDuration: `${(timing[i]?.duration ?? 0.7) * 2.2}s`,
          animationTimingFunction: "ease-in-out",
          animationIterationCount: "infinite",
          animationDirection: "alternate",
          animationDelay: `${timing[i]?.delay ?? 0}s`,
          transition: "height 0.09s linear",
        }} />
      ))}
    </div>
  );
}
