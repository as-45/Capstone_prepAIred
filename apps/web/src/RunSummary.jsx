import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { tzOffsetMinutes, useCountUp } from "./ui";
import { LevelCard } from "./GameWidgets";
import { computeBadges, formatXp, levelInfo, markRunSummarySeen, runSummarySeen, takeNewBadges, useFocusMode } from "./game";
import "./game.css";
import "./Celebration.css";

const CONFETTI_COLORS = ["var(--accent)", "var(--accent-2)", "var(--accent-3, var(--accent-2))", "var(--success)"];
const CONFETTI = Array.from({ length: 30 }, (_, i) => ({
  x: (i * 37) % 100, dx: ((i * 53) % 120) - 60, r: (i * 97) % 720 - 360, d: (i % 8) * 80,
  c: CONFETTI_COLORS[i % CONFETTI_COLORS.length],
}));

/**
 * One-time "run summary" shown over a freshly opened session report.
 * Display only, built from:
 *  - the report itself (stars per question, credits earned this session);
 *  - the existing dashboard/analytics read APIs (lifetime credits = XP, badge rules).
 * Shown once per session in this browser; never shown in focus mode; if any
 * read fails it simply doesn't appear. Never changes the report.
 */
export default function RunSummary({ report, candidateId, sessionKey }) {
  const [focus] = useFocusMode();
  const [state, setState] = useState(null); // { xpNow, xpBefore, newBadges }
  const [open, setOpen] = useState(false);
  const closeRef = useRef(null);

  useEffect(() => {
    if (focus || !report || !candidateId || !sessionKey || runSummarySeen(sessionKey)) return undefined;
    let cancelled = false;
    (async () => {
      try {
        if (typeof api.getDashboard !== "function") return;
        const tz = tzOffsetMinutes();
        const dash = await api.getDashboard(candidateId, tz);
        if (cancelled || !dash || typeof dash !== "object" || !dash.totals) return;
        let analytics = null;
        try {
          if (typeof api.getAnalytics === "function") analytics = await api.getAnalytics(candidateId, tz);
        } catch { analytics = null; }
        if (cancelled) return;
        const xpNow = Number(dash.totals.credits_earned) || 0;
        const thisRun = typeof report.credits_earned === "number" ? report.credits_earned : 0;
        const newBadges = takeNewBadges(candidateId, computeBadges(dash, analytics));
        markRunSummarySeen(sessionKey);
        setState({ xpNow, xpBefore: Math.max(0, xpNow - thisRun), newBadges });
        setOpen(true);
      } catch {
        /* best-effort only: no summary if anything is unavailable */
      }
    })();
    return () => { cancelled = true; };
  }, [focus, report, candidateId, sessionKey]);

  useEffect(() => {
    if (!open) return undefined;
    closeRef.current?.focus();
    const onKey = (e) => { if (e.key === "Escape") setOpen(false); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  const qs = Array.isArray(report?.question_results) ? report.question_results : [];
  const starred = qs.filter((q) => typeof q.stars === "number");
  const starsGot = starred.reduce((s, q) => s + q.stars, 0);
  const starsMax = starred.length * 3;
  const credits = typeof report?.credits_earned === "number" ? report.credits_earned : null;
  const creditsAnim = useCountUp(open && credits !== null ? credits : 0, { decimals: 1, duration: 1100, delay: 500 });

  if (!open || !state || focus) return null;

  const before = levelInfo(state.xpBefore);
  const after = levelInfo(state.xpNow);
  const leveledUp = after.level > before.level;
  // Draw individual stars only when they all fit on one line; otherwise just the count.
  const starRow = starsMax > 0 && starsMax <= 9;

  return (
    <div className="run-backdrop" role="presentation" onClick={() => setOpen(false)}>
      <div className="run-card" role="dialog" aria-modal="true" aria-labelledby="run-title" onClick={(e) => e.stopPropagation()}>
        <div className="confetti" aria-hidden="true">
          {CONFETTI.map((c, i) => (
            <span key={i} style={{ "--x": `${c.x}%`, "--dx": `${c.dx}px`, "--r": `${c.r}deg`, "--d": `${c.d}ms`, "--c": c.c }} />
          ))}
        </div>
        <h2 id="run-title">Session complete!</h2>
        <p>Here&apos;s what this run added to your progress.</p>

        <div className="run-stats">
          <div className="run-stat">
            {starRow ? (
              <div className="run-stars" aria-hidden="true">
                {Array.from({ length: starsMax }, (_, i) => (
                  <span key={i} className={i < starsGot ? "" : "dim"} style={{ "--i": i }}>★</span>
                ))}
              </div>
            ) : null}
            <div className="run-stat-val">{starsMax > 0 ? `${starsGot} / ${starsMax}` : "No stars"}</div>
            <div className="run-stat-label">stars collected</div>
          </div>
          <div className="run-stat">
            <div className="run-stat-val">{credits !== null ? `+${creditsAnim}` : "+0"}</div>
            <div className="run-stat-label">XP from credits this run</div>
          </div>
        </div>

        {leveledUp && <div className="run-levelup">Level up! Level {after.level} · {after.title}</div>}

        <div className="run-level">
          <LevelCard xp={state.xpNow} compact animateFrom={leveledUp ? null : state.xpBefore} />
          <div className="small faint" style={{ marginTop: 6 }}>
            {`${formatXp(after.toNext)} XP to Level ${after.level + 1}`}
          </div>
        </div>

        {state.newBadges.length > 0 && (
          <>
            <div className="run-section-label">New badges</div>
            <div className="run-badges">
              {state.newBadges.map((b, i) => (
                <span key={b.id} className="run-badge" style={{ "--i": i }} title={b.rule}>{b.icon} {b.name}</span>
              ))}
            </div>
          </>
        )}

        <button ref={closeRef} type="button" className="btn btn-primary" onClick={() => setOpen(false)}>
          View full report
        </button>
      </div>
    </div>
  );
}
