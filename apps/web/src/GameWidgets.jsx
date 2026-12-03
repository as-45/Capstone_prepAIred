import { useEffect, useState } from "react";
import { formatXp, levelInfo, masteryOf } from "./game";
import "./game.css";

/**
 * Level + XP bar. XP is the candidate's stored lifetime credits (see game.js);
 * the level/title is a cosmetic label on top of it.
 */
export function LevelCard({ xp = 0, compact = false, animateFrom = null }) {
  const info = levelInfo(xp);
  // Optional "fill from" animation: start the bar at `animateFrom` XP's position
  // (same level only), then grow to the real value.
  const fromInfo = animateFrom !== null ? levelInfo(animateFrom) : null;
  const startFrac = fromInfo && fromInfo.level === info.level ? fromInfo.frac : 0;
  const [frac, setFrac] = useState(animateFrom !== null ? startFrac : info.frac);
  useEffect(() => {
    if (animateFrom === null) { setFrac(info.frac); return undefined; }
    const t = setTimeout(() => setFrac(info.frac), 350);
    return () => clearTimeout(t);
  }, [info.frac, animateFrom]);

  return (
    <div className={`level-card${compact ? " compact" : ""}`}>
      <div className="level-hex" aria-hidden="true">
        <span className="level-hex-num">{info.level}</span>
      </div>
      <div className="level-body">
        <div className="level-row">
          <span className="level-title">Level {info.level} · {info.title}</span>
          <span className="level-xp">{`${formatXp(info.xp)} XP`}</span>
        </div>
        <div className="xp-track" role="progressbar" aria-valuemin={0} aria-valuemax={info.need}
          aria-valuenow={Math.round(info.into * 10) / 10} aria-label={`Level ${info.level} progress`}>
          <div className="xp-fill" style={{ width: `${frac * 100}%` }} />
        </div>
        {!compact && (
          <div className="level-sub">{`${formatXp(info.toNext)} XP to Level ${info.level + 1}`} · XP = credits you have earned</div>
        )}
      </div>
    </div>
  );
}

const TIERS = [
  { key: "mastered", label: "Mastered" },
  { key: "practicing", label: "Practicing" },
  { key: "weak", label: "Needs work" },
];

/**
 * Skill map: one node per topic the candidate has actually practiced, exactly
 * as stored (dashboard `topics`; question-bank topic names, not remapped onto
 * any other catalogue), grouped by mastery tier. Ring fill = stored average
 * score for that topic. Clicking a node calls `onPractice(topic)` (the
 * existing practice flow, on that same bank topic).
 */
export function SkillMap({ topics = [], onPractice, busyTopic = null, onExplore }) {
  const scored = topics.filter((t) => typeof t.avg_score === "number");
  if (!scored.length) {
    return (
      <div className="skill-empty">
        <p className="small faint">Your skill map fills in as you answer questions in different topics.</p>
        {onExplore && <button type="button" className="btn btn-primary btn-sm" onClick={onExplore}>Pick topics to practice</button>}
      </div>
    );
  }
  const tiers = TIERS.map((tier) => ({
    ...tier,
    nodes: scored
      .filter((t) => masteryOf(t).key === tier.key)
      .sort((a, b) => b.avg_score - a.avg_score),
  }));

  return (
    <div className="skill-map">
      {tiers.map((tier) => (
        <div className={`skill-track tier-${tier.key}`} key={tier.key}>
          <div className="skill-track-head">
            <span><i className={`lg m-${tier.key}`} /> {tier.label}</span>
            <span className="small faint">{tier.nodes.length} topic{tier.nodes.length === 1 ? "" : "s"}</span>
          </div>
          {tier.nodes.length === 0 ? (
            <p className="small faint">None yet.</p>
          ) : (
            <div className="skill-nodes">
              {tier.nodes.map((t, i) => {
                const m = masteryOf(t);
                const pct = Math.round(t.avg_score * 100);
                const name = t.label || String(t.topic).replace(/_/g, " ");
                const detail = `${m.label} · average ${pct}% over ${t.attempts} attempt${t.attempts === 1 ? "" : "s"}`;
                return (
                  <button
                    type="button"
                    key={t.topic}
                    className={`skill-node m-${m.key}${t.low_data ? " low" : ""}`}
                    style={{ "--p": pct, "--i": i }}
                    onClick={() => onPractice?.(t.topic)}
                    disabled={!onPractice || !!busyTopic}
                    title={`${name}: ${detail}. Click to practice.`}
                    aria-label={`${name}: ${detail}. Start a practice session.`}
                  >
                    <span className="skill-ring" aria-hidden="true">
                      <span className="skill-core">{busyTopic === t.topic ? <span className="spinner" /> : `${pct}`}</span>
                    </span>
                    <span className="skill-label">{name}</span>
                  </button>
                );
              })}
            </div>
          )}
        </div>
      ))}
      <div className="skill-legend" aria-hidden="true">
        <span><i className="lg m-mastered" />Mastered: 60%+ average with 3+ attempts</span>
        <span><i className="lg m-practicing" />Practicing: 40–60%, or 60%+ with fewer than 3 attempts</span>
        <span><i className="lg m-weak" />Needs work: below 40%</span>
        <span>Dashed centre = fewer than 3 attempts</span>
      </div>
      {onExplore && (
        <button type="button" className="btn btn-ghost btn-sm" style={{ alignSelf: "flex-start" }} onClick={onExplore}>
          Practice new topics
        </button>
      )}
    </div>
  );
}

/** Badge cabinet: unlocked badges glow; locked ones show progress toward their rule. */
export function BadgeCabinet({ badges = [] }) {
  const groups = [...new Set(badges.map((b) => b.group))];
  const unlocked = badges.filter((b) => b.unlocked).length;
  return (
    <div className="badge-cabinet">
      <div className="small muted" style={{ marginBottom: 10 }}>{unlocked} of {badges.length} unlocked</div>
      {groups.map((g) => (
        <div key={g} className="badge-group">
          <div className="badge-group-title">{g}</div>
          <div className="badge-grid">
            {badges.filter((b) => b.group === g).map((b, i) => (
              <div key={b.id} className={`badge-tile${b.unlocked ? " unlocked" : ""}`} style={{ "--i": i }}
                title={b.rule}>
                <span className="badge-medal" aria-hidden="true">{b.unlocked ? b.icon : "🔒"}</span>
                <span className="badge-name">{b.name}</span>
                <span className="badge-rule">{b.rule}</span>
                {b.unlocked ? (
                  <span className="badge-state ok">Unlocked</span>
                ) : b.available ? (
                  <>
                    <span className="badge-progress" aria-hidden="true"><span style={{ width: `${b.frac * 100}%` }} /></span>
                    <span className="badge-state">{`${formatXp(Math.min(b.current, b.target))} / ${b.target}`}</span>
                  </>
                ) : (
                  <span className="badge-state">No data yet</span>
                )}
              </div>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}
