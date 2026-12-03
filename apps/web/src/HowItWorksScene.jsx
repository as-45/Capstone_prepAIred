import "./HowItWorksScene.css";

/**
 * Always-playing cartoon of one PrepAIred round, drawn in SVG and animated
 * with CSS only (no video file, no controls, no JS timers). One 24 s loop:
 *
 *   1. the AI interviewer poses a spoken question (Level 2)
 *   2. the candidate answers out loud (live transcript)
 *   3. the answer is scored (semantic match, concept coverage, relevance)
 *   4. the difficulty controller picks easier / same / harder (here: harder)
 *   5. the next question is posed (Level 3, coding) and the candidate writes
 *      C code that is compiled and run in the sandbox
 *
 * Purely illustrative: the bars carry no numbers and nothing here is real
 * data. With "reduce motion" on, it shows a still frame of steps 1-2.
 */
const STEPS = ["Question posed", "You answer", "Answer scored", "Difficulty adapts", "Next question"];
const CODE = [
  "Node *reverse(Node *head) {",
  "  Node *prev = NULL;",
  "  while (head) { Node *n = head->next;",
  "    head->next = prev; prev = head; head = n; }",
  "  return prev; }",
];
const WAVE = [0, 1, 2, 3, 4];

export default function HowItWorksScene() {
  return (
    <svg
      className="hiw"
      viewBox="0 0 1000 440"
      preserveAspectRatio="xMidYMid meet"
      role="img"
      aria-labelledby="hiw-title hiw-desc"
    >
      <title id="hiw-title">How a PrepAIred round works</title>
      <desc id="hiw-desc">
        Animated illustration: the AI interviewer asks a question, you answer out loud, your answer is scored,
        the difficulty adapts, and the next question (here a harder coding question) is posed.
      </desc>
      <defs>
        <radialGradient id="hiw-glow" cx="50%" cy="35%" r="65%">
          <stop offset="0%" stopColor="var(--accent)" stopOpacity="0.10" />
          <stop offset="100%" stopColor="var(--accent)" stopOpacity="0" />
        </radialGradient>
      </defs>

      {/* stage */}
      <rect x="0" y="0" width="1000" height="440" rx="18" className="hiw-bg" />
      <rect x="0" y="0" width="1000" height="440" rx="18" fill="url(#hiw-glow)" />

      {/* difficulty HUD */}
      <g className="hiw-hud">
        <text x="782" y="44" className="hiw-hud-label">Difficulty</text>
        {[0, 1, 2, 3, 4].map((i) => (
          <rect key={i} x={866 + i * 17} y="31" width="12" height="16" rx="3" className="hiw-pip" />
        ))}
        <rect x="866" y="31" width="12" height="16" rx="3" className="hiw-pip on" />
        <rect x="883" y="31" width="12" height="16" rx="3" className="hiw-pip on" />
        <rect x="900" y="31" width="12" height="16" rx="3" className="hiw-pip on hiw-pip3" />
      </g>

      {/* ── AI interviewer ── */}
      <g className="hiw-bot">
        <line x1="140" y1="118" x2="140" y2="100" className="hiw-stroke" />
        <circle cx="140" cy="95" r="7" className="hiw-antenna" />
        <rect x="90" y="118" width="100" height="82" rx="22" className="hiw-bot-head" />
        <rect x="102" y="132" width="76" height="54" rx="14" className="hiw-bot-face" />
        <g className="hiw-blink">
          <circle cx="124" cy="152" r="7" className="hiw-bot-eye" />
          <circle cx="156" cy="152" r="7" className="hiw-bot-eye" />
        </g>
        <rect x="128" y="168" width="24" height="4" rx="2" className="hiw-bot-eye" />
        <g className="hiw-bot-talk">
          <ellipse cx="140" cy="170" rx="11" ry="6" className="hiw-bot-mouth" />
        </g>
        <rect x="100" y="208" width="80" height="70" rx="18" className="hiw-bot-body" />
        <circle cx="140" cy="236" r="9" className="hiw-antenna" />
        <rect x="78" y="216" width="16" height="44" rx="8" className="hiw-bot-body" />
        <rect x="186" y="216" width="16" height="44" rx="8" className="hiw-bot-body" />
      </g>
      <text x="140" y="310" className="hiw-name">AI interviewer</text>

      {/* ── candidate ── */}
      <rect x="752" y="298" width="220" height="7" rx="3.5" className="hiw-desk" />
      <g className="hiw-cand">
        <rect x="846" y="214" width="70" height="86" rx="24" className="hiw-hoodie" />
        <path d="M858 246 Q 838 268 824 286" className="hiw-arm" />
        <circle cx="822" cy="288" r="8" fill="#f1c27d" />
        <circle cx="881" cy="180" r="31" fill="#f1c27d" />
        <path d="M850 176 Q 852 142 884 144 Q 914 146 912 178 Q 902 160 880 162 Q 862 162 850 176 Z" fill="#3b2a20" />
        <g className="hiw-blink hiw-blink-2">
          <circle cx="870" cy="184" r="3.4" fill="#24201c" />
          <circle cx="893" cy="184" r="3.4" fill="#24201c" />
        </g>
        <path d="M872 198 Q 881 204 890 198" fill="none" stroke="#24201c" strokeWidth="2.4" strokeLinecap="round" />
        <g className="hiw-cand-talk">
          <ellipse cx="881" cy="199" rx="7" ry="5" fill="#7a2f2f" className="hiw-cand-mouth" />
        </g>
      </g>
      {/* laptop (back of the lid faces us) */}
      <path d="M770 298 L 778 236 L 842 236 L 836 298 Z" className="hiw-laptop" />
      <path d="M770 298 L 778 236 L 842 236 L 836 298 Z" className="hiw-laptop-glow" />
      <circle cx="806" cy="266" r="6" className="hiw-laptop-logo" />
      {/* voice waveform */}
      <g className="hiw-voice">
        {WAVE.map((i) => (
          <rect key={i} x={800 + i * 9} y="150" width="5" height="26" rx="2.5" className="hiw-wave" style={{ animationDelay: `${i * 0.11}s` }} />
        ))}
      </g>
      <text x="881" y="330" className="hiw-name">You</text>

      {/* ── Q1 bubble (from interviewer) ── */}
      <g className="hiw-q1">
        <path d="M262 108 L 214 132 L 276 122 Z" className="hiw-bubble" />
        <rect x="250" y="26" width="500" height="104" rx="16" className="hiw-bubble" />
        <text x="272" y="56" className="hiw-tag">Q1 · Pointers · Level 2 · Spoken</text>
        <g className="hiw-reveal hiw-q1-text">
          <text x="272" y="86" className="hiw-q">What is the difference between a pointer</text>
          <text x="272" y="110" className="hiw-q">and an array in C?</text>
        </g>
      </g>

      {/* ── Q2 bubble (next question) ── */}
      <g className="hiw-q2">
        <path d="M262 108 L 214 132 L 276 122 Z" className="hiw-bubble hiw-bubble-2" />
        <rect x="250" y="26" width="500" height="104" rx="16" className="hiw-bubble hiw-bubble-2" />
        <text x="272" y="56" className="hiw-tag">Q2 · Linked Lists · Level 3 · Coding</text>
        <g className="hiw-reveal hiw-q2-text">
          <text x="272" y="86" className="hiw-q">Write a C function that reverses</text>
          <text x="272" y="110" className="hiw-q">a singly linked list.</text>
        </g>
      </g>

      {/* ── 2. spoken answer ── */}
      <g className="hiw-ans">
        <path d="M722 194 L 782 186 L 722 218 Z" className="hiw-bubble hiw-bubble-ans" />
        <rect x="290" y="156" width="440" height="116" rx="16" className="hiw-bubble hiw-bubble-ans" />
        <text x="312" y="184" className="hiw-tag hiw-tag-2">● Answering by voice · live transcript</text>
        <g className="hiw-reveal hiw-ans-1">
          <text x="312" y="214" className="hiw-a">“A pointer is a variable that holds an address;</text>
        </g>
        <g className="hiw-reveal hiw-ans-2">
          <text x="312" y="240" className="hiw-a">an array name refers to a fixed block of elements…”</text>
        </g>
      </g>

      {/* ── 3. scoring ── */}
      <g className="hiw-score">
        <rect x="290" y="152" width="420" height="152" rx="16" className="hiw-card" />
        <text x="312" y="180" className="hiw-card-title">Scoring your answer</text>
        {[
          ["Semantic match", 128],
          ["Concept coverage", 104],
          ["Relevance", 140],
        ].map(([label, w], i) => (
          <g key={label}>
            <text x="312" y={208 + i * 24} className="hiw-row">{label}</text>
            <rect x="460" y={199 + i * 24} width="180" height="10" rx="5" className="hiw-track" />
            <rect x="460" y={199 + i * 24} width={w} height="10" rx="5" className="hiw-fill" style={{ animationDelay: `${i * 0.3}s` }} />
          </g>
        ))}
        <g className="hiw-chip">
          <rect x="312" y="272" width="186" height="24" rx="12" className="hiw-ok" />
          <text x="405" y="289" className="hiw-ok-text">Feedback: Strong ✓</text>
        </g>
      </g>

      {/* ── 4. difficulty decision ── */}
      <g className="hiw-adapt">
        <rect x="290" y="152" width="420" height="152" rx="16" className="hiw-card" />
        <text x="312" y="180" className="hiw-card-title">Choosing the next difficulty</text>
        <text x="312" y="200" className="hiw-sub">Adaptive controller (PPO) with guardrails</text>
        {["Easier", "Same", "Harder ↑"].map((l, i) => (
          <g key={l}>
            <rect x={316 + i * 130} y="216" width="112" height="38" rx="12" className="hiw-opt" />
            <text x={372 + i * 130} y="240" className="hiw-opt-text">{l}</text>
          </g>
        ))}
        <rect x="576" y="216" width="112" height="38" rx="12" className="hiw-opt-pick" />
        <rect x="316" y="216" width="112" height="38" rx="12" className="hiw-selector" />
        <text x="500" y="287" className="hiw-level">Level 2 → Level 3</text>
      </g>

      {/* ── 5. coding answer ── */}
      <g className="hiw-code">
        <rect x="290" y="152" width="440" height="152" rx="14" className="hiw-editor" />
        <circle cx="308" cy="167" r="4" fill="#ff5f57" />
        <circle cx="322" cy="167" r="4" fill="#febc2e" />
        <circle cx="336" cy="167" r="4" fill="#28c840" />
        <text x="352" y="171" className="hiw-file">reverse.c</text>
        {CODE.map((line, i) => (
          <g key={i} className="hiw-reveal hiw-code-line" style={{ animationDelay: `${i * 0.35}s` }}>
            <text x="308" y={194 + i * 18} className="hiw-mono" xmlSpace="preserve">{line}</text>
          </g>
        ))}
        <g className="hiw-run">
          <rect x="474" y="276" width="240" height="22" rx="11" className="hiw-ok" />
          <text x="594" y="291" className="hiw-ok-text">▶ Compiled &amp; run in sandbox</text>
        </g>
      </g>

      {/* ── step timeline ── */}
      <line x1="100" y1="376" x2="900" y2="376" className="hiw-line" />
      <line x1="100" y1="376" x2="900" y2="376" className="hiw-line-fill" />
      {STEPS.map((s, i) => (
        <g key={s}>
          <circle cx={100 + i * 200} cy="376" r="15" className="hiw-dot" />
          <text x={100 + i * 200} y="381" className="hiw-dot-num">{i + 1}</text>
          <g className={`hiw-dot-on hiw-s${i + 1}`}>
            <circle cx={100 + i * 200} cy="376" r="17" className="hiw-dot-active" />
            <text x={100 + i * 200} y="381" className="hiw-dot-num on">{i + 1}</text>
          </g>
          <text x={100 + i * 200} y="414" className="hiw-step">{s}</text>
        </g>
      ))}
    </svg>
  );
}
