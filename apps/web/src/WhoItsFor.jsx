import Shell from "./Shell";
import { Icon } from "./ui";
import "./WhoItsFor.css";
import HowItWorksScene from "./HowItWorksScene";

const AUDIENCES = [
  {
    icon: "book",
    title: "Students prepping for campus placements",
    body: "Engineering and CS students who need reps on core C programming and DSA rounds before on-campus drives.",
  },
  {
    icon: "flame",
    title: "Freshers facing their first technical interview",
    body: "Walk into a first job interview having already answered C and DSA questions out loud, with feedback on what to fix.",
  },
  {
    icon: "chart",
    title: "Working developers preparing for lateral moves",
    body: "Brush up on fundamentals at your own pace, with difficulty that adapts upward as your answers get stronger.",
  },
  {
    icon: "mic",
    title: "Anyone who wants to practice speaking answers out loud",
    body: "Interviews are verbal. Answer by voice or by typing, and get used to explaining your reasoning under time pressure.",
  },
];

export default function WhoItsFor({ navigate }) {
  return (
    <Shell
      page="who-its-for"
      navigate={navigate}
      title="Who PrepAIred is for"
      subtitle="Built around C and DSA technical interview practice, with adaptive difficulty and real-time feedback."
    >
      <div className="audience-grid">
        {AUDIENCES.map((a) => (
          <div key={a.title} className="card audience-card">
            <span className="audience-icon"><Icon name={a.icon} size={20} /></span>
            <h3>{a.title}</h3>
            <p>{a.body}</p>
          </div>
        ))}
      </div>

      <div className="card audience-cta">
        <div>
          <h3 style={{ marginBottom: 6 }}>Ready to try a round?</h3>
          <p style={{ margin: 0, color: "var(--text-2)" }}>
            Pick your C and DSA topics and the difficulty will adapt to your answers as you go.
          </p>
        </div>
        <button type="button" className="btn btn-primary" onClick={() => navigate("topics")}>
          Start practicing <Icon name="arrow" size={15} />
        </button>
      </div>

      <section className="card hiw-section" aria-labelledby="hiw-section-h">
        <div className="hiw-section-head">
          <h3 id="hiw-section-h">How a round works</h3>
          <p>A miniature of the app: a question is posed, you answer, the answer is scored, the difficulty adapts and the next question follows.</p>
        </div>
        <HowItWorksScene />
      </section>
    </Shell>
  );
}
