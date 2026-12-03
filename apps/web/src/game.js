import { useEffect, useState } from "react";

/**
 * Game layer (display only). Everything here is derived from data the app
 * already stores and already returns from its existing read APIs
 * (dashboard / analytics / report). Nothing here feeds back into scoring,
 * difficulty, question selection or any backend call that changes state.
 *
 *  - XP     = lifetime credits earned (the existing 5 / 3 / 1.5 / 0 credit
 *             scale). Not a new metric -- just the existing one, renamed.
 *  - Levels = fixed, cosmetic thresholds on that XP. A level is a game label,
 *             not a measure of interview skill.
 */

// ── Focus mode (hide all game elements) ──────────────────────────────────
const FOCUS_KEY = "prepaired.focusMode";
const FOCUS_EVENT = "prepaired:focusmode";

function readFocus() {
  try { return localStorage.getItem(FOCUS_KEY) === "1"; } catch { return false; }
}

export function setFocusMode(on) {
  try { localStorage.setItem(FOCUS_KEY, on ? "1" : "0"); } catch { /* ignore */ }
  try { window.dispatchEvent(new CustomEvent(FOCUS_EVENT, { detail: !!on })); } catch { /* ignore */ }
}

/** [focusMode, setFocusMode]; stays in sync across every component using it. */
export function useFocusMode() {
  const [focus, setFocus] = useState(readFocus);
  useEffect(() => {
    const onChange = (e) => setFocus(typeof e?.detail === "boolean" ? e.detail : readFocus());
    window.addEventListener(FOCUS_EVENT, onChange);
    return () => window.removeEventListener(FOCUS_EVENT, onChange);
  }, []);
  return [focus, setFocusMode];
}

// ── Levels ───────────────────────────────────────────────────────────────
const TITLES = [
  "Rookie", "Apprentice", "Debugger", "Problem Solver", "Pointer Pro",
  "Algorithmist", "Systems Thinker", "Code Architect", "Interview Ace", "Grandmaster",
];

/** XP needed to go from `level` to `level + 1` (grows by 5 each level). */
export function xpForNext(level) {
  return 10 + 5 * (level - 1);
}

/** Cumulative XP at which `level` starts (level 1 starts at 0). */
export function levelStart(level) {
  let total = 0;
  for (let l = 1; l < level; l++) total += xpForNext(l);
  return total;
}

export function levelInfo(xpRaw) {
  const xp = Math.max(0, Number(xpRaw) || 0);
  let level = 1;
  while (xp >= levelStart(level + 1) && level < 99) level++;
  const start = levelStart(level);
  const need = xpForNext(level);
  const into = xp - start;
  return {
    xp,
    level,
    title: TITLES[Math.min(level, TITLES.length) - 1],
    into,
    need,
    frac: Math.max(0, Math.min(1, into / need)),
    toNext: Math.max(0, need - into),
  };
}

export function formatXp(v) {
  const n = Math.round((Number(v) || 0) * 10) / 10;
  return Number.isInteger(n) ? String(n) : n.toFixed(1);
}

// ── Run summary: shown once per session report ───────────────────────────
const RUN_SEEN_KEY = "prepaired.runSummarySeen";

export function runSummarySeen(sessionKey) {
  if (!sessionKey) return true;
  try { return (JSON.parse(localStorage.getItem(RUN_SEEN_KEY) || "[]")).includes(String(sessionKey)); } catch { return false; }
}

export function markRunSummarySeen(sessionKey) {
  if (!sessionKey) return;
  try {
    const list = JSON.parse(localStorage.getItem(RUN_SEEN_KEY) || "[]");
    if (!list.includes(String(sessionKey))) list.push(String(sessionKey));
    localStorage.setItem(RUN_SEEN_KEY, JSON.stringify(list.slice(-200)));
  } catch { /* ignore */ }
}

// ── Skill map helpers ────────────────────────────────────────────────────
/** Mastery tier for one topic's stored stats (null = not practiced yet). */
export function masteryOf(t) {
  if (!t || typeof t.avg_score !== "number") return { key: "none", label: "Not tried yet" };
  if (t.band === "strong" && !t.low_data) return { key: "mastered", label: "Mastered" };
  if (t.band === "strong") return { key: "practicing", label: "Strong (few attempts)" };
  if (t.band === "developing") return { key: "practicing", label: "Practicing" };
  return { key: "weak", label: "Needs work" };
}
