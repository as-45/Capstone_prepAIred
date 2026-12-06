import { useContext, useEffect, useMemo, useState } from "react";
import Sparkline from "./Sparkline";
import TopicRadar from "./TopicRadar";
import "./viz.css";
import { LevelCard } from "./GameWidgets";
import { useFocusMode } from "./game";
import { SessionContext } from "./contexts";
import Shell from "./Shell";
import { api } from "./api";
import { startPractice, repeatLastSetup } from "./practice";
import {
  BAND_META, Badge, EmptyState, ErrorState, Icon, LineChart, Meter, Skeleton,
  formatDate, movingAverage, pct, tzOffsetMinutes, useAsync, useCountUp,
} from "./ui";
import StreakCalendar from "./StreakCalendar";
import plannerCalendarImg from "./assets/planner-calendar.png";
import { C_TOPICS, DSA_TOPICS } from "./TopicSelector";
import "./Dashboard.css";

const GOAL_KEY = (cid) => `prepaired.goal.${cid}`;
const PLAN_KEY = (cid) => `prepaired.plan.${cid}`;

function readJSON(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    return raw ? JSON.parse(raw) : fallback;
  } catch {
    return fallback;
  }
}
function writeJSON(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* storage unavailable */ }
}

/** 1 decimal only when the value actually needs it (credits can be .5-fractional). */
function formatCredits(n) {
  const v = Number(n) || 0;
  return Number.isInteger(v) ? String(v) : v.toFixed(1);
}

function greeting(name) {
  const h = new Date().getHours();
  const part = h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
  const first = (name || "").trim().split(/\s+/)[0];
  return first ? `${part}, ${first}` : part;
}

/** Topics and pinned questions for "Practice weak areas", derived only from measured data. */
export function weakAreaTargets(data) {
  const topics = [];
  const questionIds = [];
  (data?.topics || [])
    .filter((t) => t.band === "needs_work" && t.attempts >= 2)
    .slice(0, 3)
    .forEach((t) => topics.push(t.topic));
  (data?.declining_topics || []).forEach((t) => { if (!topics.includes(t.topic)) topics.push(t.topic); });
  (data?.revise_first || []).forEach((c) => {
    if (c.topic && !topics.includes(c.topic)) topics.push(c.topic);
    const q = c.related_questions?.[0]?.question_id;
    if (q && !questionIds.includes(q)) questionIds.push(q);
  });
  return { topics: topics.slice(0, 4), questionIds: questionIds.slice(0, 4) };
}

const TOPIC_LABEL = Object.fromEntries([...C_TOPICS, ...DSA_TOPICS].map((t) => [t.id, t.label]));
const topicName = (id) => TOPIC_LABEL[id] || String(id).replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
const topicSetLabel = (topics) => (topics && topics.length ? topics.map(topicName).join(" + ") : "No topics recorded");
const CREDIT_LEVEL_TONE = { Beginner: "warn", Medium: "accent", Pro: "success" };

function Kpi({ icon, label, value, suffix = "", decimals = 0, sub, children }) {
  const isNumeric = typeof value === "number" && !Number.isNaN(value);
  const animated = useCountUp(isNumeric ? value : 0, { decimals });
  return (
    <div className="panel kpi">
      <div className="kpi-label"><Icon name={icon} size={16} />{label}</div>
      <div className="kpi-value">{isNumeric ? `${animated}${suffix}` : value}</div>
      {sub && <div className="kpi-sub">{sub}</div>}
      {children}
    </div>
  );
}

function TopicBars({ items, empty }) {
  if (!items.length) return <p className="small faint">{empty}</p>;
  return (
    <div>
      {items.map((t) => {
        const meta = BAND_META[t.band] || BAND_META.unknown;
        return (
          <div className="topic-bar" key={t.topic}>
            <span className="name" title={t.label}>{t.label}</span>
            <Meter value={t.avg_score} tone={meta.tone} label={`${t.label} average`} className={t.low_data ? "hatch" : ""} />
            <span className="val">
              {pct(t.avg_score)} <span className="faint">· {t.attempts}×{t.low_data ? " low data" : ""}</span>
            </span>
          </div>
        );
      })}
    </div>
  );
}

function PrepPlan({ plan, onChange, topics }) {
  const update = (patch) => onChange({ ...plan, ...patch });

  const daysLeft = plan.date ? Math.ceil((new Date(plan.date + "T23:59:59") - new Date()) / 86400000) : null;
  const focus = topics.filter((t) => t.band !== "strong").sort((a, b) => (a.avg_score ?? 1) - (b.avg_score ?? 1));

  const weeks = useMemo(() => {
    if (daysLeft === null || daysLeft < 1 || !focus.length) return [];
    const nWeeks = Math.min(6, Math.max(1, Math.ceil(daysLeft / 7)));
    const perWeek = Math.ceil(focus.length / nWeeks);
    return Array.from({ length: nWeeks }, (_, i) => focus.slice(i * perWeek, (i + 1) * perWeek)).filter((w) => w.length);
  }, [daysLeft, focus]);

  return (
    <section className="panel" aria-labelledby="plan-h">
      <div className="panel-head">
        <div>
          <h3 id="plan-h">Preparation planner</h3>
          <p>Rule-based suggestion from your measured topic averages. It is not a prediction of interview results.</p>
        </div>
        <img src={plannerCalendarImg} alt="" width={44} height={38} style={{ objectFit: "contain", flexShrink: 0 }} />
      </div>
      <div className="row wrap" style={{ marginBottom: 12 }}>
        <label className="small muted" htmlFor="plan-date">Interview date</label>
        <input id="plan-date" className="field" type="date" value={plan.date} min={new Date().toISOString().slice(0, 10)}
          onChange={(e) => update({ date: e.target.value })} />
        <label className="small muted" htmlFor="plan-min">Minutes per day</label>
        <select id="plan-min" className="select" value={plan.minutes} onChange={(e) => update({ minutes: Number(e.target.value) })}>
          {[15, 30, 45, 60, 90].map((m) => <option key={m} value={m}>{m}</option>)}
        </select>
      </div>
      {daysLeft === null && <p className="small faint">Add a target date to get a week-by-week focus order.</p>}
      {daysLeft !== null && daysLeft < 1 && <p className="small faint">That date has passed. Pick a future date.</p>}
      {daysLeft !== null && daysLeft >= 1 && !focus.length && (
        <p className="small faint">No weak or developing topics are measured yet. Complete more answers to build a plan.</p>
      )}
      {weeks.length > 0 && (
        <div className="stack" style={{ gap: 10 }}>
          <p className="small muted">{daysLeft} days left. About {Math.round((plan.minutes * 7) / 60 * 10) / 10} h of practice per week at {plan.minutes} min/day.</p>
          {weeks.map((w, i) => (
            <div key={i} className="step-card">
              <span className="icon-wrap"><Icon name="target" size={16} /></span>
              <div>
                <h4>Week {i + 1}</h4>
                <p>Focus: {w.map((t) => `${t.label} (${pct(t.avg_score)})`).join(", ")}. Finish with one pass over your most-missed concepts.</p>
              </div>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

export default function Dashboard({ navigate }) {
  const { candidate, setSession } = useContext(SessionContext);
  const cid = candidate?.id;
  const [focusMode] = useFocusMode();
  const { loading, data, error, reload } = useAsync(() => api.getDashboard(cid, tzOffsetMinutes()), [cid]);
  const [busy, setBusy] = useState("");
  const [actionError, setActionError] = useState("");
  const [goal, setGoal] = useState(() => readJSON(GOAL_KEY(cid), 3));
  const [plan, setPlan] = useState(() => readJSON(PLAN_KEY(cid), { date: "", minutes: 30 }));

  // Server-synced goal/plan (Feature 5): the API is the source of truth once it answers;
  // localStorage (seeded above for instant render) remains the offline fallback/cache if the
  // API call fails, and is kept in sync on every change so a later offline load still works.
  useEffect(() => {
    if (!cid) return;
    api.getStudyGoal(cid).then((g) => {
      if (!g) return;
      if (g.target_date || g.minutes_per_day) {
        setPlan((p) => ({ date: g.target_date || p.date, minutes: g.minutes_per_day || p.minutes }));
      }
      if (g.plan?.weeklyGoal) setGoal(g.plan.weeklyGoal);
    }).catch(() => { /* offline fallback already seeded from localStorage */ });
  }, [cid]);

  const persistGoalPlan = (nextGoal, nextPlan) => {
    writeJSON(GOAL_KEY(cid), nextGoal);
    writeJSON(PLAN_KEY(cid), nextPlan);
    api.saveStudyGoal(cid, {
      target_date: nextPlan.date || "",
      minutes_per_day: nextPlan.minutes || 30,
      plan: { weeklyGoal: nextGoal },
    }).catch(() => { /* localStorage above already has it; sync retried on next change/load */ });
  };

  const setGoalValue = (n) => { const v = Math.max(1, Math.min(14, n)); setGoal(v); persistGoalPlan(v, plan); };
  const updatePlan = (nextPlan) => { setPlan(nextPlan); persistGoalPlan(goal, nextPlan); };

  const launch = async (label, fn) => {
    setBusy(label); setActionError("");
    try {
      const created = await fn();
      setSession(created);
      navigate("interview");
    } catch (e) {
      setActionError(e.message || "Could not start the session.");
    } finally {
      setBusy("");
    }
  };

  // Nice round ceiling for the credit-trend y-axis (min 4, next multiple of 4
  // above the highest session's earned credits) -- credits are an unbounded
  // count, not a 0..1 ratio like the score trend, so they need their own scale.
  // A multiple of 4 keeps every quarter-tick (0/25/50/75/100%) a whole number.
  // Session-wise credits for the KPI: the most recent answered session (0 for a
  // new candidate), with a Beginner/Medium/Pro level whose thresholds the
  // backend derives from that session's own maximum (5 x questions selected).
  const lastCredits = data?.last_session_credits || { credits_earned: 0, max_credits: 0, session_id: null, level: null, thresholds: [] };

  // Credit-trend filter: "all" or one exact set of topics. Sessions that chose
  // the same set of topics (in any order) are grouped under one entry.
  const [creditTopicKey, setCreditTopicKey] = useState("all");
  const creditTopicOptions = useMemo(() => {
    const groups = new Map();
    for (const p of data?.credit_trend || []) {
      const key = p.topic_key ?? (p.topics || []).join("|");
      const g = groups.get(key) || { key, topics: p.topics || [], count: 0 };
      g.count += 1;
      groups.set(key, g);
    }
    return [...groups.values()];
  }, [data]);
  const creditPoints = useMemo(() => {
    const all = (data?.credit_trend || []).map((p, i) => ({ ...p, n: i + 1 }));
    if (creditTopicKey === "all") return all;
    return all.filter((p) => (p.topic_key ?? (p.topics || []).join("|")) === creditTopicKey);
  }, [data, creditTopicKey]);
  useEffect(() => {
    if (creditTopicKey !== "all" && !creditTopicOptions.some((o) => o.key === creditTopicKey)) setCreditTopicKey("all");
  }, [creditTopicOptions, creditTopicKey]);

  const creditYMax = useMemo(() => {
    const vals = creditPoints.map((p) => Math.max(p.credits_earned || 0, p.session_max_credits || 0));
    const max = vals.length ? Math.max(...vals) : 0;
    return Math.max(4, Math.ceil(max / 4) * 4);
  }, [creditPoints]);

  const targets = useMemo(() => weakAreaTargets(data), [data]);
  const canPractice = targets.topics.length > 0;
  const hasHistory = !!data?.has_history;

  // The single highest-priority recommendation, grounded in the same
  // measured weak-topic/most-missed-concept data as "Practice weak areas" --
  // not a separate estimate. Hidden entirely (no filler) until there is a
  // real weak area to recommend.
  const recommended = useMemo(() => {
    if (!data || !targets.topics.length) return null;
    const topic = targets.topics[0];
    const topicLabel = topic.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
    const missedCount = (data.revise_first || []).filter((c) => c.topic === topic).length;
    return { topicLabel, missedCount };
  }, [data, targets]);

  const onContinue = () => launch("continue", () => repeatLastSetup({ candidate, config: data.last_session_config }));
  const onPracticeWeak = () => launch("weak", () => startPractice({ candidate, topics: targets.topics, focusQuestionIds: targets.questionIds }));

  const runStep = (step) => {
    if (step.kind === "practice_topics") {
      return launch("step", () => startPractice({ candidate, topics: step.topics }));
    }
    if (step.kind === "compare") {
      try { localStorage.setItem("prepaired.compareQ", String(step.question_id)); } catch { /* ignore */ }
      return navigate("analytics");
    }
    if (step.kind === "weakness_map") return navigate("weakness");
    return navigate("topics");
  };

  const actions = (
    <>
      <button type="button" className="btn btn-ghost" onClick={onContinue}
        disabled={!!busy || !data?.last_session_config}
        title={data?.last_session_config ? "Start a new session with the topics of your last one" : "Available after your first session"}>
        {busy === "continue" ? <span className="spinner" /> : <Icon name="refresh" size={16} />} Continue practicing
      </button>
      <button type="button" className="btn btn-ghost" onClick={onPracticeWeak}
        disabled={!!busy || !canPractice}
        title={canPractice ? "Targets your measured weak topics and most-missed concepts" : "Needs at least two scored answers in a topic"}>
        {busy === "weak" ? <span className="spinner" /> : <Icon name="target" size={16} />} Practice weak areas
      </button>
      <button type="button" className="btn btn-primary" onClick={() => navigate("topics")} disabled={!!busy}>
        <Icon name="play" size={16} /> Start interview
      </button>
    </>
  );

  const subtitle = loading
    ? "Loading your progress…"
    : hasHistory
      ? `${data.totals.sessions_with_answers} session${data.totals.sessions_with_answers === 1 ? "" : "s"} with answers · last active ${formatDate(data.streak.last_active, { month: "short", day: "numeric", year: "numeric" })}`
      : "Answer a few questions and your progress will appear here.";

  return (
    <Shell page="dashboard" navigate={navigate} title={greeting(candidate?.name)} subtitle={subtitle} actions={actions}>
      {!loading && data && (
        <div className="dash-hero fade-up">
          {!hasHistory && <span className="dash-hero-badge" aria-hidden="true">🎯</span>}
          <div className="dash-hero-inner">
            <div>
              <h1>
                {hasHistory
                  ? data.week.sessions >= goal
                    ? `${data.week.sessions} session${data.week.sessions === 1 ? "" : "s"} this week`
                    : `${data.week.sessions}/${goal} sessions this week`
                  : "Ready for your first practice session?"}
              </h1>
              <p>
                {hasHistory
                  ? data.week.sessions >= goal
                    ? "Weekly goal reached — keep the streak going."
                    : `${goal - data.week.sessions} more session${goal - data.week.sessions === 1 ? "" : ""} to hit your weekly goal.`
                  : "Answer a few questions and PrepAIred starts adapting to your level."}
              </p>
            </div>
            {hasHistory && <GoalRing value={data.week.sessions} goal={goal} />}
          </div>
        </div>
      )}
      {!loading && data && hasHistory && !focusMode && (
        <button type="button" className="panel level-strip fade-up" onClick={() => navigate("achievements")}
          aria-label="Open achievements" style={{ width: "100%", textAlign: "left", marginBottom: 18, cursor: "pointer", color: "inherit", font: "inherit" }}>
          <LevelCard xp={data.totals?.credits_earned ?? 0} compact />
        </button>
      )}
      {actionError && <div className="toast" role="alert" style={{ marginBottom: 14 }}>{actionError}</div>}
      {error && <div className="panel"><ErrorState error={error} onRetry={reload} what="your dashboard" /></div>}

      {loading && (
        <div className="stack" aria-busy="true" aria-live="polite">
          <div className="grid grid-4">{[0, 1, 2, 3].map((i) => <div key={i} className="panel"><Skeleton height={14} width="50%" /><Skeleton height={30} width="40%" style={{ marginTop: 12 }} /></div>)}</div>
          <div className="panel"><Skeleton height={190} /></div>
        </div>
      )}

      {data && (
        <div className="stack">
          {recommended && (
            <div className="panel recommended-next fade-up" aria-labelledby="rec-h">
              <span className="rec-icon" aria-hidden="true"><Icon name="target" size={22} /></span>
              <div className="rec-body">
                <span className="small muted" id="rec-h">Recommended next</span>
                <h3>
                  {recommended.topicLabel}
                  {recommended.missedCount > 0
                    ? `: ${recommended.missedCount} concept${recommended.missedCount === 1 ? "" : "s"} frequently missed`
                    : ""}
                </h3>
                <p>A focused {plan.minutes}-min drill on gaps measured from your own attempts.</p>
              </div>
            </div>
          )}

          <div className="grid grid-4">
            <div className="fade-up stagger-1">
              <Kpi icon="list" label="Questions attempted" value={data.totals.questions_attempted}
                sub={`${data.totals.primary_attempts} answers · ${data.totals.followups_answered} follow-ups`} />
            </div>
            <div className="fade-up stagger-2">
              <Kpi icon="chart" label="Average score" value={data.totals.avg_score !== null ? Math.round(data.totals.avg_score * 100) : "—"} suffix={data.totals.avg_score !== null ? "%" : ""}
                sub={data.totals.best_score !== null ? `Best answer ${pct(data.totals.best_score)}` : "No scored answers yet"}>
                {data.totals.avg_score !== null && (
                  <Badge tone={BAND_META[bandOf(data.totals.avg_score)].tone}>{BAND_META[bandOf(data.totals.avg_score)].label}</Badge>
                )}
                <Sparkline values={(data.score_trend || []).map((p) => p.avg_score)} max={1} />
              </Kpi>
            </div>
            <div className="fade-up stagger-3">
              <Kpi icon="flame" label="Practice streak"
                value={data.streak.current_days} suffix={data.streak.current_days === 1 ? " day" : " days"}
                sub={`Longest ${data.streak.longest_days} · ${data.week.active_days} active day${data.week.active_days === 1 ? "" : "s"} this week`} />
            </div>
            <div className="fade-up stagger-4">
              <Kpi icon="target" label="Credits earned"
                value={lastCredits.credits_earned ?? 0} decimals={1}
                sub={lastCredits.session_id
                  ? `Last session: of ${formatCredits(lastCredits.max_credits)} possible`
                    + (lastCredits.questions_selected ? ` (${lastCredits.questions_selected} questions × 5)` : "")
                  : "No session yet. Credits from your latest session appear here."}>
                {lastCredits.level && (
                  <div className="credit-level" style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", marginTop: 6 }}>
                    <Badge tone={CREDIT_LEVEL_TONE[lastCredits.level] || "neutral"}>{lastCredits.level}</Badge>
                    <span className="small faint">
                      {(lastCredits.thresholds || []).filter((t) => t.min_credits > 0)
                        .map((t) => `${t.level} from ${formatCredits(t.min_credits)}`).join(" · ")}
                    </span>
                  </div>
                )}
              </Kpi>
            </div>
          </div>

          <div className="grid grid-main">
            <section className="panel fade-up stagger-1" aria-labelledby="trend-h">
              <div className="panel-head">
                <div>
                  <h3 id="trend-h">Score trend</h3>
                  <p>Average validated score per session with answers</p>
                </div>
                {data.recent_vs_earlier && <TrendChip cmp={data.recent_vs_earlier} />}
              </div>
              {data.score_trend.length === 0 ? (
                <EmptyState icon="chart" title="No scored sessions yet"
                  action={<button type="button" className="btn btn-primary btn-sm" onClick={() => navigate("topics")}>Start your first interview</button>}>
                  Scores appear after you answer questions in a session.
                </EmptyState>
              ) : (
                <>
                  <LineChart ariaLabel="Average score per session"
                    points={data.score_trend.map((p) => ({ label: formatDate(p.date), value: p.avg_score, detail: `${p.answered} answer${p.answered === 1 ? "" : "s"}` }))}
                    secondary={data.score_trend.length >= 2
                      ? movingAverage(data.score_trend.map((p) => p.avg_score)).map((v, i) => ({ label: formatDate(data.score_trend[i].date), value: v, detail: "3-session moving average" }))
                      : undefined} />
                  <div className="legend" style={{ marginTop: 8 }}>
                    <span><i />Dashed grey: evaluator “Average” (40%) and “Good” (60%) boundaries</span>
                    {data.score_trend.length >= 2 && <span><i className="legend-dot-accent2" />Dashed teal: 3-session moving average</span>}
                  </div>
                </>
              )}
            </section>

            <section className="panel fade-up stagger-2" aria-labelledby="week-h">
              <div className="panel-head">
                <div><h3 id="week-h">This week</h3><p>Last 7 days, your timezone</p></div>
                <span className="row">
                  <button type="button" className="icon-btn" aria-label="Lower weekly goal" onClick={() => setGoalValue(goal - 1)}>−</button>
                  <button type="button" className="icon-btn" aria-label="Raise weekly goal" onClick={() => setGoalValue(goal + 1)}>+</button>
                </span>
              </div>
              <div className="row-between"><span className="kpi-value">{data.week.sessions}<span className="faint" style={{ fontSize: 16 }}> / {goal}</span></span>
                <span className="small muted">sessions (your goal)</span></div>
              {data.activity_calendar?.length > 0 && (
                <StreakCalendar days={data.activity_calendar} weeksToShow={10} />
              )}
              <p className="small faint" style={{ marginTop: 10 }}>
                {data.week.attempts} answered question{data.week.attempts === 1 ? "" : "s"} this week.
                {data.week.sessions >= goal ? " Goal reached." : ` ${goal - data.week.sessions} more session${goal - data.week.sessions === 1 ? "" : "s"} to reach your goal.`}
              </p>
            </section>
          </div>

          <section className="panel fade-up stagger-2" aria-labelledby="credit-trend-h">
            <div className="panel-head">
              <div>
                <h3 id="credit-trend-h">Credit trend</h3>
                <p>Credits earned per session, on the fixed 5 / 3 / 1.5 / 0 scale</p>
              </div>
              {creditTopicOptions.length > 0 && (
                <select className="select" value={creditTopicKey} onChange={(e) => setCreditTopicKey(e.target.value)}
                  aria-label="Filter credit trend by topics chosen" style={{ maxWidth: 320 }}>
                  <option value="all">All sessions ({(data.credit_trend || []).length})</option>
                  {creditTopicOptions.map((o) => (
                    <option key={o.key} value={o.key}>{topicSetLabel(o.topics)} ({o.count} session{o.count === 1 ? "" : "s"})</option>
                  ))}
                </select>
              )}
            </div>
            {(data.credit_trend || []).length === 0 ? (
              <EmptyState icon="target" title="No credits earned yet"
                action={<button type="button" className="btn btn-primary btn-sm" onClick={() => navigate("topics")}>Start your first interview</button>}>
                Credits appear after you answer questions in a session.
              </EmptyState>
            ) : (
              <>
                <LineChart ariaLabel="Credits earned per session" bands={false} yMax={creditYMax}
                  tickLabel={(v) => formatCredits(v)}
                  valueLabel={(v) => `${formatCredits(v)} credit${v === 1 ? "" : "s"}`}
                  points={creditPoints.map((p) => ({
                    label: String(p.n),
                    value: p.credits_earned,
                    detail: `of ${formatCredits(p.session_max_credits ?? p.max_possible_credits)} possible · ${topicSetLabel(p.topics)}`,
                  }))} />
                <div className="legend" style={{ marginTop: 8 }}>
                  <span><i />X axis: session number{creditTopicKey === "all" ? "" : ` (only sessions with exactly these topics: ${topicSetLabel(creditPoints[0]?.topics)})`} · 5 credits on the first correct try, 3 on the second, 1.5 on the third, 0 after that</span>
                </div>
              </>
            )}
          </section>

          <div className="grid grid-2">
            <section className="panel fade-up stagger-1" aria-labelledby="topics-h">
              <div className="panel-head">
                <div><h3 id="topics-h">Topic strengths and weaknesses</h3><p>Average score per topic. Hatched bars rest on fewer than 3 attempts.</p></div>
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => navigate("analytics")}>Details</button>
              </div>
              {data.topics.length === 0 ? (
                <p className="small faint">Topic results appear after you answer questions.</p>
              ) : (
                <div className="stack" style={{ gap: 14 }}>
                  <TopicRadar topics={data.topics} />
                  <div>
                    <div className="small muted" style={{ marginBottom: 4 }}>Needs attention</div>
                    <TopicBars items={data.topics.filter((t) => t.band === "needs_work").slice(0, 4)} empty="No topic is below the 40% boundary." />
                  </div>
                  <div>
                    <div className="small muted" style={{ marginBottom: 4 }}>Strongest</div>
                    <TopicBars items={[...data.topics].filter((t) => t.band === "strong").sort((a, b) => b.avg_score - a.avg_score).slice(0, 4)} empty="No topic is at or above the 60% boundary yet." />
                  </div>
                </div>
              )}
            </section>

            <section className="panel fade-up stagger-2" aria-labelledby="next-h">
              <div className="panel-head"><div><h3 id="next-h">What to do next</h3><p>Suggested from your stored attempts</p></div></div>
              <div className="stack" style={{ gap: 10 }}>
                {data.next_steps.map((s, i) => (
                  <div key={i} className="step-card">
                    <span className="icon-wrap"><Icon name={s.kind === "weakness_map" ? "target" : s.kind === "compare" ? "compare" : "play"} size={16} /></span>
                    <div className="grow" style={{ flex: 1, minWidth: 0 }}>
                      <h4>{s.title}</h4>
                      <p>{s.detail}</p>
                    </div>
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => runStep(s)} disabled={!!busy} aria-label={`${s.title}: go`}>
                      <Icon name="arrow" size={14} />
                    </button>
                  </div>
                ))}
              </div>
              {data.revise_first.length > 0 && (
                <>
                  <div className="small muted" style={{ margin: "16px 0 6px" }}>Most-missed concepts</div>
                  <div className="list">
                    {data.revise_first.map((c) => (
                      <div className="list-row" key={c.key}>
                        <span className="grow"><span className="row-title clamp-2" style={{ fontWeight: 500 }}>{c.concept}</span>
                          <span className="row-sub">Missed {c.missing} of {c.observations} observations</span></span>
                      </div>
                    ))}
                  </div>
                  <button type="button" className="btn btn-ghost btn-sm" style={{ marginTop: 10 }} onClick={() => navigate("weakness")}>Open Weakness Map</button>
                </>
              )}
            </section>
          </div>

          <div className="grid grid-2">
            <section className="panel fade-up stagger-1" aria-labelledby="recent-h">
              <div className="panel-head"><div><h3 id="recent-h">Recent sessions</h3><p>Newest first</p></div></div>
              {data.recent_sessions.length === 0 ? <p className="small faint">No sessions yet.</p> : (
                <div className="list">
                  {data.recent_sessions.slice(0, 6).map((s) => (
                    <div className="list-row" key={s.id}>
                      <span className="avatar" style={{ width: 30, height: 30, fontSize: 11, background: "var(--surface-2)", color: "var(--text-2)" }}>{s.answered}</span>
                      <span className="grow">
                        <span className="row-title clamp-1">{s.topics.length ? s.topics.map((t) => t.replace(/_/g, " ")).join(", ") : "Mixed topics"}</span>
                        <span className="row-sub">{formatDate(s.created_at, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })} · {s.mode === "demo_rl" ? "Demo interview" : "Standard"} · {s.answered}/{s.planned_questions} answered</span>
                      </span>
                      {s.has_activity
                        ? <Badge tone={BAND_META[bandOf(s.avg_score)].tone}>{pct(s.avg_score)}</Badge>
                        : <Badge tone="neutral">No answers</Badge>}
                    </div>
                  ))}
                </div>
              )}
            </section>

            <div className="fade-up stagger-2"><PrepPlan plan={plan} onChange={updatePlan} topics={data.topics} /></div>
          </div>

          {!hasHistory && (
            <div className="notice"><Icon name="info" size={16} /><span>This dashboard only shows what you have actually answered. Nothing is estimated before your first session.</span></div>
          )}
        </div>
      )}
    </Shell>
  );
}

function bandOf(score) {
  if (score === null || score === undefined) return "unknown";
  return score >= 0.6 ? "strong" : score >= 0.4 ? "developing" : "needs_work";
}

function TrendChip({ cmp }) {
  const up = cmp.delta > 0.005, down = cmp.delta < -0.005;
  return (
    <Badge tone={up ? "success" : down ? "danger" : "neutral"}
      title={`Average of the last ${cmp.recent_sessions} sessions vs the ${cmp.earlier_sessions} before them`}>
      <Icon name={up ? "up" : down ? "down" : "arrow"} size={12} />
      {up ? "+" : ""}{Math.round(cmp.delta * 100)} pts vs earlier
    </Badge>
  );
}

/** Weekly-goal progress ring: sessions this week (real) against the user's own goal. */
function GoalRing({ value = 0, goal = 1, size = 92 }) {
  const r = size / 2 - 7;
  const circ = 2 * Math.PI * r;
  const frac = Math.max(0, Math.min(1, goal > 0 ? value / goal : 0));
  const off = circ * (1 - frac);
  return (
    <div className={`goal-ring${frac >= 1 ? " done" : ""}`} role="img" aria-label={`Weekly goal: ${value} of ${goal} sessions`}>
      <svg width={size} height={size}>
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" strokeWidth="7" className="goal-ring-track" />
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" strokeWidth="7" strokeLinecap="round"
          className="goal-ring-arc" strokeDasharray={circ} strokeDashoffset={off}
          style={{ "--circ": circ }} />
      </svg>
      <div className="goal-ring-center" aria-hidden="true">
        <span className="goal-ring-num">{frac >= 1 ? "✓" : `${Math.round(frac * 100)}`}<span style={{ fontSize: 12 }}>{frac >= 1 ? "" : "%"}</span></span>
        <span className="goal-ring-sub">weekly goal</span>
      </div>
    </div>
  );
}
