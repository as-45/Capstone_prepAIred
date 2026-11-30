import { useState } from "react";
import Shell from "./Shell";
import { Icon } from "./ui";
import "./FAQ.css";

const FAQS = [
  {
    q: "Is PrepAIred free to use?",
    a: "Yes. Sign in with your name and email and start practicing — there's no payment or subscription involved.",
  },
  {
    q: "Can I answer by voice, or do I have to type?",
    a: "Either. Speak your answer and it's transcribed automatically, or type it instead. Voice is closer to a real interview; typing is handy when you can't speak out loud.",
  },
  {
    q: "What kinds of interviews can I practice?",
    a: "C programming and DSA technical rounds. Pick topics from both — pointers, recursion, memory management, trees, graphs, dynamic programming and more — then answer verbal questions or write and run code live.",
  },
  {
    q: "How does the difficulty adapt?",
    a: "A reinforcement-learning controller adjusts question difficulty based on your running performance, confidence and hesitation signals, so the interview stays challenging without staying stuck on one level.",
  },
  {
    q: "How does the feedback work?",
    a: "After each answer you get a score plus notes on what was strong and what to improve. You can revisit weak areas in the Weakness Map and bookmark tough questions to retry later.",
  },
  {
    q: "Is this a replacement for a human mentor or mock interviewer?",
    a: "No. It's best for repetition — practicing out loud as often as you like before the real thing. A mentor can still add context a practice tool can't, like company-specific or role-specific advice.",
  },
];

function FAQItem({ item, open, onToggle }) {
  return (
    <div className={`faq-item ${open ? "open" : ""}`}>
      <button type="button" className="faq-question" onClick={onToggle} aria-expanded={open}>
        <span>{item.q}</span>
        <Icon name={open ? "up" : "down"} size={15} />
      </button>
      {open && <p className="faq-answer">{item.a}</p>}
    </div>
  );
}

export default function FAQ({ navigate }) {
  const [openIdx, setOpenIdx] = useState(0);

  return (
    <Shell
      page="faq"
      navigate={navigate}
      title="Frequently asked questions"
      subtitle="Everything you need to know before your first practice round."
    >
      <div className="card faq-list">
        {FAQS.map((item, i) => (
          <FAQItem
            key={item.q}
            item={item}
            open={openIdx === i}
            onToggle={() => setOpenIdx(openIdx === i ? -1 : i)}
          />
        ))}
      </div>
    </Shell>
  );
}
