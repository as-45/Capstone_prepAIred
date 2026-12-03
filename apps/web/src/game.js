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
 *  - Badges = simple, transparent rules over stored counts (see BADGES).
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

// ── Badges ───────────────────────────────────────────────────────────────
function countAnswerType(analytics, pred) {
  const rows = analytics?.by_answer_type;
  if (!Array.isArray(rows)) return null;
  return rows.filter((r) => pred(String(r.answer_type || ""))).reduce((s, r) => s + (Number(r.attempts) || 0), 0);
}

function attemptsAtOrAbove(dash, level) {
  const rows = Array.isArray(dash?.difficulty) ? dash.difficulty : [];
  return rows.filter((r) => Number(r.level) >= level).reduce((s, r) => s + (Number(r.attempts) || 0), 0);
}

/**
 * Each badge: id, icon, name, rule (plain-language, shown to the user), and
 * `value(dash, analytics)` -> current count (or null if that data isn't
 * available), unlocked when value >= target.
 */
export const BADGES = [
  { id: "first_steps", icon: "🌱", name: "First Steps", target: 1, group: "Practice",
    rule: "Answer questions in your first session", value: (d) => d?.totals?.sessions_with_answers },
  { id: "regular", icon: "📅", name: "Regular", target: 5, group: "Practice",
    rule: "Answer questions in 5 sessions", value: (d) => d?.totals?.sessions_with_answers },
  { id: "dedicated", icon: "🏋️", name: "Dedicated", target: 10, group: "Practice",
    rule: "Answer questions in 10 sessions", value: (d) => d?.totals?.sessions_with_answers },
  { id: "veteran", icon: "🎖️", name: "Veteran", target: 25, group: "Practice",
    rule: "Answer questions in 25 sessions", value: (d) => d?.totals?.sessions_with_answers },
  { id: "q10", icon: "🧠", name: "Curious Mind", target: 10, group: "Practice",
    rule: "Attempt 10 different questions", value: (d) => d?.totals?.questions_attempted },
  { id: "q50", icon: "📚", name: "Question Hunter", target: 50, group: "Practice",
    rule: "Attempt 50 different questions", value: (d) => d?.totals?.questions_attempted },

  { id: "streak3", icon: "🔥", name: "Warming Up", target: 3, group: "Consistency",
    rule: "Practice 3 days in a row", value: (d) => d?.streak?.longest_days },
  { id: "streak7", icon: "⚡", name: "On Fire", target: 7, group: "Consistency",
    rule: "Practice 7 days in a row", value: (d) => d?.streak?.longest_days },
  { id: "streak14", icon: "🌋", name: "Unstoppable", target: 14, group: "Consistency",
    rule: "Practice 14 days in a row", value: (d) => d?.streak?.longest_days },

  { id: "ace", icon: "🎯", name: "Ace Answer", target: 1, group: "Skill",
    rule: "Get an answer scored 90% or higher", value: (d) => (typeof d?.totals?.best_score === "number" ? (d.totals.best_score >= 0.9 ? 1 : 0) : null) },
  { id: "medium", icon: "🧗", name: "Into the Middle", target: 1, group: "Skill",
    rule: "Answer a question at Medium difficulty (level 3) or above", value: (d) => (Array.isArray(d?.difficulty) ? Math.min(1, attemptsAtOrAbove(d, 3)) : null) },
  { id: "hard", icon: "🏔️", name: "Summit Seeker", target: 1, group: "Skill",
    rule: "Answer a question at Hard difficulty (level 4) or above", value: (d) => (Array.isArray(d?.difficulty) ? Math.min(1, attemptsAtOrAbove(d, 4)) : null) },
  { id: "comeback", icon: "🔁", name: "Comeback", target: 1, group: "Skill",
    rule: "Score higher on a retried question than on your first try",
    value: (d) => (Array.isArray(d?.comparable_questions) ? (d.comparable_questions.some((q) => Number(q.delta) > 0) ? 1 : 0) : null) },
  { id: "strong3", icon: "💪", name: "All-Rounder", target: 3, group: "Skill",
    rule: "Reach the Strong band (60%+ average) in 3 topics",
    value: (d) => (Array.isArray(d?.topics) ? d.topics.filter((t) => t.band === "strong").length : null) },

  { id: "explorer", icon: "🧭", name: "Explorer", target: 5, group: "Breadth",
    rule: "Practice 5 different topics", value: (d) => (Array.isArray(d?.topics) ? d.topics.length : null) },
  { id: "coder", icon: "💻", name: "Hello, World", target: 1, group: "Breadth",
    rule: "Submit a coding answer", value: (_d, a) => countAnswerType(a, (t) => t === "code") },
  { id: "coder10", icon: "⌨️", name: "Code Runner", target: 10, group: "Breadth",
    rule: "Submit 10 coding answers", value: (_d, a) => countAnswerType(a, (t) => t === "code") },

  { id: "credits50", icon: "🪙", name: "Credit Collector", target: 50, group: "Credits",
    rule: "Earn 50 credits in total", value: (d) => d?.totals?.credits_earned },
  { id: "credits150", icon: "💰", name: "Credit Hoard", target: 150, group: "Credits",
    rule: "Earn 150 credits in total", value: (d) => d?.totals?.credits_earned },
];

/** Badge status list: [{...badge, current, unlocked, available, frac}]. */
export function computeBadges(dash, analytics) {
  return BADGES.map((b) => {
    let v = null;
    try { v = b.value(dash, analytics); } catch { v = null; }
    const available = typeof v === "number" && !Number.isNaN(v);
    const current = available ? v : 0;
    return {
      ...b,
      current,
      available,
      unlocked: available && current >= b.target,
      frac: available ? Math.max(0, Math.min(1, current / b.target)) : 0,
    };
  });
}

// ── "Seen" badges (per browser, per candidate) ───────────────────────────
// Used only so a badge is celebrated once. Stored in this browser only; on a
// new device badges simply start as "already seen" (see syncSeenBadges).
const SEEN_KEY = (cid) => `prepaired.badgesSeen.${cid}`;

export function readSeenBadges(cid) {
  if (!cid) return null;
  try {
    const raw = localStorage.getItem(SEEN_KEY(cid));
    return raw ? new Set(JSON.parse(raw)) : null;
  } catch { return null; }
}

export function writeSeenBadges(cid, ids) {
  if (!cid) return;
  try { localStorage.setItem(SEEN_KEY(cid), JSON.stringify([...new Set(ids)])); } catch { /* ignore */ }
}

/**
 * Returns badges unlocked but not yet seen, and marks them seen. The first
 * time this runs for a candidate in a browser, everything already unlocked
 * is recorded silently (nothing is "new"), so old badges are never
 * re-celebrated as if just earned.
 */
export function takeNewBadges(cid, badgeStatuses) {
  const unlocked = badgeStatuses.filter((b) => b.unlocked).map((b) => b.id);
  const seen = readSeenBadges(cid);
  if (!seen) {
    writeSeenBadges(cid, unlocked);
    return [];
  }
  const fresh = badgeStatuses.filter((b) => b.unlocked && !seen.has(b.id));
  if (fresh.length) writeSeenBadges(cid, [...seen, ...fresh.map((b) => b.id)]);
  return fresh;
}

/** Records currently-unlocked badges as seen without returning anything (first-run init). */
export function initSeenBadges(cid, badgeStatuses) {
  if (!cid || readSeenBadges(cid)) return;
  writeSeenBadges(cid, badgeStatuses.filter((b) => b.unlocked).map((b) => b.id));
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
