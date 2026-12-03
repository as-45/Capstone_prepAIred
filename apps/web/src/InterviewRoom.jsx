import { Icon } from "./ui";
import { useState, useContext, useEffect, useRef } from "react";
import { SessionContext } from "./contexts";
import MonacoEditor from "./MonacoEditor";
import WaveformBar from "./WaveformBar";
import DifficultyTracker from "./DifficultyTracker";
import FeedbackCard from "./FeedbackCard";
import Celebration from "./Celebration";
import { useInterviewWS } from "./useInterviewWS";
import { useVoiceRecorder } from "./useVoiceRecorder";
import { api } from "./api";
import { isFollowupPayload, primaryIndexFromPayload, questionProgressLabel } from "./questionProgress";
import interviewCompleteTrophyImg from "./assets/interview-complete-trophy.png";
import speakingWaveformImg from "./assets/speaking-waveform.png";
import InterviewerAvatar from "./InterviewerAvatar";
import VoiceOrb from "./VoiceOrb";
import DifficultyShift from "./DifficultyShift";
import DifficultyStaircase from "./DifficultyStaircase";
import ComboMeter from "./ComboMeter";
import "./InterviewRoom.css";

const PANEL = { VOICE: "voice", CODE: "code" };

export default function InterviewRoom({ navigate }) {
  const { session, candidate, setSession } = useContext(SessionContext);
  const sessionId = session?.id || "";

  const [question, setQuestion]           = useState(null);
  const [questionIndex, setQuestionIndex] = useState(1);
  const [totalQuestions, setTotalQuestions] = useState(session?.num_questions || 15);
  const [feedback, setFeedback]           = useState(null);
  const [awaitingNext, setAwaitingNext]   = useState(false);
  const [difficulty, setDifficulty]       = useState(session?.start_difficulty || 3);
  const [diffHistory, setDiffHistory]     = useState([session?.start_difficulty || 3]);
  const [transcript, setTranscript]       = useState("");
  const [audioAnalysis, setAudioAnalysis] = useState(null);
  const [code, setCode]                   = useState("");
  const [codeResult, setCodeResult]       = useState(null);
  const [isRunningCode, setIsRunningCode] = useState(false);
  const [panel, setPanel]                 = useState(PANEL.VOICE);
  const [ttsActive, setTtsActive]         = useState(false);
  const ttsUtteranceRef                   = useRef(null);
  const [phase, setPhase]                 = useState("waiting");
  const [baselineDone, setBaselineDone]   = useState(session?.interview_mode !== "demo_rl");
  const [stageHint, setStageHint]         = useState(
    session?.interview_mode === "demo_rl"
      ? "Baseline phase active — RL adaptation starts after 2 baseline questions."
      : ""
  );
  const [timeLeft, setTimeLeft] = useState((session?.duration_minutes || 30) * 60);
  const [connected, setConnected]         = useState(false);
  const [showStartScreen, setShowStartScreen] = useState(true);
  const [startStep, setStartStep]         = useState(0);
  const [followUpQueued, setFollowUpQueued] = useState(false);
  const [isFollowup, setIsFollowup]       = useState(false);
  const [hint, setHint]                   = useState(null);
  const [hintLoading, setHintLoading]     = useState(false);
  const [hintUsedFor, setHintUsedFor]     = useState(null);
  const [milestoneQueue, setMilestoneQueue] = useState([]);     // events seen, not yet shown
  const [activeMilestone, setActiveMilestone] = useState(null); // event currently displayed
  const [statsCollapsed, setStatsCollapsed] = useState(true);   // session-info sidebar starts collapsed so the answer panel (esp. the code editor) gets room
  // Scoring-wait stage shown instead of a plain spinner. "transcribing" starts
  // at the real stopRecording() call and ends at the real onTranscript callback
  // (both genuine transitions); "scoring" -> "feedback" is a timed estimate of
  // where the opaque evaluator-then-Qwen wait roughly splits, since the backend
  // does not push a distinct event between those two sub-steps.
  const [processingStage, setProcessingStage] = useState(null);
  const stageTimerRef = useRef(null);
  // Raw {action, reason} from the last real "difficulty" WS message, so the
  // RL decision badge can be formatted (see formatDifficultyReason) only when
  // stageHint still holds that same reason text -- see render check below.
  const [lastDifficultyDecision, setLastDifficultyDecision] = useState(null);
  const shownMilestoneIdsRef = useRef(new Set());                // de-dupe across WS push + reconnect replay
  const timerRef      = useRef(null);
  const feedbackRef   = useRef(null);
  const evalTimeoutRef = useRef(null);
  const phaseRef      = useRef("waiting");

  useEffect(() => { phaseRef.current = phase; }, [phase]);

  useEffect(() => {
    return () => { if ('speechSynthesis' in window) window.speechSynthesis.cancel(); };
  }, []);

  const { send } = useInterviewWS(sessionId, {
    onOpen: () => {
      setConnected(true);
      setPhase("starting");
      setStartStep(1);
      send("start", { candidate_id: candidate?.id });
    },
    onClose: () => setConnected(false),
    onQuestion: (payload) => {
      if (evalTimeoutRef.current) { clearTimeout(evalTimeoutRef.current); evalTimeoutRef.current = null; }
      setQuestion(payload);
      setFeedback(null);
      setAwaitingNext(false);
      setTranscript("");
      setAudioAnalysis(null);
      setHint(null);
      setHintLoading(false);
      const followup = isFollowupPayload(payload);
      setFollowUpQueued(followup);
      setIsFollowup(followup);
      // primary-question numbering only: a follow-up shows "Follow-up to Question N", never "Question N+1"
      setQuestionIndex((prev) => primaryIndexFromPayload(payload, prev));
      if (payload.total_questions) {
        setTotalQuestions(payload.total_questions);
      }
      setCode(payload.code_template || "#include <stdio.h>\n\nint main() {\n    // Your solution here\n    return 0;\n}\n");
      setPhase("question");
      setStartStep(3);
      setTimeout(() => setShowStartScreen(false), 500);

      // TTS read-aloud
      if ('speechSynthesis' in window) {
        window.speechSynthesis.cancel();
        const utt = new SpeechSynthesisUtterance(payload.text);
        utt.rate = 1.0; utt.pitch = 1.0;
        utt.onstart = () => setTtsActive(true);
        utt.onend   = () => setTtsActive(false);
        utt.onerror = () => setTtsActive(false);
        ttsUtteranceRef.current = utt;
        window.speechSynthesis.speak(utt);
      }

      // Flag Qwen follow-up questions
      if (payload.source === "qwen_followup") {
        setFollowUpQueued(true);
        setStageHint("AI generated a follow-up question based on your previous answer.");
      }
    },
    onFeedback: (payload) => {
      if (evalTimeoutRef.current) { clearTimeout(evalTimeoutRef.current); evalTimeoutRef.current = null; }
      clearTimeout(stageTimerRef.current);
      setProcessingStage(null);
      setFeedback(payload);
      setAwaitingNext(true);
      setPhase("review");
      setTimeout(() => feedbackRef.current?.scrollIntoView({ behavior: "smooth", block: "start" }), 120);
    },
    onDifficulty: ({ new_difficulty, action, reason }) => {
      setDifficulty(new_difficulty);
      setDiffHistory(h => [...h, new_difficulty]);
      setLastDifficultyDecision({ action, reason });
      if (action === "Baseline") {
        setBaselineDone(false);
        if (reason) setStageHint(reason);
      } else if (action === "Baseline->RL") {
        setBaselineDone(true);
        setStageHint(reason || "Baseline complete — RL adaptive mode is now active.");
      } else if (action === "Follow-up" && reason) {
        setStageHint(reason);
      } else if (action && baselineDone) {
        setStageHint(reason || "");
      }
    },
    onCodeResult: (payload) => setCodeResult(payload),
    onHint: (payload) => {
      setHintLoading(false);
      setHint(payload?.text || "No hint available for this question.");
    },
    // The backend already persisted this event before sending it (see
    // InterviewOrchestrator._check_and_persist_new_milestones) -- queue it for
    // display; de-dupe since a reconnect-triggered replay (see the effect below)
    // can legitimately deliver the same unacknowledged event again.
    onMilestone: (payload) => {
      if (!payload?.id || shownMilestoneIdsRef.current.has(payload.id)) return;
      shownMilestoneIdsRef.current.add(payload.id);
      setMilestoneQueue((q) => [...q, payload]);
    },
    onEnd: (payload) => {
      setPhase("done");
      clearInterval(timerRef.current);
      if (payload?.report_id) setSession(s => ({ ...s, report_id: payload.report_id }));
      setTimeout(() => navigate("report"), 1500);
    },
    onError: (err) => {
      if (evalTimeoutRef.current) { clearTimeout(evalTimeoutRef.current); evalTimeoutRef.current = null; }
      setHintLoading(false);
      if (phaseRef.current === "evaluating") {
        setPhase("question");
        clearTimeout(stageTimerRef.current);
        setProcessingStage(null);
        setStageHint("Evaluation interrupted. Submit your answer again.");
      }
      console.error("[Interview error]", err);

    },
  });

  // Session timer
  useEffect(() => {
    timerRef.current = setInterval(() => {
      setTimeLeft(t => {
        if (t <= 1) { clearInterval(timerRef.current); send("end_session", {}); return 0; }
        return t - 1;
      });
    }, 1000);
    return () => clearInterval(timerRef.current);
  }, []);

  useEffect(() => {
    if (connected && showStartScreen) setStartStep(2);
  }, [connected, showStartScreen]);

  // Reconnect replay (Case A in the Phase 7 spec): on (re)connect, fetch anything
  // already persisted for this session that hasn't been acknowledged yet, so a
  // disconnect between the celebration showing and the ack landing doesn't lose it.
  useEffect(() => {
    if (!connected || !sessionId) return;
    api.getSessionMilestones(sessionId)
      .then(({ events }) => {
        const pending = (events || []).filter(
          (e) => !e.acknowledged_at && !shownMilestoneIdsRef.current.has(e.id)
        );
        if (pending.length) {
          pending.forEach((e) => shownMilestoneIdsRef.current.add(e.id));
          setMilestoneQueue((q) => [...q, ...pending]);
        }
      })
      .catch(() => {}); // best-effort; the live WS push is the primary delivery path
  }, [connected, sessionId]);

  // Show one celebration at a time, in arrival order.
  useEffect(() => {
    if (!activeMilestone && milestoneQueue.length > 0) {
      setActiveMilestone(milestoneQueue[0]);
      setMilestoneQueue((q) => q.slice(1));
    }
  }, [activeMilestone, milestoneQueue]);

  const handleDismissMilestone = () => {
    const dismissed = activeMilestone;
    setActiveMilestone(null);
    if (dismissed?.id && sessionId) {
      // Fire-and-forget: if this fails (disconnect mid-ack), Case A above re-shows
      // the same event (de-duped by id) on the next reconnect -- it is never lost
      // and the underlying milestone is never double-counted either way, since
      // acknowledgement is purely a UI dismissal, not part of milestone detection.
      api.acknowledgeMilestone(sessionId, dismissed.id).catch(() => {});
    }
  };

  useEffect(() => {
    return () => {
      if (evalTimeoutRef.current) clearTimeout(evalTimeoutRef.current);
      clearTimeout(stageTimerRef.current);
    };
  }, []);

  const { isRecording, isPreparing, audioLevel, durationLabel, micError, startRecording, stopRecording } =
    useVoiceRecorder({
      sessionId,
      onTranscript: (text, _blob, analysis) => {
        setTranscript(prev => prev ? `${prev} ${text}` : text);
        setAudioAnalysis(analysis || null);
        setPhase("evaluating");
        setProcessingStage("scoring");
        clearTimeout(stageTimerRef.current);
        stageTimerRef.current = setTimeout(() => setProcessingStage("feedback"), 1800);
        if (evalTimeoutRef.current) clearTimeout(evalTimeoutRef.current);
        evalTimeoutRef.current = setTimeout(() => {
          if (phaseRef.current === "evaluating") {
            setPhase("question");
            setProcessingStage(null);
            setStageHint("Evaluation took too long. You can retry.");
          }
        }, 20000);
        send("voice_answer", { transcript: text, question_id: question?.id });
      },
    });

  const handleStopRecording = () => {
    setProcessingStage("transcribing");
    stopRecording();
  };

  // Keyboard shortcut: Space starts/stops recording on the voice panel, so the
  // candidate never has to reach for the mouse mid-answer. Ignored while any
  // text input/textarea/the Monaco editor has focus, so it never eats a space
  // the user typed, and while TTS/evaluation/hint-loading has the mic disabled.
  useEffect(() => {
    const onKeyDown = (e) => {
      if (e.code !== "Space" && e.key !== " ") return;
      if (panel !== PANEL.VOICE || !question || phase === "evaluating" || ttsActive) return;
      const el = document.activeElement;
      const tag = el?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || el?.isContentEditable || el?.closest?.(".monaco-editor")) return;
      e.preventDefault();
      if (isRecording) handleStopRecording();
      else if (!isPreparing) startRecording();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [panel, question, phase, ttsActive, isRecording, isPreparing, startRecording, stopRecording]);

  const handleRunCode = async () => {
    if (!code.trim()) return;
    setIsRunningCode(true);
    try {
      const result = await api.runCode(code, sessionId);
      setCodeResult(result);
      send("code_submission", {
        code,
        question_id: question?.id,
        // Lets the backend dedupe a retried/duplicated WS message against the same
        // logical submission (survives reconnects, unlike an in-memory flag).
        client_submission_id: (crypto.randomUUID?.() || `${Date.now()}-${Math.random()}`),
        stdout: result.stdout,
        stderr: result.stderr,
        passed: result.passed,
        tests_passed: result.tests_passed ?? (result.passed ? 1 : 0),
        tests_total:  result.tests_total  ?? 1,
      });
    } catch (e) {
      setCodeResult({ error: e.message });
    } finally {
      setIsRunningCode(false);
    }
  };

  const handleRequestHint = () => {
    if (!question || hintLoading || hintUsedFor === question.id || phase === "evaluating") return;
    setHintLoading(true);
    setHintUsedFor(question.id);
    send("request_hint", { question_id: question.id });
  };

  const handleSkip = () => {

    window.speechSynthesis.cancel();
    setTtsActive(false);
    if (evalTimeoutRef.current) { clearTimeout(evalTimeoutRef.current); evalTimeoutRef.current = null; }
    setStageHint("No worries — moving to the next question.");
    send("skip_question", { question_id: question?.id });
    setAwaitingNext(false);
    setPhase("waiting");
  };

  const handleNextQuestion = () => {
    if (!awaitingNext) return;
    setAwaitingNext(false);
    setPhase("waiting");
    setStageHint("");
    send("next_question", { question_id: question?.id });
  };

  const handleRetry = () => {
    if (!awaitingNext) return;
    setAwaitingNext(false);
    setPhase("question");
    setTranscript("");
    setStageHint("Ready for another attempt. Apply the feedback and answer again.");
    send("retry_question", { question_id: question?.id });
  };

  const formatTime = (s) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  const progress     = Math.min(100, (questionIndex / totalQuestions) * 100);
  const timeWarning  = timeLeft < 120;

  if (phase === "done") {
    return (
      <div className="interview-page page completion-screen">
        <div className="completion-card">
          <img src={interviewCompleteTrophyImg} alt="Interview Completed!" width={237} height={141} className="completion-trophy" />
          <p className="completion-copy">Generating your report...</p>
        </div>
      </div>
    );
  }

  return (
    <div className="interview-page page">

      <Celebration event={activeMilestone} onDismiss={handleDismissMilestone} />

      {/* Visual-only: announces a real difficulty change received over the WS. */}
      <DifficultyShift difficulty={difficulty} decision={lastDifficultyDecision} />

      {/* Startup overlay */}
      {showStartScreen && (
        <div className="startup-overlay" aria-live="polite">
          <div className="startup-card">
            <div className="startup-logo brand-identity brand-animate">
              <span className="brand-mark" aria-hidden="true"><img className="brand-mark-img" src="/prepaired-logo.png" alt="" /></span>
              <span className="topbar-logo">
                <span className="brand-word">Prep<span className="brand-ai">AI</span>red</span>
                <span className="brand-tag"> | Interview Preparation Platform</span>
              </span>
            </div>
            <div className="startup-spinner" />
            <h3>Setting up your interview</h3>
            <p>
              {!connected
                ? "Connecting to your interview session..."
                : question
                  ? "First question is ready. Starting now..."
                  : "Preparing your first adaptive question..."}
            </p>
            <div className="startup-steps">
              <span className={`step-dot ${startStep >= 1 ? "active" : ""}`}>Connect</span>
              <span className={`step-dot ${startStep >= 2 ? "active" : ""}`}>Initialize</span>
              <span className={`step-dot ${startStep >= 3 ? "active" : ""}`}>Start</span>
            </div>
          </div>
        </div>
      )}

      {/* Evaluating overlay */}
      {phase === "evaluating" && (
        <div className="evaluating-overlay" aria-live="polite">
          <div className="evaluating-card">
            <div className="evaluating-bars"><span /><span /><span /></div>
            <h4>Evaluating your answer</h4>
            <p>Checking technical depth, concept coverage, and reasoning quality...</p>
          </div>
        </div>
      )}

      {/* ── Topbar ───────────────────────────────────────────── */}
      <div className="interview-topbar">
        <span className="brand-identity brand-animate" style={{ fontSize: 16 }}>
          <span className="brand-mark" aria-hidden="true"><img className="brand-mark-img" src="/prepaired-logo.png" alt="" /></span>
          <span className="topbar-logo">
            <span className="brand-word">Prep<span className="brand-ai">AI</span>red</span>
            <span className="brand-tag"> | Adaptive Interview</span>
          </span>
        </span>

        <div className="interview-progress-wrap">
          <div className="progress-bar" style={{ width: 200 }}>
            <div className="progress-fill" style={{ width: `${progress}%` }} />
          </div>
          <span style={{ fontSize: 12, color: "var(--text-2)" }}>{questionProgressLabel({ isFollowup, questionIndex, totalQuestions })}</span>
          <ComboMeter feedback={feedback} />
        </div>

        <div className="interview-topbar-right">
          <div className={`timer-pill ${timeWarning ? "warning" : ""}`}>
            <span className="timer-dot" />
            {formatTime(timeLeft)}
          </div>
          <div className={`conn-indicator ${connected ? "online" : "offline"}`}>
            {connected ? "Connected" : "Reconnecting…"}
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => {
              if (window.confirm("Leave this interview? Answers already submitted are saved and will appear in your progress.")) navigate("dashboard");
            }}
          >
            <Icon name="logout" size={14} /> Leave
          </button>
        </div>
      </div>

      {/* ── Main layout ──────────────────────────────────────── */}
      <div className="interview-layout">

        {/* Left: avatar + question + feedback */}
        <div className="interview-left">
          {/* Unified Question Card with Integrated AI Interviewer -- hidden once
              feedback has arrived for this turn, so only the Feedback & Analysis
              card shows (avoids a truncated, half-collapsed remnant of this card
              sitting above the feedback). */}
          {!feedback && (
            <InterviewerAvatar
              question={question}
              questionIndex={questionIndex}
              totalQuestions={totalQuestions}
              difficulty={difficulty}
              followUpQueued={followUpQueued}
              isFollowup={isFollowup}
              session={session}
              baselineDone={baselineDone}
              stageHint={stageHint}
              lastDifficultyDecision={lastDifficultyDecision}
              ttsActive={ttsActive}
              isThinking={phase === "evaluating"}
              processingStage={phase === "evaluating" ? processingStage : null}
              onSkip={handleSkip}
              connected={connected}
              onHint={handleRequestHint}
              hintLoading={hintLoading}
              hintDisabled={!question || hintUsedFor === question?.id}
              hint={hint}
            />
          )}

          {/* Rich Feedback Card */}
          <div ref={feedbackRef}>
            {feedback && (
              <FeedbackCard
                feedback={feedback}
                onNext={handleNextQuestion}
                awaitingNext={awaitingNext}
                onRetry={handleRetry}
              />
            )}
          </div>
        </div>

        {/* Right: answer panel + stats sidebar */}
        <div className="interview-right">
          {/* Panel toggle */}
          <div className="panel-toggle">
            <div className="pill-tabs">
              <button className={`pill-tab ${panel === PANEL.VOICE ? "active" : ""}`}
                onClick={() => setPanel(PANEL.VOICE)}>
                <Icon name="mic" size={14} /> Voice Answer
              </button>
              <button className={`pill-tab ${panel === PANEL.CODE ? "active" : ""}`}
                onClick={() => setPanel(PANEL.CODE)}>
                <Icon name="code" size={14} /> Code Answer
              </button>
            </div>
          </div>

          {/* Voice panel */}
          {panel === PANEL.VOICE && (
            <div className="card voice-panel">
              <div className="voice-status">
                {isRecording ? (
                  <span className="badge badge-danger" style={{ animation: "pulse-ring 1s infinite" }}>
                    ● Recording {durationLabel}
                  </span>
                ) : phase === "evaluating" ? (
                  <span className="badge badge-warn">Evaluating…</span>
                ) : (
                  <span className="badge badge-neutral">Ready</span>
                )}
              </div>

              <div className="waveform-container">
                <VoiceOrb
                  state={isRecording ? "listening" : phase === "evaluating" ? "thinking" : ttsActive ? "speaking" : "idle"}
                  level={audioLevel}
                  size={84}
                >
                  <Icon name="mic" size={20} />
                </VoiceOrb>
                <WaveformBar level={audioLevel} isActive={isRecording} />
                {isRecording && (
                  <img src={speakingWaveformImg} alt="" aria-hidden="true" className="speaking-waveform-glow" />
                )}
              </div>

              <div className="voice-controls">
                {!isRecording ? (
                  <button className="btn btn-primary record-btn"
                    onClick={startRecording}
                    disabled={isPreparing || phase === "evaluating" || !question}>
                    {isPreparing ? <span className="spinner" /> : <Icon name="mic" size={16} />} Start Recording
                  </button>
                ) : (
                  <button className="btn btn-danger record-btn" onClick={handleStopRecording}>
                    <Icon name="stop" size={16} /> Stop & Submit
                  </button>
                )}
              </div>

              {micError && (
                <div style={{
                  marginTop: 10,
                  padding: "10px 12px",
                  borderRadius: 10,
                  background: "rgba(255,79,106,0.12)",
                  border: "1px solid rgba(255,79,106,0.35)",
                  color: "var(--danger)",
                  fontSize: 12,
                  lineHeight: 1.45,
                }}>
                  {micError}
                </div>
              )}

              {transcript && (
                <div className="transcript-box">
                  <div style={{ fontSize: 11, color: "var(--text-3)", marginBottom: 6, fontFamily: "Syne", textTransform: "uppercase", letterSpacing: "0.04em" }}>
                    Live Transcript
                  </div>
                  <p style={{ fontSize: 13, color: "var(--text-2)", lineHeight: 1.6 }}>
                    {transcript}
                    {isRecording && <span style={{ animation: "blink 1s infinite" }}>▌</span>}
                  </p>
                </div>
              )}

              {/* Audio confidence mini-panel */}
              {audioAnalysis && !audioAnalysis.error && (
                <div className="transcript-box" style={{ marginBottom: 0 }}>
                  <div style={{ fontSize: 11, color: "var(--text-3)", marginBottom: 8, fontFamily: "Syne", textTransform: "uppercase", letterSpacing: "0.04em" }}>
                    Voice Analysis
                  </div>
                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 8 }}>
                    <span className="badge badge-accent">
                      Clarity: {(audioAnalysis.confidence_score ?? 1) >= 0.7 ? "High" : (audioAnalysis.confidence_score ?? 1) >= 0.4 ? "Moderate" : "Low"}
                    </span>
                    <span className="badge badge-neutral">{audioAnalysis.label || "Detected"}</span>
                  </div>
                  <div style={{ fontSize: 12, color: "var(--text-2)", display: "flex", flexDirection: "column", gap: 3 }}>
                    <span>Speaking rate: {audioAnalysis?.transcription?.true_speaking_rate ?? 0} WPM</span>
                    <span>Pauses: {audioAnalysis?.transcription?.pause_count ?? 0}</span>
                    {audioAnalysis?.linguistic?.filler_count > 0 && (
                      <span style={{ color: "var(--warn)" }}>
                        Fillers detected: {audioAnalysis.linguistic.filler_count}
                      </span>
                    )}
                  </div>
                </div>
              )}

              <p className="voice-tip" style={{ marginTop: 12 }}>
                Speak clearly. Explain reasoning aloud — partial answers earn partial credit.
                {" "}Press <kbd className="kbd-key">Space</kbd> to {isRecording ? "stop & submit" : "start recording"}.
              </p>
            </div>
          )}

          {/* Code panel */}
          {panel === PANEL.CODE && (
            <div className="card code-panel">
              <div className="code-panel-header">
                <span className="code-panel-title">
                  <Icon name="code" size={14} /> C Language — GCC Sandbox
                </span>
                <button className="btn btn-primary btn-sm" onClick={handleRunCode} disabled={isRunningCode}>
                  {isRunningCode ? <span className="spinner" style={{ width: 14, height: 14 }} /> : <Icon name="play" size={13} />} Run Code
                </button>
              </div>

              <div className="editor-wrap">
                <MonacoEditor value={code} onChange={setCode} height="100%" sessionId={sessionId} />
              </div>

              {codeResult && (
                <div className={`code-output fade-up ${codeResult.error || codeResult.stderr ? "error" : codeResult.passed ? "passed" : "failed"}`}>
                  {codeResult.passed !== undefined && (
                    <div className="output-status">
                      <Icon name={codeResult.passed ? "check" : "alert"} size={15}
                        className={codeResult.passed ? "fc-test-icon-pass" : "fc-test-icon-fail"} />
                      {codeResult.passed ? "All test cases passed" : "Some test cases failed"}
                    </div>
                  )}
                  {codeResult.stdout && <pre className="output-pre">{codeResult.stdout}</pre>}
                  {codeResult.stderr && <pre className="output-pre error-pre">{codeResult.stderr}</pre>}
                  {codeResult.error  && <pre className="output-pre error-pre">{codeResult.error}</pre>}
                  {codeResult.execution_time_ms && (
                    <div className="code-output-timing">
                      <Icon name="clock" size={12} /> {codeResult.execution_time_ms}ms
                    </div>
                  )}
                </div>
              )}
            </div>
          )}

          {/* Sidebar stats (collapsible — keeps the answer panel, especially the code editor, visible) */}
          <button
            type="button"
            className="sidebar-stats-toggle"
            onClick={() => setStatsCollapsed((c) => !c)}
            aria-expanded={!statsCollapsed}
          >
            <span>Session Info</span>
            <span className={`sidebar-stats-chevron ${statsCollapsed ? "" : "open"}`}>▾</span>
          </button>

          {!statsCollapsed && (
            <div className="sidebar-stats">
              <div className="card stat-card">
                <DifficultyTracker current={difficulty} history={diffHistory} />
                {diffHistory.length > 1 && (
                  <div style={{ marginTop: 12 }}>
                    <DifficultyStaircase
                      levels={diffHistory}
                      height={96}
                      stepLabel={(i) => (i === 0 ? "Start" : `#${i}`)}
                      ariaLabel="Difficulty changes this session"
                    />
                  </div>
                )}
              </div>

              <div className="card stat-card">
                <div style={{ fontSize: 11, color: "var(--text-3)", textTransform: "uppercase", letterSpacing: "0.05em", fontFamily: "Syne", fontWeight: 600, marginBottom: 10 }}>
                  Session Progress
                </div>
                <div className="progress-bar" style={{ marginBottom: 8 }}>
                  <div className="progress-fill" style={{ width: `${progress}%` }} />
                </div>
                <div style={{ fontSize: 12, color: "var(--text-2)" }}>
                  {isFollowup
                    ? questionProgressLabel({ isFollowup, questionIndex, totalQuestions })
                    : `${questionIndex} of ${totalQuestions} questions`}
                </div>
                {!baselineDone && session?.interview_mode === "demo_rl" && (
                  <div style={{ fontSize: 11, color: "var(--warn)", marginTop: 6 }}>
                    Baseline phase — RL activates after Q2
                  </div>
                )}
                {baselineDone && session?.interview_mode === "demo_rl" && (
                  <div style={{ fontSize: 11, color: "var(--accent)", marginTop: 6 }}>
                    RL adaptive mode active
                  </div>
                )}
              </div>

              {candidate && (
                <div className="card stat-card">
                  <div style={{ fontSize: 11, color: "var(--text-3)", textTransform: "uppercase", letterSpacing: "0.05em", fontFamily: "Syne", fontWeight: 600, marginBottom: 10 }}>
                    Candidate
                  </div>
                  <div style={{ fontSize: 13, fontWeight: 600 }}>{candidate.name}</div>
                  <div style={{ fontSize: 12, color: "var(--text-3)" }}>{candidate.college}</div>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
