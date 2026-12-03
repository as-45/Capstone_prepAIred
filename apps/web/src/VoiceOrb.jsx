import "./VoiceOrb.css";

const STATE_LABEL = {
  idle: "Ready",
  listening: "Listening",
  thinking: "Thinking",
  speaking: "Interviewer speaking",
};

/**
 * Audio-reactive orb for the voice panel. Purely visual:
 *  - `state` comes from state the interview room already tracks
 *    (recording / evaluating / TTS active / idle);
 *  - `level` is the live 0-1 microphone RMS level that useVoiceRecorder
 *    already measures (no extra audio capture is started here).
 * All motion is CSS (transforms/opacity driven by the --lvl custom property),
 * so it stays cheap and is switched off by prefers-reduced-motion.
 */
export default function VoiceOrb({ state = "idle", level = 0, size = 96, children }) {
  const safeState = STATE_LABEL[state] ? state : "idle";
  const lvl = safeState === "listening" ? Math.max(0, Math.min(1, Number(level) || 0)) : 0;
  return (
    <div
      className={`vorb vorb-${safeState}`}
      style={{ "--lvl": lvl.toFixed(3), "--size": `${size}px` }}
      data-state={safeState}
      title={STATE_LABEL[safeState]}
      aria-hidden="true"
    >
      <span className="vorb-halo" />
      <span className="vorb-ring vorb-ring-1" />
      <span className="vorb-ring vorb-ring-2" />
      <span className="vorb-core">
        <span className="vorb-blob vorb-blob-1" />
        <span className="vorb-blob vorb-blob-2" />
        <span className="vorb-blob vorb-blob-3" />
        <span className="vorb-gloss" />
      </span>
      {children && <span className="vorb-icon">{children}</span>}
    </div>
  );
}
