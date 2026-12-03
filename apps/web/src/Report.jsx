import { useState, useEffect, useContext, useRef } from "react";
import { SessionContext } from "./contexts";
import Shell from "./Shell";
import ScoreRing from "./ScoreRing";
import DifficultyStaircase from "./DifficultyStaircase";
import RunSummary from "./RunSummary";
import BookmarkToggle from "./BookmarkToggle";
import { api } from "./api";
import { startPractice } from "./practice";
import { LineChart } from "./ui";
import strengthsBrainImg from "./assets/strengths-brain.png";
import "./Report.css";

// ── Grade / trend colours ─────────────────────────────────────────
const GRADE_COLOR = { A: "var(--success)", B: "var(--accent-2)", C: "var(--warn)", D: "#ff8c4f", F: "var(--danger)" };
const TREND_META  = {
  improving: { icon: "↑", color: "var(--success)", label: "Improving" },
  declining:  { icon: "↓", color: "var(--danger)",  label: "Declining" },
  stable:     { icon: "→", color: "var(--warn)",    label: "Stable"    },
};

// Highlights covered/missing concept phrases inline in a transcript -- green
// for a concept the evaluator reported as covered, red for one it reported
// missing. Only ever highlights a concept phrase that literally appears in
// the text (case/whitespace/hyphen-insensitive); never invents a match.
function highlightConcepts(text, covered = [], missing = []) {
  if (!text) return text;
  const terms = [
    ...(covered || []).filter(Boolean).map((c) => ({ term: String(c), tone: "good" })),
    ...(missing || []).filter(Boolean).map((m) => ({ term: String(m), tone: "bad" })),
  ].sort((a, b) => b.term.length - a.term.length); // longest first: a short term can't eat part of a longer one
  if (!terms.length) return text;

  const claimed = [];
  for (const { term, tone } of terms) {
    const trimmed = term.trim();
    if (trimmed.length < 3) continue; // too short to highlight meaningfully
    const pattern = trimmed.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/[\s-]+/g, "[\\s-]+");
    let re;
    try { re = new RegExp(pattern, "ig"); } catch { continue; }
    let m;
    while ((m = re.exec(text))) {
      const start = m.index, end = start + m[0].length;
      if (!claimed.some((x) => start < x.end && end > x.start)) claimed.push({ start, end, tone });
      if (m[0].length === 0) re.lastIndex++;
    }
  }
  if (!claimed.length) return text;
  claimed.sort((a, b) => a.start - b.start);

  const nodes = [];
  let cursor = 0;
  claimed.forEach((m, i) => {
    if (m.start > cursor) nodes.push(text.slice(cursor, m.start));
    nodes.push(<mark key={i} className={`concept-hl concept-hl-${m.tone}`}>{text.slice(m.start, m.end)}</mark>);
    cursor = m.end;
  });
  if (cursor < text.length) nodes.push(text.slice(cursor));
  return nodes;
}

// Per-question score series, shared by the Overview and Timeline tabs so the
// "score per question" chart is computed the same way in both places.
function buildScorePoints(r) {
  const scores    = r.score_history || r.question_results?.map((q) => q.score) || [];
  const questions = r.question_results || [];
  return scores.map((v, i) => ({
    label: `Q${i + 1}`, value: v,
    detail: questions[i]?.topic ? questions[i].topic.replace(/_/g, " ") : undefined,
  }));
}

// ── Mini score bar (reused everywhere) ───────────────────────────
function MiniBar({ label, value, color }) {
  const pct = Math.round((value ?? 0) * 100);
  return (
    <div className="rpt-bar-row">
      <span className="rpt-bar-label">{label}</span>
      <div className="rpt-bar-track">
        <div className="rpt-bar-fill" style={{ width: `${pct}%`, background: color }} />
      </div>
      <span className="rpt-bar-pct" style={{ color }}>{pct}%</span>
    </div>
  );
}

// ── Main Report page ──────────────────────────────────────────────
export default function Report({ navigate }) {
  const { session, candidate, setSession } = useContext(SessionContext);
  const [report, setReport]   = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError]     = useState(null);
  const [activeTab, setActiveTab] = useState("overview");
  const [bookmarkedIds, setBookmarkedIds] = useState(() => new Set());
  // Set when a Timeline chart point/row is clicked, so the Questions tab can
  // auto-expand and scroll to that exact question; cleared once handled.
  const [focusQIndex, setFocusQIndex] = useState(null);
  const jumpToQuestion = (i) => { setActiveTab("questions"); setFocusQIndex(i); };

  const [retryBusyId, setRetryBusyId] = useState(null);
  const [retryError, setRetryError] = useState({ questionId: null, message: "" });
  const handleRetryQuestion = async (questionId) => {
    setRetryBusyId(questionId); setRetryError({ questionId: null, message: "" });
    try {
      // A focused practice session pinned to start with this question (same
      // mechanism as the Dashboard's "Practice weak areas" -- the API clamps
      // to a minimum of 3 questions, so this is "start with" not "only").
      const created = await startPractice({ candidate, focusQuestionIds: [questionId], numQuestions: 3, durationMinutes: 10 });
      setSession(created);
      navigate("interview");
    } catch (e) {
      setRetryError({ questionId, message: e.message || "Could not start a retry session." });
    } finally {
      setRetryBusyId(null);
    }
  };
  const handleCompareQuestion = (questionId) => {
    try { localStorage.setItem("prepaired.compareQ", String(questionId)); } catch { /* ignore */ }
    navigate("analytics");
  };

  useEffect(() => {
    if (!candidate?.id) return;
    api.getBookmarks(candidate.id)
      .then((d) => setBookmarkedIds(new Set((d?.bookmarks || []).map((b) => String(b.question_id)))))
      .catch(() => {});
  }, [candidate?.id]);

  const toggleBookmark = (questionId, isBookmarked) => {
    setBookmarkedIds((prev) => {
      const next = new Set(prev);
      if (isBookmarked) next.add(String(questionId)); else next.delete(String(questionId));
      return next;
    });
  };

  const fetchReport = () => {
    const id = session?.report_id || session?.id;
    if (!id) {
      setError("No session ID found. Please complete an interview session first.");
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    api.getReport(id)
      .then(data => {
        if (!data || Object.keys(data).length === 0) {
          throw new Error("Report data is empty.");
        }
        setReport(data);
      })
      .catch(err => {
        setError(err.message || "Failed to load session report from server. Please retry.");
      })
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    fetchReport();
  }, [session]);

  if (loading) return <LoadingSkeleton />;

  if (error || !report) {
    return (
      <Shell page="report" navigate={navigate} title="Session report">
        <div className="report-content" style={{ maxWidth: 640, margin: "60px auto" }}>
          <div className="card report-error-card" style={{ padding: "32px", textAlign: "center" }}>
            <div style={{ fontSize: 36, marginBottom: 12 }}>⚠️</div>
            <h2 style={{ fontFamily: "Syne", marginBottom: 8, color: "var(--danger)" }}>Report Unavailable</h2>
            <p style={{ color: "var(--text-2)", marginBottom: 24, lineHeight: 1.5 }}>
              {error || "Failed to load session report from server. Please retry."}
            </p>
            <div style={{ display: "flex", gap: 12, justifyContent: "center" }}>
              <button type="button" className="btn btn-primary" onClick={fetchReport}>
                🔄 Retry Loading
              </button>
              <button type="button" className="btn btn-ghost" onClick={() => navigate?.("topics")}>
                Start New Interview
              </button>
            </div>
          </div>
        </div>
      </Shell>
    );
  }

  const r = report;

  const overallPct = Math.round((r.overall_score || 0) * 100);
  const verdict = overallPct >= 80
    ? { label: "Excellent",       color: "var(--success)", icon: "🏆" }
    : overallPct >= 60
    ? { label: "Good",            color: "var(--accent)",  icon: "⚡" }
    : overallPct >= 40
    ? { label: "Needs Work",      color: "var(--warn)",    icon: "📈" }
    : { label: "Keep Practicing", color: "var(--danger)",  icon: "💪" };

  const tabs = ["overview", "questions", "timeline", "concepts", "behaviour"];

  return (
    <Shell page="report" navigate={navigate} title="Session report" subtitle="Scores and concepts come from the evaluator for this session">
      <div className="report-content" style={{ padding: 0 }}>
        <RunSummary report={r} candidateId={candidate?.id} sessionKey={session?.report_id || session?.id || r.session_id || r.id} />

        {/* ── Hero ─────────────────────────────────────────── */}
        <div className="report-hero card fade-up">
          <div className="hero-left">
            <div className="badge badge-accent" style={{ marginBottom: 14 }}>Interview Complete</div>
            <h1>Your Report</h1>
            <p style={{ color: "var(--text-2)", marginTop: 8, maxWidth: 420, lineHeight: 1.6 }}>
              {candidate?.name ? `${candidate.name}, here's` : "Here's"} a detailed breakdown of your performance.
            </p>

            <div className="verdict-chip" style={{ borderColor: verdict.color, color: verdict.color }}>
              {verdict.icon} {verdict.label}
            </div>

            <div style={{ marginTop: 12, display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
              {r.trend_summary && (
                <span style={{
                  fontSize: 12, fontWeight: 700, fontFamily: "Syne",
                  color: TREND_META[r.trend_summary]?.color ?? "var(--text-2)",
                }}>
                  {TREND_META[r.trend_summary]?.icon} {TREND_META[r.trend_summary]?.label ?? r.trend_summary}
                </span>
              )}
              {/* Real delta vs this candidate's most recent other scored session --
                  never shown (never a fabricated "+0%") when there isn't one yet. */}
              {typeof r.score_delta_vs_previous === "number" && (
                <span
                  className={`badge ${r.score_delta_vs_previous > 0.005 ? "badge-success" : r.score_delta_vs_previous < -0.005 ? "badge-danger" : "badge-neutral"}`}
                  title="Compared with your most recent other scored session"
                >
                  {r.score_delta_vs_previous > 0.005 ? "▲" : r.score_delta_vs_previous < -0.005 ? "▼" : "→"}{" "}
                  {r.score_delta_vs_previous > 0 ? "+" : ""}{Math.round(r.score_delta_vs_previous * 100)}% vs last session
                </span>
              )}
            </div>

            <div className="report-meta">
              {r.session_date && <span>📅 {new Date(r.session_date).toLocaleDateString("en-IN", { dateStyle: "medium" })}</span>}
              {r.duration_minutes && <span>⏱ {r.duration_minutes} min</span>}
              {r.total_questions  && <span>❓ {r.total_questions} questions</span>}
            </div>

            {/* Three things to revise first -- the session's own top missing
                concepts, same data as the "Focus Areas" card below, just
                surfaced immediately in the hero. */}
            {(r.missing_concepts || []).length > 0 && (
              <div className="revise-first-hero">
                <span className="revise-first-label">Revise first</span>
                <ol>
                  {r.missing_concepts.slice(0, 3).map((c, i) => <li key={i}>{c}</li>)}
                </ol>
              </div>
            )}
          </div>

          <div className="hero-rings">
            <ScoreRing score={overallPct} size={140} label="Overall" color={verdict.color} delay={0.15} />
            <div className="mini-rings">
              <ScoreRing score={Math.round((r.c_score   || 0) * 100)} size={88} label="C Language" color="var(--accent)" delay={0.5} />
              <ScoreRing score={Math.round((r.dsa_score || 0) * 100)} size={88} label="DSA"        color="var(--accent-2)" delay={0.7} />
            </div>
          </div>
        </div>

        {/* ── Tabs ─────────────────────────────────────────── */}
        <div className="pill-tabs report-tabs fade-up stagger-1">
          {tabs.map(t => (
            <button type="button" key={t} className={`pill-tab ${activeTab === t ? "active" : ""}`}
              onClick={() => setActiveTab(t)}>
              {{ overview: "Overview", questions: "Questions", timeline: "Timeline", concepts: "Concepts", behaviour: "Behaviour" }[t]}
            </button>
          ))}
        </div>

        {activeTab === "overview"   && <OverviewTab   r={r} onJumpToQuestion={jumpToQuestion} />}
        {activeTab === "questions"  && (
          <QuestionsTab r={r} candidateId={candidate?.id} bookmarkedIds={bookmarkedIds} onToggleBookmark={toggleBookmark}
            focusIndex={focusQIndex} onFocusHandled={() => setFocusQIndex(null)}
            onRetry={handleRetryQuestion} retryBusyId={retryBusyId} retryError={retryError}
            onCompare={handleCompareQuestion} />
        )}
        {activeTab === "timeline"   && <TimelineTab   r={r} onJumpToQuestion={jumpToQuestion} />}
        {activeTab === "concepts"   && <ConceptsTab   r={r} />}
        {activeTab === "behaviour"  && <BehaviourTab  r={r} />}

        {/* ── Actions ──────────────────────────────────────── */}
        <div className="report-actions fade-up">
          <button type="button" className="btn btn-primary btn-lg" onClick={() => navigate("topics") }>
            Start new interview
          </button>
          <button type="button" className="btn btn-ghost btn-lg" onClick={() => navigate("weakness") }>
            Open Weakness Map
          </button>
          <button type="button" className="btn btn-ghost btn-lg" onClick={() => navigate("dashboard") }>
            Back to dashboard
          </button>
          <a
            className="btn btn-ghost btn-lg"
            href={api.reportPdfUrl(session?.report_id || session?.id || r.session_id || r.id)}
            download
          >
            ⬇ Download PDF
          </a>
        </div>
      </div>
    </Shell>
  );
}

// ── Overview tab ──────────────────────────────────────────────────
const MILESTONE_LABELS = {
  reached_medium: { icon: "🎯", label: "Reached Medium difficulty" },
  completed_easy: { icon: "🎉", label: "Promoted: Easy → Medium" },
  reached_hard: { icon: "🔥", label: "Reached Hard difficulty" },
  completed_medium: { icon: "🏆", label: "Promoted: Medium → Hard" },
};

function OverviewTab({ r, onJumpToQuestion }) {
  const topicScores = r.topic_scores || {};
  // Derived, read-only labels (see InterviewOrchestrator._compute_milestones) --
  // purely descriptive of this session, same spirit as the existing verdict/trend labels.
  const achievedMilestones = Object.entries(r.milestones || {})
    .filter(([, v]) => v === true)
    .map(([k]) => k);

  const scorePoints = buildScorePoints(r);
  // Ranked by how many questions each concept was missing in -- real counts
  // from the evaluator's own per-question feedback, never invented.
  const focusConcepts = r.missing_concepts_detail || [];

  return (
    <div className="tab-content fade-up">
      <div className="overview-grid">

        {/* Score per question -- the same series as the Timeline tab's chart,
            surfaced here too since this tab is what candidates see first. */}
        {scorePoints.length > 0 && (
          <div className="card report-card" style={{ gridColumn: "span 2" }}>
            <div className="report-card-header">
              <span className="report-card-icon" style={{ background: "var(--accent-glow)" }}>📈</span>
              <h3>Score by Question</h3>
            </div>
            <LineChart
              ariaLabel="Score per question in this session"
              points={scorePoints}
              onPointClick={onJumpToQuestion ? (i) => onJumpToQuestion(i) : undefined}
            />
            {onJumpToQuestion && (
              <div className="legend" style={{ marginTop: 8 }}>
                <span className="small faint">Click a point to see that question's full feedback</span>
              </div>
            )}
          </div>
        )}

        {/* Milestones achieved */}
        {achievedMilestones.length > 0 && (
          <div className="card report-card" style={{ gridColumn: "span 2" }}>
            <div className="report-card-header">
              <span className="report-card-icon" style={{ background: "var(--accent-glow)" }}>🏅</span>
              <h3>Milestones Reached</h3>
            </div>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              {achievedMilestones.map((key) => {
                const m = MILESTONE_LABELS[key] || { icon: "✅", label: key };
                return (
                  <span key={key} className="badge badge-neutral" style={{ fontSize: 12 }}>
                    {m.icon} {m.label}
                  </span>
                );
              })}
            </div>
          </div>
        )}

        {/* Credits earned -- actual and max-possible shown as two separate
            numbers; never combined into a "difference"/bonus value. */}
        {typeof r.credits_earned === "number" && typeof r.max_possible_first_attempt_credits === "number" && (
          <div className="card report-card">
            <div className="report-card-header">
              <span className="report-card-icon" style={{ background: "var(--accent-glow)" }}>🪙</span>
              <h3>Credits Earned</h3>
            </div>
            <div style={{ display: "flex", alignItems: "baseline", gap: 6 }}>
              <span style={{ fontFamily: "Syne", fontWeight: 800, fontSize: 28 }}>{r.credits_earned}</span>
              <span style={{ color: "var(--text-3)", fontSize: 13 }}>
                / {r.max_possible_first_attempt_credits} max possible (first attempt)
              </span>
            </div>
            <p className="empty-msg" style={{ marginTop: 6 }}>
              5 pts correct first try · 3 pts via 1st follow-up · 1.5 pts via 2nd follow-up
            </p>
          </div>
        )}

        {/* Strengths */}
        <div className="card report-card">
          <div className="report-card-header">
            <span className="report-card-icon" style={{ background: "rgba(245,158,11,0.14)" }}>
              <img src={strengthsBrainImg} alt="" width={26} height={22} style={{ objectFit: "contain" }} />
            </span>
            <h3>Strengths</h3>
          </div>
          {(r.strengths || []).length > 0
            ? (r.strengths || []).map((s, i) => (
              <div key={i} className="concept-row strength" style={{ "--i": i }}>
                <span className="concept-dot" style={{ background: "var(--success)" }} />
                <span>{s}</span>
              </div>
            ))
            : <p className="empty-msg">No specific strengths recorded yet.</p>
          }
        </div>

        {/* Gaps -- explicitly framed as "focus on this" with how many questions
            each concept came up missing in, so it's clear what to study next. */}
        <div className="card report-card">
          <div className="report-card-header">
            <span className="report-card-icon" style={{ background: "rgba(255,79,106,0.14)" }}>🔍</span>
            <h3>Focus Areas — What to Improve</h3>
          </div>
          {focusConcepts.length > 0 ? (
            <>
              <p className="empty-msg" style={{ marginBottom: 8 }}>
                Concentrate your next study session on these, ranked by how often they came up:
              </p>
              {focusConcepts.map((c, i) => (
                <div key={i} className="concept-row missing" style={{ "--i": i }}>
                  <span className="concept-dot" style={{ background: "var(--danger)" }} />
                  <span style={{ flex: 1 }}>{c.concept}</span>
                  <span className="badge badge-danger" style={{ fontSize: 11, flexShrink: 0 }}>
                    missed in {c.missed_count}/{c.questions_total} question{c.questions_total === 1 ? "" : "s"}
                  </span>
                </div>
              ))}
            </>
          ) : (r.missing_concepts || []).length > 0
            ? (r.missing_concepts || []).map((m, i) => (
              <div key={i} className="concept-row missing" style={{ "--i": i }}>
                <span className="concept-dot" style={{ background: "var(--danger)" }} />
                <span>{m}</span>
              </div>
            ))
            : <p className="empty-msg">No major gaps identified. 🎉</p>
          }
        </div>

        {/* Topic breakdown */}
        <div className="card report-card" style={{ gridColumn: "span 2" }}>
          <div className="report-card-header">
            <span className="report-card-icon" style={{ background: "var(--accent-glow)" }}>📊</span>
            <h3>Topic Breakdown</h3>
          </div>
          <div className="topic-scores">
            {Object.entries(topicScores).length > 0
              ? Object.entries(topicScores).map(([topic, score]) => (
                <TopicScoreRow key={topic} topic={topic} score={score} />
              ))
              : <p className="empty-msg">No per-topic breakdown available.</p>
            }
          </div>
        </div>

        {/* Study Recommendations */}
        {(r.recommendations || []).length > 0 && (
          <div className="card report-card" style={{ gridColumn: "span 2" }}>
            <div className="report-card-header">
              <span className="report-card-icon" style={{ background: "var(--accent-glow)" }}>🎯</span>
              <h3>Study Recommendations</h3>
            </div>
            {r.recommendations.map((rec, i) => (
              <div key={i} className="rec-row">
                <span className="rec-num">{i + 1}</span>
                <span>{rec}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

// ── Questions tab — full rich feedback per question ───────────────
function QuestionsTab({ r, candidateId, bookmarkedIds, onToggleBookmark, focusIndex = null, onFocusHandled, onRetry, retryBusyId, retryError, onCompare }) {
  const [expanded, setExpanded] = useState(null);
  const questions = r.question_results || [];
  const rowRefs = useRef([]);

  // Jumped here from a Timeline chart point/row click: expand and scroll to it.
  useEffect(() => {
    if (focusIndex === null || focusIndex === undefined) return;
    setExpanded(focusIndex);
    rowRefs.current[focusIndex]?.scrollIntoView({ behavior: "smooth", block: "center" });
    onFocusHandled?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusIndex]);

  return (
    <div className="tab-content fade-up">
      {questions.length === 0
        ? <div className="card" style={{ padding: 32, textAlign: "center", color: "var(--text-3)" }}>
            No question data available.
          </div>
        : questions.map((q, i) => {
          const gradeColor = GRADE_COLOR[q.grade] ?? "var(--text-2)";
          const trendM = TREND_META[q.trend] ?? TREND_META.stable;
          return (
            <div key={i} ref={(el) => (rowRefs.current[i] = el)} className={`card q-row ${expanded === i ? "expanded" : ""}`}>
              <div className="q-row-header" onClick={() => setExpanded(expanded === i ? null : i)}>
                <div className="q-row-left">
                  <span className="q-num">Q{i + 1}</span>
                  <div>
                    <div className="q-text">{q.question_text}</div>
                    <div style={{ display: "flex", gap: 6, marginTop: 5, flexWrap: "wrap" }}>
                      {q.topic && <span className="badge badge-neutral">{q.topic}</span>}
                      {q.type  && <span className="badge badge-neutral">{q.type}</span>}
                      <span className="badge" style={{
                        background: q.difficulty <= 2 ? "rgba(54,217,143,0.14)" : q.difficulty === 3 ? "rgba(255,184,79,0.14)" : "rgba(255,79,106,0.14)",
                        color: q.difficulty <= 2 ? "var(--success)" : q.difficulty === 3 ? "var(--warn)" : "var(--danger)"
                      }}>Lv {q.difficulty}</span>
                      {typeof q.stars === "number" && (
                        <span className="q-stars" title={`${q.stars} of 3 stars`} aria-label={`${q.stars} of 3 stars`}>
                          {"★".repeat(q.stars)}{"☆".repeat(3 - q.stars)}
                        </span>
                      )}
                      {typeof q.credits === "number" && (
                        <span className="badge badge-neutral" title="Credits earned for this question">
                          🪙 {q.credits} pt{q.credits === 1 ? "" : "s"}
                        </span>
                      )}
                      {q.hint_used && (
                        <span className="badge badge-neutral" title="A hint was used for this question">
                          💡 Hint used
                        </span>
                      )}
                      {q.trend && (
                        <span style={{ fontSize: 11, color: trendM.color, fontFamily: "Syne", fontWeight: 700 }}>
                          {trendM.icon} {trendM.label}
                        </span>
                      )}
                    </div>
                  </div>
                </div>
                <div className="q-row-right">
                  {candidateId && q.question_id && (
                    <BookmarkToggle
                      candidateId={candidateId}
                      questionId={q.question_id}
                      bookmarked={bookmarkedIds.has(String(q.question_id))}
                      onChange={(next) => onToggleBookmark(q.question_id, next)}
                    />
                  )}
                  <span className="badge badge-neutral" style={{ fontSize: 11 }}>Evaluated</span>
                  <span style={{ color: "var(--text-3)", fontSize: 12 }}>{expanded === i ? "▲" : "▼"}</span>
                </div>
              </div>

              {expanded === i && (
                <div className="q-detail fade-up">
                  <div className="divider" />


                  {/* Your answer vs. the rubric's reference answer, side by side --
                      concepts the evaluator reported are highlighted inline:
                      green = covered, red = missed. */}
                  {q.transcript && (
                    <div className="q-detail-section">
                      <div className="qa-compare">
                        <div>
                          <div className="q-detail-label">Your Answer</div>
                          <p className="qa-compare-text">
                            &quot;{highlightConcepts(q.transcript, q.covered_concepts, q.missing_concepts)}&quot;
                          </p>
                        </div>
                        {q.reference_answer && (
                          <div>
                            <div className="q-detail-label">Reference Answer</div>
                            <p className="qa-compare-text qa-compare-reference">{q.reference_answer}</p>
                          </div>
                        )}
                      </div>
                      {(q.covered_concepts?.length > 0 || q.missing_concepts?.length > 0) && (
                        <div className="qa-compare-key">
                          {q.covered_concepts?.length > 0 && <span><mark className="concept-hl concept-hl-good">green</mark> = covered</span>}
                          {q.missing_concepts?.length > 0 && <span><mark className="concept-hl concept-hl-bad">red</mark> = missed</span>}
                        </div>
                      )}
                    </div>
                  )}

                  {/* Code submitted */}
                  {q.code_submitted && (
                    <div className="q-detail-section">
                      <div className="q-detail-label">Code Submitted</div>
                      <pre className="code-snippet">{q.code_submitted}</pre>
                    </div>
                  )}

                  {/* Strong points */}
                  {(q.strong_points || []).length > 0 && (
                    <div className="q-detail-section">
                      <div className="q-detail-label">What You Got Right</div>
                      <ul style={{ listStyle: "none", display: "flex", flexDirection: "column", gap: 5, marginTop: 6 }}>
                        {q.strong_points.map((s, j) => (
                          <li key={j} style={{ display: "flex", gap: 8, fontSize: 13, color: "var(--text-2)", alignItems: "flex-start" }}>
                            <span style={{ color: "var(--success)", fontWeight: 700, flexShrink: 0 }}>✓</span>
                            {s}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {/* Covered concepts */}
                  {(q.covered_concepts || []).length > 0 && (
                    <div className="q-detail-section">
                      <div className="q-detail-label">Concepts Covered</div>
                      <div style={{ display: "flex", flexWrap: "wrap", gap: 5, marginTop: 6 }}>
                        {q.covered_concepts.map((c, j) => (
                          <span key={j} className="badge badge-success">{c}</span>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Misconceptions */}
                  {(q.incorrect_or_incomplete || []).length > 0 && (
                    <div className="q-detail-section">
                      <div className="q-detail-label">Incorrect or Incomplete</div>
                      <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 6 }}>
                        {q.incorrect_or_incomplete.map((e, j) => (
                          <div key={j} style={{
                            padding: "10px 12px",
                            borderRadius: 10,
                            borderLeft: `3px solid ${e.severity === "major" ? "var(--danger)" : "var(--warn)"}`,
                            background: e.severity === "major" ? "rgba(255,79,106,0.06)" : "rgba(255,184,79,0.06)",
                          }}>
                            <div style={{ display: "flex", justifyContent: "space-between", gap: 10, marginBottom: 5 }}>
                              <span style={{ fontSize: 12, color: "var(--text-2)", fontStyle: "italic" }}>
                                &quot;{e.what_was_said}&quot;
                              </span>
                              <span className={`badge ${e.severity === "major" ? "badge-danger" : "badge-warn"}`}>
                                {e.severity}
                              </span>
                            </div>
                            <div style={{ fontSize: 13, color: "var(--text)", display: "flex", gap: 7 }}>
                              <span style={{ color: "var(--accent-2)", fontWeight: 700 }}>→</span>
                              {e.correction}
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Missing concepts */}
                  {(q.missing_concepts || []).length > 0 && (
                    <div className="q-detail-section">
                      <div className="q-detail-label">Missing Concepts</div>
                      <div style={{ display: "flex", gap: 5, flexWrap: "wrap", marginTop: 6 }}>
                        {q.missing_concepts.map((m, j) => (
                          <span key={j} className="badge badge-danger">{m}</span>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* How to improve */}
                  {(q.how_to_improve || []).length > 0 && (
                    <div className="q-detail-section">
                      <div className="q-detail-label">How to Improve</div>
                      <ol style={{ listStyle: "none", display: "flex", flexDirection: "column", gap: 7, marginTop: 6 }}>
                        {q.how_to_improve.map((tip, j) => (
                          <li key={j} style={{ display: "flex", gap: 9, fontSize: 13, color: "var(--text-2)", alignItems: "flex-start" }}>
                            <span style={{
                              width: 20, height: 20, borderRadius: 6,
                              background: "var(--accent-glow)", color: "var(--accent)",
                              display: "flex", alignItems: "center", justifyContent: "center",
                              fontSize: 10, fontWeight: 700, fontFamily: "Syne",
                              flexShrink: 0, marginTop: 1,
                            }}>{j + 1}</span>
                            {tip}
                          </li>
                        ))}
                      </ol>
                    </div>
                  )}

                  {/* Communication tips */}
                  {(q.communication_tips || []).length > 0 && (
                    <div className="q-detail-section">
                      <div className="q-detail-label">Delivery & Communication</div>
                      <ul style={{ listStyle: "none", display: "flex", flexDirection: "column", gap: 6, marginTop: 6 }}>
                        {q.communication_tips.map((tip, j) => (
                          <li key={j} style={{ display: "flex", gap: 9, fontSize: 13, color: "var(--text-2)", alignItems: "flex-start" }}>
                            <span style={{ width: 6, height: 6, borderRadius: "50%", background: "var(--accent-2)", flexShrink: 0, marginTop: 5 }} />
                            {tip}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {/* AI justification */}
                  {q.feedback && (
                    <div className="q-detail-section" style={{ background: "var(--bg-2)", borderRadius: 10, padding: "10px 14px" }}>
                      <div className="q-detail-label">AI Summary</div>
                      <p style={{ color: "var(--text-2)", fontSize: 13, lineHeight: 1.6, marginTop: 6 }}>{q.feedback}</p>
                    </div>
                  )}

                  {/* Trend note */}
                  {q.trend_note && (
                    <div style={{ marginTop: 10, fontSize: 12, color: TREND_META[q.trend]?.color ?? "var(--text-3)", fontStyle: "italic" }}>
                      {TREND_META[q.trend]?.icon} {q.trend_note}
                    </div>
                  )}

                  {/* Retry / compare -- every question, not just the ones already
                      flagged as "comparable" (compare gracefully explains when
                      there's only one attempt so far). */}
                  {q.question_id && (onRetry || onCompare) && (
                    <div style={{ display: "flex", gap: 10, marginTop: 14, paddingTop: 12, borderTop: "1px solid var(--border)" }}>
                      {onRetry && (
                        <button type="button" className="btn btn-ghost btn-sm" onClick={(e) => { e.stopPropagation(); onRetry(q.question_id); }} disabled={retryBusyId === q.question_id}>
                          {retryBusyId === q.question_id ? <span className="spinner" style={{ width: 12, height: 12 }} /> : "↻"} Retry this question
                        </button>
                      )}
                      {onCompare && (
                        <button type="button" className="btn btn-ghost btn-sm" onClick={(e) => { e.stopPropagation(); onCompare(q.question_id); }}>
                          ⇄ Compare with best answer
                        </button>
                      )}
                    </div>
                  )}
                  {retryError.questionId === q.question_id && retryError.message && (
                    <div className="toast" role="alert" style={{ marginTop: 10 }}>{retryError.message}</div>
                  )}
                </div>
              )}
            </div>
          );
        })
      }
    </div>
  );
}

// ── Timeline tab — score + difficulty progression ─────────────────
function TimelineTab({ r, onJumpToQuestion }) {
  const scores    = r.score_history     || r.question_results?.map(q => q.score) || [];
  const diffs     = r.difficulty_history || [];
  const questions = r.question_results  || [];

  if (scores.length === 0) {
    return (
      <div className="tab-content fade-up">
        <div className="card" style={{ padding: 40, textAlign: "center", color: "var(--text-3)" }}>
          No session data to display.
        </div>
      </div>
    );
  }

  const scorePoints = scores.map((v, i) => ({
    label: `Q${i + 1}`, value: v,
    detail: questions[i]?.topic ? questions[i].topic.replace(/_/g, " ") : undefined,
  }));
  // Difficulty per-question (q_results.difficulty, real per-turn value), not
  // difficulty_history (a sparse change-log of a different length) -- this is
  // the only series that lines up 1:1 with scorePoints above.
  const perQDifficulty = questions.map((q) => q.difficulty);
  const hasDifficultyOverlay = perQDifficulty.length === scores.length && perQDifficulty.some((d) => d != null);
  const difficultyPoints = hasDifficultyOverlay
    ? perQDifficulty.map((d, i) => ({ label: `Q${i + 1}`, value: d != null ? d / 5 : null, detail: d != null ? `difficulty ${d}` : undefined }))
    : undefined;

  return (
    <div className="tab-content fade-up">

      {/* Score progression with a difficulty overlay -- shows how the RL
          controller adapted alongside how the candidate actually scored. */}
      <div className="card report-card" style={{ padding: 24 }}>
        <div className="report-card-header">
          <span className="report-card-icon" style={{ background: "var(--accent-glow)" }}>📈</span>
          <h3>Score & Difficulty Timeline</h3>
        </div>
        <LineChart
          ariaLabel="Score per question, with a difficulty overlay"
          points={scorePoints}
          secondary={difficultyPoints}
          onPointClick={onJumpToQuestion ? (i) => onJumpToQuestion(i) : undefined}
        />
        <div className="legend" style={{ marginTop: 8 }}>
          <span><i />Dashed grey: evaluator “Average”/“Good” boundaries</span>
          {hasDifficultyOverlay && <span><i className="legend-dot-accent2" />Dashed teal: difficulty level (1–5, scaled)</span>}
          {onJumpToQuestion && <span className="small faint">Click a point to jump to that question</span>}
        </div>
        {diffs.length > 1 && (
          <div style={{ fontSize: 12, color: "var(--text-3)", marginTop: 8 }}>
            {diffs[0] === 2 && diffs.length > 2
              ? "Started at easy (baseline) → RL adapted difficulty based on your performance."
              : "Difficulty adjusted throughout the session."}
          </div>
        )}
      </div>

      {/* Difficulty staircase: the stored per-question difficulty, each step's
          dot coloured by that question's stored score band. */}
      {hasDifficultyOverlay && (
        <div className="card report-card" style={{ padding: 24 }}>
          <div className="report-card-header">
            <span className="report-card-icon" style={{ background: "var(--accent-glow)" }}>🪜</span>
            <h3>Difficulty Staircase</h3>
          </div>
          <DifficultyStaircase
            levels={perQDifficulty}
            scores={scores}
            height={150}
            onStepClick={onJumpToQuestion ? (i) => onJumpToQuestion(i) : undefined}
            ariaLabel="Difficulty level per question"
          />
          <div className="legend" style={{ marginTop: 8 }}>
            <span className="small faint">Each step is one question&apos;s difficulty (1–5). Dot colour: score band (green ≥ 60%, amber 40–60%, red &lt; 40%).</span>
          </div>
        </div>
      )}

      {/* Per-question score table */}
      <div className="card report-card" style={{ padding: 0, overflow: "hidden" }}>
        <div style={{ padding: "16px 20px", borderBottom: "1px solid var(--border)" }}>
          <div className="report-card-header" style={{ marginBottom: 0 }}>
            <span className="report-card-icon" style={{ background: "var(--accent-glow)" }}>📋</span>
            <h3>Question-by-Question</h3>
          </div>
        </div>
        <table className="timeline-table">
          <thead>
            <tr>
              <th>#</th>
              <th>Topic</th>
              <th>Type</th>
              <th>Level</th>
              <th>Status</th>
              <th>Trend</th>
            </tr>
          </thead>
          <tbody>
            {questions.map((q, i) => {
              const trendM = TREND_META[q.trend] ?? TREND_META.stable;
              return (
                <tr key={i} onClick={() => onJumpToQuestion?.(i)} style={onJumpToQuestion ? { cursor: "pointer" } : undefined}>
                  <td className="tl-num">Q{i + 1}</td>
                  <td>{q.topic?.replace(/_/g, " ") || "—"}</td>
                  <td><span className="badge badge-neutral" style={{ fontSize: 10 }}>{q.type || "verbal"}</span></td>
                  <td>
                    <span className="badge" style={{
                      fontSize: 10,
                      background: q.difficulty <= 2 ? "rgba(54,217,143,0.14)" : q.difficulty === 3 ? "rgba(255,184,79,0.14)" : "rgba(255,79,106,0.14)",
                      color: q.difficulty <= 2 ? "var(--success)" : q.difficulty === 3 ? "var(--warn)" : "var(--danger)",
                    }}>Lv {q.difficulty ?? "—"}</span>
                  </td>
                  <td>
                    {q.hint_used && <span title="A hint was used for this question" aria-label="Hint used" style={{ marginRight: 4 }}>💡</span>}
                    <span className="badge badge-neutral" style={{ fontSize: 11 }}>Evaluated</span>
                  </td>
                  <td style={{ color: trendM.color, fontWeight: 700, fontFamily: "Syne", fontSize: 12 }}>
                    {trendM.icon} {trendM.label}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

// ── Concepts tab ──────────────────────────────────────────────────
function ConceptsTab({ r }) {
  const all     = r.all_concepts || {};
  const mastered = Object.entries(all).filter(([, v]) => v >= 0.70);
  const partial  = Object.entries(all).filter(([, v]) => v >= 0.40 && v < 0.70);
  const missing  = Object.entries(all).filter(([, v]) => v <  0.40);

  return (
    <div className="tab-content fade-up">
      <div className="concepts-grid">
        <ConceptGroup title="Mastered"            color="var(--success)" icon="✅" items={mastered} />
        <ConceptGroup title="Partial Understanding" color="var(--warn)"  icon="⚠️" items={partial}  />
        <ConceptGroup title="Needs Study"          color="var(--danger)" icon="📚" items={missing}  />
      </div>

      {(r.recommendations || []).length > 0 && (
        <div className="card report-card" style={{ marginTop: 16 }}>
          <div className="report-card-header">
            <span className="report-card-icon" style={{ background: "var(--accent-glow)" }}>🎯</span>
            <h3>Study Recommendations</h3>
          </div>
          {r.recommendations.map((rec, i) => (
            <div key={i} className="rec-row">
              <span className="rec-num">{i + 1}</span>
              <span>{rec}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function ConceptGroup({ title, color, icon, items }) {
  return (
    <div className="card report-card">
      <div className="report-card-header">
        <span className="report-card-icon" style={{ background: `color-mix(in srgb, ${color} 15%, transparent)` }}>{icon}</span>
        <h3>{title} <span style={{ color, fontWeight: 700 }}>({items.length})</span></h3>
      </div>
      {items.length === 0
        ? <p className="empty-msg">None in this category.</p>
        : items.map(([concept], i) => (
          <div key={i} className="concept-row" style={{ "--i": i }}>
            <span className="concept-dot" style={{ background: color }} />
            <span style={{ flex: 1 }}>{concept}</span>
            <span className="badge" style={{ background: `color-mix(in srgb, ${color} 14%, transparent)`, color, fontSize: 11 }}>
              {title}
            </span>
          </div>
        ))
      }
    </div>
  );
}

// ── Behaviour tab ─────────────────────────────────────────────────
function BehaviourTab({ r }) {
  const questions = r.question_results || [];

  // Communication signals aggregated across all questions
  const allCommTips = questions.flatMap(q => q.communication_tips || []);
  const fillerMentions = allCommTips.filter(t => t.toLowerCase().includes("filler")).length;
  const hedgeMentions  = allCommTips.filter(t => t.toLowerCase().includes("hedg") || t.toLowerCase().includes("assertive")).length;

  const insights = [
    { label: "Delivery & Pacing", desc: "Monitored speaking rate, structure, and explanation clarity across verbal turns.", icon: "🎙️", color: "var(--accent)" },
    { label: "Verbal Fluency", desc: fillerMentions === 0 ? "Consistently fluent with minimal filler pauses." : `Observed filler patterns in ${fillerMentions} question(s). Practice pausing silently before answering.`, icon: "⚡", color: "var(--accent-2)" },
    { label: "Assertion & Tone", desc: hedgeMentions === 0 ? "Direct and assertive technical articulation." : `Occasional hedging phrases identified in ${hedgeMentions} turn(s). State technical invariants with direct confidence.`, icon: "🎯", color: "var(--success)" },
  ];

  return (
    <div className="tab-content fade-up">
      <div className="behaviour-grid" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(280px, 1fr))", gap: 14 }}>
        {insights.map((ins, i) => (
          <div key={i} className="card behaviour-metric" style={{ padding: "18px 20px" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 8 }}>
              <span style={{ fontSize: 20 }}>{ins.icon}</span>
              <div className="bm-label" style={{ fontSize: 13, color: ins.color, fontWeight: 700, fontFamily: "Syne" }}>{ins.label}</div>
            </div>
            <p style={{ fontSize: 13, color: "var(--text-2)", lineHeight: 1.5, margin: 0 }}>
              {ins.desc}
            </p>
          </div>
        ))}
      </div>

      {/* Communication pattern summary */}
      {allCommTips.length > 0 && (
        <div className="card report-card" style={{ marginTop: 14 }}>
          <div className="report-card-header">
            <span className="report-card-icon" style={{ background: "var(--accent-2-glow)" }}>🎙️</span>
            <h3>Communication Patterns</h3>
          </div>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
            <div style={{ padding: "12px 14px", background: "var(--bg-2)", borderRadius: 10 }}>
              <div style={{ fontSize: 11, color: "var(--text-3)", fontFamily: "Syne", fontWeight: 700, textTransform: "uppercase", letterSpacing: "0.05em", marginBottom: 6 }}>
                Filler Word Issues
              </div>
              <div style={{ fontSize: 22, fontFamily: "Syne", fontWeight: 800, color: fillerMentions > 2 ? "var(--warn)" : "var(--success)" }}>
                {fillerMentions}
              </div>
              <div style={{ fontSize: 12, color: "var(--text-3)" }}>questions flagged</div>
            </div>
            <div style={{ padding: "12px 14px", background: "var(--bg-2)", borderRadius: 10 }}>
              <div style={{ fontSize: 11, color: "var(--text-3)", fontFamily: "Syne", fontWeight: 700, textTransform: "uppercase", letterSpacing: "0.05em", marginBottom: 6 }}>
                Hedging Language
              </div>
              <div style={{ fontSize: 22, fontFamily: "Syne", fontWeight: 800, color: hedgeMentions > 1 ? "var(--danger)" : "var(--success)" }}>
                {hedgeMentions}
              </div>
              <div style={{ fontSize: 12, color: "var(--text-3)" }}>questions flagged</div>
            </div>
          </div>
          <div style={{ marginTop: 14, display: "flex", flexDirection: "column", gap: 7 }}>
            {[...new Set(allCommTips)].slice(0, 6).map((tip, i) => (
              <div key={i} style={{ display: "flex", gap: 9, fontSize: 13, color: "var(--text-2)", alignItems: "flex-start" }}>
                <span style={{ width: 6, height: 6, borderRadius: "50%", background: "var(--accent-2)", flexShrink: 0, marginTop: 5 }} />
                {tip}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

// ── Small helpers ─────────────────────────────────────────────────
function TopicScoreRow({ topic, score }) {
  const pct   = Math.round(score * 100);
  const color = pct >= 70 ? "var(--success)" : pct >= 40 ? "var(--warn)" : "var(--danger)";
  return (
    <div className="topic-score-row">
      <span className="topic-score-label">{topic.replace(/_/g, " ")}</span>
      <div className="progress-bar" style={{ flex: 1, margin: "0 12px" }}>
        <div className="progress-fill" style={{ width: `${pct}%`, background: color }} />
      </div>
      <span style={{ fontSize: 13, fontWeight: 700, color, minWidth: 38, textAlign: "right", fontFamily: "JetBrains Mono" }}>
        {pct}%
      </span>
    </div>
  );
}

function LoadingSkeleton() {
  return (
    <div className="report-page page">
      <div style={{ height: 60, background: "var(--surface)", borderBottom: "1px solid var(--border)" }} />
      <div className="report-content">
        <div className="skeleton" style={{ height: 200, borderRadius: 16, marginBottom: 16 }} />
        <div className="skeleton" style={{ height: 44, borderRadius: 10, maxWidth: 600, marginBottom: 20 }} />
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 14 }}>
          <div className="skeleton" style={{ height: 200, borderRadius: 16 }} />
          <div className="skeleton" style={{ height: 200, borderRadius: 16 }} />
        </div>
      </div>
    </div>
  );
}
