/**
 * ComprehensiveFeedbackReport — the dedicated, enhanced report shown ONLY when
 * a candidate completes an original question's second follow-up (see
 * InterviewOrchestrator._generate_comprehensive_feedback_background and
 * services/qwen/app.py's /api/qwen/comprehensive-feedback).
 *
 * This is a presentation-only component: it never recomputes a score or a
 * credit value. `validatedScore` and `creditsEarned` come from the existing
 * authoritative sources (ScoreValidator / the credit allocator) via the
 * `report` payload's own pass-through fields, never from narrative text.
 */
import { useEffect, useState } from "react";
import ScoreRing from "./ScoreRing";
import { Icon, Badge } from "./ui";
import "./ComprehensiveFeedbackReport.css";

/**
 * Reuses the same browser speechSynthesis mechanism InterviewRoom.jsx already
 * uses to read questions aloud -- no new audio infrastructure. Speaks only a
 * concise summary (never the full report), and always cancels any other
 * utterance first so it can never overlap with question/feedback audio.
 * Equivalent text is already on-screen regardless of playback state.
 */
function usePlayFeedback(summaryText) {
  const [speaking, setSpeaking] = useState(false);

  useEffect(() => {
    return () => { if ("speechSynthesis" in window) window.speechSynthesis.cancel(); };
  }, []);

  const toggle = () => {
    if (!("speechSynthesis" in window) || !summaryText) return;
    if (speaking) {
      window.speechSynthesis.cancel();
      setSpeaking(false);
      return;
    }
    window.speechSynthesis.cancel(); // never overlap with question/other audio
    const utt = new SpeechSynthesisUtterance(summaryText);
    utt.onend = () => setSpeaking(false);
    utt.onerror = () => setSpeaking(false);
    setSpeaking(true);
    window.speechSynthesis.speak(utt);
  };

  return { speaking, toggle };
}

const STAGE_LABELS = {
  original: "Original Question",
  follow_up_1: "Follow-up 1",
  follow_up_2: "Follow-up 2",
};

function ExpandableCard({ icon, tone, title, children, defaultOpen = false }) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div className={`cfr-card cfr-card-${tone}`}>
      <button type="button" className="cfr-card-head" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
        <span className="cfr-card-icon"><Icon name={icon} size={16} /></span>
        <span className="cfr-card-title">{title}</span>
        <span className={`cfr-chevron ${open ? "open" : ""}`}><Icon name="arrow" size={14} /></span>
      </button>
      {open && <div className="cfr-card-body fade-up">{children}</div>}
    </div>
  );
}

function ConceptCard({ concept, tone, icon }) {
  return (
    <ExpandableCard icon={icon} tone={tone} title={concept.concept}>
      {concept.explanation && <p className="cfr-p">{concept.explanation}</p>}
      {concept.meaning && <p className="cfr-p"><strong>What it means:</strong> {concept.meaning}</p>}
      {concept.why_it_matters && <p className="cfr-p"><strong>Why it matters:</strong> {concept.why_it_matters}</p>}
      {concept.what_was_missing && <p className="cfr-p"><strong>What was missing:</strong> {concept.what_was_missing}</p>}
      {concept.how_to_improve && <p className="cfr-p cfr-improve"><strong>How to improve:</strong> {concept.how_to_improve}</p>}
      {concept.evidence && <p className="cfr-evidence">Evidence: {concept.evidence}</p>}
    </ExpandableCard>
  );
}

export default function ComprehensiveFeedbackReport({ report, questionText, onContinue }) {
  const summaryForSpeech = report
    ? [report.overall_summary, report.next_interview_recommendation].filter(Boolean).join(". ")
    : "";
  const { speaking, toggle: togglePlayFeedback } = usePlayFeedback(summaryForSpeech);

  if (!report) return null;

  const scorePct = typeof report.final_validated_score === "number"
    ? Math.round(report.final_validated_score * 100)
    : null;
  const isLLM = report.llm_status === "available";

  return (
    <div className="cfr-root fade-up" role="region" aria-label="Comprehensive feedback report">
      <div className="cfr-hero">
        <div className="cfr-hero-left">
          <div className="cfr-hero-badges">
            <Badge tone="accent">Comprehensive Report</Badge>
            {summaryForSpeech && (
              <button type="button" className="cfr-play-btn" onClick={togglePlayFeedback} aria-pressed={speaking}>
                <Icon name={speaking ? "stop" : "play"} size={13} />
                {speaking ? "Stop" : "Play Feedback"}
              </button>
            )}
          </div>
          <h2 className="cfr-title">Full Interaction Review</h2>
          {questionText && <p className="cfr-subtitle">{questionText}</p>}
          <p className="cfr-overall-summary">{report.overall_summary}</p>
          {!isLLM && (
            <p className="cfr-fallback-note">
              <Icon name="info" size={13} /> Generated from your recorded evaluation results (AI narrative was unavailable at the time).
            </p>
          )}
        </div>
        <div className="cfr-hero-right">
          {scorePct !== null && <ScoreRing score={scorePct} size={108} label="Final score" />}
          <div className="cfr-credits-chip">
            <Icon name="target" size={14} /> {report.credits_earned} credits earned
          </div>
        </div>
      </div>

      {report.overall_assessment && (
        <div className="cfr-section">
          <h3>Overall Assessment</h3>
          <p className="cfr-p">{report.overall_assessment}</p>
        </div>
      )}

      {Array.isArray(report.performance_journey) && report.performance_journey.length > 0 && (
        <div className="cfr-section">
          <h3>Performance Journey</h3>
          <div className="cfr-journey">
            {report.performance_journey.map((stage, i) => (
              <div className="cfr-journey-step" key={i}>
                <div className="cfr-journey-dot">{i + 1}</div>
                <div className="cfr-journey-content">
                  <div className="cfr-journey-label">{STAGE_LABELS[stage.stage] || stage.stage}</div>
                  <p className="cfr-p">{stage.summary}</p>
                  {stage.strengths?.length > 0 && (
                    <div className="cfr-tag-row">
                      {stage.strengths.map((s, j) => <span key={j} className="cfr-tag cfr-tag-good">{s}</span>)}
                    </div>
                  )}
                  {stage.weaknesses?.length > 0 && (
                    <div className="cfr-tag-row">
                      {stage.weaknesses.map((s, j) => <span key={j} className="cfr-tag cfr-tag-bad">{s}</span>)}
                    </div>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="cfr-section">
        <h3>Concepts Covered</h3>
        {report.covered_concepts?.length > 0 ? (
          <div className="cfr-card-grid">
            {report.covered_concepts.map((c, i) => <ConceptCard key={i} concept={c} tone="good" icon="check" />)}
          </div>
        ) : <p className="cfr-empty">No concepts were confidently confirmed as covered.</p>}
      </div>

      <div className="cfr-section">
        <h3>Missed Concepts — and Why They Matter</h3>
        {report.missed_concepts?.length > 0 ? (
          <div className="cfr-card-grid">
            {report.missed_concepts.map((c, i) => <ConceptCard key={i} concept={c} tone="bad" icon="alert" />)}
          </div>
        ) : <p className="cfr-empty">No specific gaps were recorded. 🎉</p>}
      </div>

      {report.uncertain_concepts?.length > 0 && (
        <div className="cfr-section">
          <h3>Uncertain</h3>
          <p className="cfr-p cfr-muted">Evidence wasn't sufficient to confidently call these covered or missed.</p>
          <div className="cfr-card-grid">
            {report.uncertain_concepts.map((c, i) => <ConceptCard key={i} concept={c} tone="neutral" icon="info" />)}
          </div>
        </div>
      )}

      {report.answer_improvements?.length > 0 && (
        <div className="cfr-section">
          <h3>How to Improve Your Answer</h3>
          <ul className="cfr-list">
            {report.answer_improvements.map((imp, i) => <li key={i}>{imp}</li>)}
          </ul>
        </div>
      )}

      {(report.reference_explanation || report.reference_code) && (
        <div className="cfr-section">
          <h3>Reference {report.reference_code ? "Solution" : "Answer"}</h3>
          {report.reference_explanation && <p className="cfr-p">{report.reference_explanation}</p>}
          {report.reference_code && (
            <>
              <pre className="cfr-code-block"><code>{report.reference_code}</code></pre>
              <p className="cfr-code-note">
                {report.reference_code_is_tested
                  ? "This reference code has been executed and verified."
                  : "Illustrative reference — not executed/verified against the test suite."}
              </p>
            </>
          )}
        </div>
      )}

      <div className="cfr-section cfr-summary-grid">
        <div>
          <h3><Icon name="check" size={15} /> What You Did Well</h3>
          <ul className="cfr-list">
            {(report.strengths || []).map((s, i) => <li key={i}>{s}</li>)}
          </ul>
        </div>
        <div>
          <h3><Icon name="target" size={15} /> Areas to Improve</h3>
          <ul className="cfr-list">
            {(report.improvement_areas || []).map((s, i) => <li key={i}>{s}</li>)}
          </ul>
        </div>
      </div>

      {report.next_interview_recommendation && (
        <div className="cfr-recommendation">
          <Icon name="bulb" size={16} />
          <span>{report.next_interview_recommendation}</span>
        </div>
      )}

      {onContinue && (
        <div className="cfr-actions">
          <button type="button" className="btn btn-primary btn-lg" onClick={onContinue}>Continue</button>
        </div>
      )}
    </div>
  );
}
