/**
 * ui.jsx — small shared UI kit for the PrepAIred app shell and insight pages.
 * Icons are inline SVG (no emoji, no icon dependency); charts are plain SVG so no chart library is needed.
 */
import { useCallback, useEffect, useId, useRef, useState } from "react";

const ICONS = {
  home: <><path d="M3 11.5 12 3l9 8.5" /><path d="M5 10v10h5v-6h4v6h5V10" /></>,
  play: <path d="M6 4l14 8-14 8V4z" />,
  target: <><circle cx="12" cy="12" r="9" /><circle cx="12" cy="12" r="5" /><circle cx="12" cy="12" r="1" /></>,
  chart: <><path d="M4 20V10" /><path d="M10 20V4" /><path d="M16 20v-7" /><path d="M22 20H2" /></>,
  cards: <><path d="M12 2 2 7l10 5 10-5-10-5z" /><path d="M2 17l10 5 10-5" /><path d="M2 12l10 5 10-5" /></>,
  book: <><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20" /><path d="M4 19.5A2.5 2.5 0 0 0 6.5 22H20V2H6.5A2.5 2.5 0 0 0 4 4.5v15z" /></>,
  user: <><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2" /><circle cx="12" cy="7" r="4" /></>,
  logout: <><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" /><path d="m16 17 5-5-5-5" /><path d="M21 12H9" /></>,
  clock: <><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" /></>,
  mic: <><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z" /><path d="M19 10v2a7 7 0 0 1-14 0v-2" /><path d="M12 19v3" /></>,
  code: <><path d="m16 18 6-6-6-6" /><path d="m8 6-6 6 6 6" /></>,
  flame: <path d="M12 2c1 4 5 5.5 5 10a5 5 0 0 1-10 0c0-2 1-3 2-4 0 2 1 3 2 3 0-3-1-5 1-9z" />,
  check: <path d="M20 6 9 17l-5-5" />,
  alert: <><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z" /><path d="M12 9v4" /><path d="M12 17h.01" /></>,
  arrow: <><path d="M5 12h14" /><path d="m12 5 7 7-7 7" /></>,
  refresh: <><path d="M21 4v6h-6" /><path d="M3 20v-6h6" /><path d="M3.5 9a9 9 0 0 1 14.9-3.4L21 10" /><path d="M3 14l2.6 4.4A9 9 0 0 0 20.5 15" /></>,
  compare: <><circle cx="18" cy="18" r="3" /><circle cx="6" cy="6" r="3" /><path d="M13 6h3a2 2 0 0 1 2 2v7" /><path d="M6 9v12" /></>,
  calendar: <><rect x="3" y="4" width="18" height="18" rx="2" /><path d="M16 2v4" /><path d="M8 2v4" /><path d="M3 10h18" /></>,
  sun: <><circle cx="12" cy="12" r="4" /><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" /></>,
  moon: <path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z" />,
  up: <><path d="m23 6-9.5 9.5-5-5L1 18" /><path d="M17 6h6v6" /></>,
  down: <><path d="m23 18-9.5-9.5-5 5L1 6" /><path d="M17 18h6v-6" /></>,
  x: <path d="M18 6 6 18M6 6l12 12" />,
  stop: <rect x="6" y="6" width="12" height="12" rx="1.5" />,
  info: <><circle cx="12" cy="12" r="9" /><path d="M12 16v-4" /><path d="M12 8h.01" /></>,
  skip: <><path d="M5 4l10 8-10 8V4z" /><path d="M19 5v14" /></>,
  bulb: <><path d="M9 18h6" /><path d="M10 22h4" /><path d="M12 2a7 7 0 0 0-4 12.7c.6.5 1 1.2 1 2V17h6v-.3c0-.8.4-1.5 1-2A7 7 0 0 0 12 2z" /></>,
  list: <><path d="M8 6h13M8 12h13M8 18h13" /><path d="M3 6h.01M3 12h.01M3 18h.01" /></>,
  flip: <><path d="M3 12a9 9 0 0 1 15-6.7L21 8" /><path d="M21 3v5h-5" /><path d="M21 12a9 9 0 0 1-15 6.7L3 16" /><path d="M3 21v-5h5" /></>,
  bookmark: <path d="M6 3h12a1 1 0 0 1 1 1v17l-7-4-7 4V4a1 1 0 0 1 1-1z" />,
  bookmarkFilled: <path d="M6 3h12a1 1 0 0 1 1 1v17l-7-4-7 4V4a1 1 0 0 1 1-1z" fill="currentColor" />,
  volume: <><path d="M4 9v6h4l5 4V5L8 9H4z" /><path d="M16.5 8.5a5 5 0 0 1 0 7" /></>,
  trophy: <><path d="M8 21h8" /><path d="M12 17v4" /><path d="M7 4h10v5a5 5 0 0 1-10 0V4z" /><path d="M17 5h3v2a3 3 0 0 1-3 3" /><path d="M7 5H4v2a3 3 0 0 0 3 3" /></>,
  gamepad: <><rect x="2" y="7" width="20" height="11" rx="5" /><path d="M7 11v3" /><path d="M5.5 12.5h3" /><circle cx="16" cy="11.5" r=".8" /><circle cx="18" cy="13.5" r=".8" /></>,
};

export function Icon({ name, size = 18, className = "", title }) {
  const body = ICONS[name];
  if (!body) return null;
  return (
    <svg
      className={`icon ${className}`}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden={title ? undefined : true}
      role={title ? "img" : undefined}
    >
      {title && <title>{title}</title>}
      {body}
    </svg>
  );
}

/* ── formatting helpers ─────────────────────────────────────────────── */
export const pct = (v, digits = 0) => (v === null || v === undefined || Number.isNaN(v) ? "—" : `${(v * 100).toFixed(digits)}%`);

export function formatDate(iso, opts = { month: "short", day: "numeric" }) {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "—" : d.toLocaleDateString(undefined, opts);
}

export function formatDateTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "—" : d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

export const BAND_META = {
  strong: { label: "Strong", tone: "success" },
  developing: { label: "Developing", tone: "warn" },
  needs_work: { label: "Needs work", tone: "danger" },
  unknown: { label: "No data", tone: "neutral" },
};

const DIFFICULTY_ACTION_ICON = { Harder: "↑", Easier: "↓", Same: "→", Baseline: "🧭", "Baseline->RL": "🧭" };
const DIFFICULTY_ACTION_LABEL = { Harder: "Harder", Easier: "Easier", Same: "Same", Baseline: "Baseline", "Baseline->RL": "Baseline complete" };

/**
 * Turns the orchestrator's real difficulty-decision reason string (from
 * `_adapt_difficulty`/`HybridOrchestrator.suggest`, e.g. "PPO: Harder —
 * score=0.91, avg=0.78") into a short, human-readable badge -- same
 * underlying signal, just not raw code-speak. Never adds a justification
 * the backend didn't actually report.
 */
export function formatDifficultyReason(action, reason) {
  const icon = DIFFICULTY_ACTION_ICON[action] || "•";
  const label = DIFFICULTY_ACTION_LABEL[action] || action || "Adapting";
  let text = String(reason || "").trim();
  text = text.replace(/^(PPO|Non-RL Recovery(?:\s*\[[^\]]*\])?)\s*:\s*/i, "");
  text = text.replace(new RegExp(`^${(action || "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\s*[—-]\\s*`, "i"), "");
  text = text.replace(/score=([\d.]+)/i, (_, v) => `score ${Math.round(parseFloat(v) * 100)}%`);
  text = text.replace(/avg=([\d.]+)/i, (_, v) => `trend ${Math.round(parseFloat(v) * 100)}%`);
  return { icon, label, detail: text };
}

const SCORING_STAGE_ORDER = ["transcribing", "scoring", "feedback"];
const SCORING_STAGE_LABEL = { transcribing: "Transcribing", scoring: "Scoring concepts", feedback: "Writing feedback" };

/**
 * Staged "what's happening" indicator shown instead of a plain spinner while
 * an answer is being processed. `stage` is one of "transcribing"/"scoring"/
 * "feedback" (see InterviewRoom.jsx's processingStage) -- stages before it
 * show as done, the current one as active, later ones as pending. This is an
 * indicative sequence grounded in the real pipeline order (STT, then the
 * evaluator, then Qwen feedback), not a literal backend progress feed.
 */
export function ScoringStages({ stage }) {
  if (!stage) return null;
  const activeIdx = SCORING_STAGE_ORDER.indexOf(stage);
  return (
    <div className="scoring-stages" role="status" aria-live="polite">
      {SCORING_STAGE_ORDER.map((key, i) => (
        <span key={key} className={`scoring-stage ${i < activeIdx ? "done" : i === activeIdx ? "active" : "pending"}`}>
          {i < activeIdx ? "✓" : i === activeIdx ? <span className="spinner" style={{ width: 10, height: 10 }} /> : "·"}
          {" "}{SCORING_STAGE_LABEL[key]}
        </span>
      ))}
    </div>
  );
}

export function tzOffsetMinutes() {
  return -new Date().getTimezoneOffset();
}

/* ── data loading hook ──────────────────────────────────────────────── */
export function useAsync(loader, deps) {
  const [state, setState] = useState({ loading: true, data: null, error: null });
  const loaderRef = useRef(loader);
  loaderRef.current = loader;
  const run = useCallback(() => {
    let cancelled = false;
    setState((s) => ({ ...s, loading: true, error: null }));
    Promise.resolve()
      .then(() => loaderRef.current())
      .then((data) => { if (!cancelled) setState({ loading: false, data, error: null }); })
      .catch((error) => { if (!cancelled) setState({ loading: false, data: null, error }); });
    return () => { cancelled = true; };
  }, []);
  useEffect(() => run(), deps);
  return { ...state, reload: run };
}

/* ── small presentational components ────────────────────────────────── */
export function Badge({ tone = "neutral", children, title }) {
  return <span className={`pill pill-${tone}`} title={title}>{children}</span>;
}

export function Skeleton({ height = 16, width = "100%", style }) {
  return <span className="sk" style={{ height, width, ...style }} aria-hidden="true" />;
}

export function EmptyState({ icon = "info", title, children, action }) {
  return (
    <div className="empty">
      <span className="empty-icon"><Icon name={icon} size={22} /></span>
      <h4>{title}</h4>
      {children && <p>{children}</p>}
      {action}
    </div>
  );
}

export function ErrorState({ error, onRetry, what = "this data" }) {
  const message = (error && error.message) || "Request failed";
  const offline = /failed to fetch|network/i.test(message);
  return (
    <div className="empty empty-error" role="alert">
      <span className="empty-icon"><Icon name="alert" size={22} /></span>
      <h4>Could not load {what}</h4>
      <p>{offline ? "The backend is not reachable on port 8000. Start it and try again." : message}</p>
      {onRetry && <button type="button" className="btn btn-ghost btn-sm" onClick={onRetry}><Icon name="refresh" size={14} /> Retry</button>}
    </div>
  );
}

export function Meter({ value, tone, label, height = 8, className = "" }) {
  const w = Math.max(0, Math.min(1, value ?? 0)) * 100;
  return (
    <div className={`meter ${className}`} style={{ height }} role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(w)} aria-label={label}>
      <span className={`meter-fill tone-${tone || "accent"}`} style={{ width: `${w}%` }} />
    </div>
  );
}

/* ── charts ─────────────────────────────────────────────────────────── */

/**
 * Trailing moving average over up to `window` preceding real points (fewer at
 * the start). `null`/`undefined` entries are skipped rather than treated as
 * 0, so a gap never drags the average down -- it is a smoothing transform of
 * the real values only, never a fabricated one.
 */
export function movingAverage(values, window = 3) {
  return values.map((_, i) => {
    const slice = values.slice(Math.max(0, i - window + 1), i + 1).filter((v) => v !== null && v !== undefined);
    if (!slice.length) return null;
    return slice.reduce((a, b) => a + b, 0) / slice.length;
  });
}

/**
 * LineChart — points: [{ label, value (0..yMax or null), detail? }]. `value: null`
 * (no scored answer for that slot) renders as a grey gap -- no line segment
 * bridges it and no score is implied -- instead of silently drawing a 0.
 * Draws the evaluator band boundaries (0.40 / 0.60) when `bands` is true.
 *
 * `secondary` (optional): a second overlay series, same point shape,
 * pre-normalized to the same 0..yMax domain by the caller, drawn as a dashed
 * line with its own dot color (e.g. a moving average, or a difficulty track).
 * `onPointClick(index, point)` (optional): makes each real (non-null) primary
 * point a keyboard-reachable button.
 * `yMax` (default 1): the top of the y-domain -- raw values (e.g. credits)
 * use a `yMax` above 1 instead of the default 0..1 score ratio.
 * `tickLabel`/`valueLabel` (optional): format a y-axis tick / a point's value
 * for its tooltip and aria-label; default to the 0..1 score-as-percent
 * formatting every existing caller relies on.
 */
export function LineChart({
  points, secondary, height = 200, ariaLabel = "Score trend", bands = true, onPointClick,
  yMax = 1, tickLabel = (t) => Math.round(t * 100), valueLabel = (v) => `${Math.round((v / yMax) * 100)}%`,
}) {
  const areaGradientId = `chart-area-fade-${useId()}`;
  const W = 640, H = height, padL = 38, padR = 14, padT = 12, padB = 26;
  const n = points.length;
  if (!n) return null;
  const x = (i) => padL + (n === 1 ? (W - padL - padR) / 2 : (i * (W - padL - padR)) / (n - 1));
  const y = (v) => padT + (1 - Math.max(0, Math.min(1, v / yMax))) * (H - padT - padB);
  const hasValue = (p) => p && p.value !== null && p.value !== undefined && !Number.isNaN(p.value);

  // Break the primary line/area into segments at any gap so a missing point
  // never draws as a drop to 0.
  const segments = [];
  let current = [];
  points.forEach((p, i) => {
    if (hasValue(p)) current.push(i);
    else if (current.length) { segments.push(current); current = []; }
  });
  if (current.length) segments.push(current);
  const pathFor = (idxs) => idxs.map((i, k) => `${k ? "L" : "M"}${x(i).toFixed(1)},${y(points[i].value).toFixed(1)}`).join(" ");
  const linePaths = segments.filter((s) => s.length > 1).map(pathFor);
  const areaPaths = segments.filter((s) => s.length > 1).map((idxs) =>
    `${pathFor(idxs)} L${x(idxs[idxs.length - 1]).toFixed(1)},${y(0)} L${x(idxs[0]).toFixed(1)},${y(0)} Z`);

  let secPaths = [];
  if (secondary) {
    const secSegments = [];
    let secCurrent = [];
    secondary.forEach((p, i) => {
      if (hasValue(p)) secCurrent.push(i);
      else if (secCurrent.length) { secSegments.push(secCurrent); secCurrent = []; }
    });
    if (secCurrent.length) secSegments.push(secCurrent);
    secPaths = secSegments.filter((s) => s.length > 1)
      .map((idxs) => idxs.map((i, k) => `${k ? "L" : "M"}${x(i).toFixed(1)},${y(secondary[i].value).toFixed(1)}`).join(" "));
  }

  const ticks = [0, 0.25, 0.5, 0.75, 1];
  const labelEvery = Math.max(1, Math.ceil(n / 7));
  return (
    <svg className="chart" viewBox={`0 0 ${W} ${H}`} role="img" aria-label={ariaLabel} preserveAspectRatio="none">
      <defs>
        <linearGradient id={areaGradientId} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" style={{ stopColor: "var(--accent)", stopOpacity: 0.32 }} />
          <stop offset="100%" style={{ stopColor: "var(--accent)", stopOpacity: 0 }} />
        </linearGradient>
      </defs>
      {ticks.map((t) => (
        <g key={t}>
          <line x1={padL} x2={W - padR} y1={y(t * yMax)} y2={y(t * yMax)} className="gl" />
          <text x={padL - 8} y={y(t * yMax) + 4} className="axis" textAnchor="end">{tickLabel(t * yMax)}</text>
        </g>
      ))}
      {bands && [0.4, 0.6].map((t) => (
        <line key={t} x1={padL} x2={W - padR} y1={y(t)} y2={y(t)} className="band" />
      ))}
      {areaPaths.map((d, i) => <path key={`area-${i}`} d={d} className="area" fill={`url(#${areaGradientId})`} />)}
      {linePaths.map((d, i) => <path key={`line-${i}`} d={d} className="line" />)}
      {secPaths.map((d, i) => <path key={`sline-${i}`} d={d} className="line line-secondary" />)}
      {secondary && secondary.map((p, i) => !hasValue(p) ? null : (
        <circle key={`sec-${i}`} cx={x(i)} cy={y(p.value)} r={2.4} className="dot dot-secondary">
          <title>{`${p.label}: ${p.detail || valueLabel(p.value)}`}</title>
        </circle>
      ))}
      {points.map((p, i) => {
        const missing = !hasValue(p);
        const clickable = !!onPointClick && !missing;
        return (
          <g key={i}>
            <circle
              cx={x(i)} cy={missing ? y(0) : y(p.value)} r={n > 30 ? 2.6 : 4}
              className={`dot${missing ? " dot-missing" : ""}${clickable ? " dot-clickable" : ""}`}
              onClick={clickable ? () => onPointClick(i, p) : undefined}
              onKeyDown={clickable ? (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onPointClick(i, p); } } : undefined}
              tabIndex={clickable ? 0 : undefined}
              role={clickable ? "button" : undefined}
              aria-label={clickable ? `${p.label}: ${valueLabel(p.value)}${p.detail ? `, ${p.detail}` : ""}. Activate to view this question.` : undefined}
            >
              <title>{missing ? `${p.label}: no scored answer` : `${p.label}: ${valueLabel(p.value)}${p.detail ? ` — ${p.detail}` : ""}`}</title>
            </circle>
            {i % labelEvery === 0 && (
              <text x={x(i)} y={H - 8} className="axis" textAnchor="middle">{p.label}</text>
            )}
          </g>
        );
      })}
    </svg>
  );
}

/**
 * Animates a displayed number counting up from 0 to `value` once, on mount or
 * whenever `value` changes (e.g. when dashboard data finishes loading).
 * Purely a presentation effect -- never changes the underlying value. Respects
 * prefers-reduced-motion by jumping straight to the final value.
 */
export function useCountUp(value, { duration = 700, decimals = 0, delay = 0 } = {}) {
  const [display, setDisplay] = useState(0);
  const prevRef = useRef(0);

  useEffect(() => {
    const target = typeof value === "number" && !Number.isNaN(value) ? value : 0;
    const reduceMotion = typeof window !== "undefined"
      && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    if (reduceMotion) {
      setDisplay(target);
      prevRef.current = target;
      return;
    }
    const start = prevRef.current;
    let startTime = null;
    let frame;
    let delayTimer;
    const tick = (now) => {
      if (startTime === null) startTime = now;
      const t = Math.min(1, (now - startTime) / duration);
      const eased = 1 - Math.pow(1 - t, 3); // ease-out-cubic
      setDisplay(start + (target - start) * eased);
      if (t < 1) frame = requestAnimationFrame(tick);
      else prevRef.current = target;
    };
    // Optional start delay (ms) lets staged reveals count up in sequence;
    // the default of 0 keeps the original behaviour.
    if (delay > 0) delayTimer = setTimeout(() => { frame = requestAnimationFrame(tick); }, delay);
    else frame = requestAnimationFrame(tick);
    return () => { clearTimeout(delayTimer); cancelAnimationFrame(frame); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);

  // toFixed's trailing zero (e.g. "0.0", "23.5") is the point when decimals>0 --
  // converting back to a Number here would silently strip it (Number("0.0")
  // === 0, rendering as "0" instead of "0.0"), so this returns a formatted
  // string in that case rather than a plain number.
  return decimals > 0 ? display.toFixed(decimals) : Math.round(display);
}

/** Dots showing the last few outcomes of a concept: c = covered, m = missing. */
export function OutcomeDots({ recent }) {
  if (!recent?.length) return null;
  return (
    <span className="dots" aria-label={`Recent outcomes: ${recent.map((r) => (r === "c" ? "covered" : "missed")).join(", ")}`}>
      {recent.map((r, i) => <span key={i} className={`dot-${r}`} />)}
    </span>
  );
}
