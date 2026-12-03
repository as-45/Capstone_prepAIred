import { useContext, useState } from "react";
import { SessionContext } from "./contexts";
import Shell from "./Shell";
import { api } from "./api";
import { startPractice } from "./practice";
import { ErrorState, Icon, Skeleton, tzOffsetMinutes, useAsync } from "./ui";
import { LevelCard, SkillMap } from "./GameWidgets";
import { useFocusMode } from "./game";
import "./game.css";

/**
 * Achievements: level/XP and skill map. Read-only view over the existing
 * dashboard API; the only action is the existing
 * "start a practice session" flow when a skill node is clicked.
 */
export default function Achievements({ navigate }) {
  const { candidate, setSession } = useContext(SessionContext);
  const [focus, setFocus] = useFocusMode();
  const [busyTopic, setBusyTopic] = useState(null);
  const [actionError, setActionError] = useState("");

  const { data, loading, error, reload } = useAsync(async () => {
    if (!candidate?.id) return null;
    const tz = tzOffsetMinutes();
    const dash = await api.getDashboard(candidate.id, tz);
    return { dash };
  }, [candidate?.id]);

  const practice = async (topicKey) => {
    setActionError("");
    setBusyTopic(topicKey);
    try {
      const created = await startPractice({ candidate, topics: [topicKey] });
      setSession(created);
      navigate("interview");
    } catch (e) {
      setActionError(e?.message || "Could not start a practice session.");
    } finally {
      setBusyTopic(null);
    }
  };

  return (
    <Shell page="achievements" navigate={navigate} title="Achievements"
      subtitle="Level and skill map, built from your stored practice history">
      {focus ? (
        <div className="panel">
          <p style={{ marginBottom: 12 }}>Focus mode is on, so game elements (levels, skill map, combos, session summaries) are hidden.</p>
          <button type="button" className="btn btn-primary btn-sm" onClick={() => setFocus(false)}>
            <Icon name="gamepad" size={14} /> Show game elements
          </button>
        </div>
      ) : (
        <>
          {actionError && <div className="toast" role="alert" style={{ marginBottom: 14 }}>{actionError}</div>}
          {error && <div className="panel"><ErrorState error={error} onRetry={reload} what="your achievements" /></div>}
          {loading && (
            <div className="stack" aria-busy="true">
              <div className="panel"><Skeleton height={60} /></div>
              <div className="panel"><Skeleton height={220} /></div>
            </div>
          )}
          {data?.dash && (
            <div className="stack">
              <section className="panel fade-up" aria-label="Level">
                <LevelCard xp={data.dash.totals?.credits_earned ?? 0} />
              </section>

              <section className="panel fade-up stagger-1" aria-labelledby="skill-h">
                <div className="panel-head">
                  <div>
                    <h3 id="skill-h">Skill map</h3>
                    <p>Topics you have practiced, grouped by mastery. Ring fill and centre number = your average score there. Click a topic to start a short practice session on it.</p>
                  </div>
                </div>
                <SkillMap topics={data.dash.topics || []} onPractice={practice} busyTopic={busyTopic} onExplore={() => navigate("topics")} />
              </section>
            </div>
          )}
        </>
      )}
    </Shell>
  );
}
