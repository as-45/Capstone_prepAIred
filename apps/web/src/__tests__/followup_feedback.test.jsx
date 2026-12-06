import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import FeedbackCard from "../FeedbackCard";

const base = {
  grade: "C",
  strong_points: ["pointer stores address"],
  covered_concepts: ["pointer stores address"],
  missing_concepts: ["element size scaling"],
  how_to_improve: ["Go back to pointer arithmetic: explain how it works."],
  transcript: "It moves by the size of the type.",
  decision_source: "evaluator",
};

describe("FeedbackCard follow-up detail", () => {
  it("shows what the follow-up probed, why, and a model answer", () => {
    render(<FeedbackCard feedback={{
      ...base,
      followup_context: {
        parent_question_text: "What is the difference between a pointer and an array in C?",
        reason: "The original answer did not mention pointer arithmetic",
        target_concepts: ["pointer arithmetic"],
      },
      how_to_answer: "A strong answer explains pointer arithmetic: p + 1 advances by sizeof(*p) bytes.",
      stronger_answer_guide: "Name the concept first, then the mechanism, then tie it back to the original question.",
      what_was_incorrect: ["Said p + 1 always adds one byte"],
    }} />);
    expect(screen.getByText("Follow-up Focus")).toBeInTheDocument();
    expect(screen.getByText("What is the difference between a pointer and an array in C?")).toBeInTheDocument();
    expect(screen.getByText("pointer arithmetic")).toBeInTheDocument();
    expect(screen.getByText("How a Strong Answer Goes")).toBeInTheDocument();
    expect(screen.getByText(/advances by sizeof/)).toBeInTheDocument();
    expect(screen.getByText("Said p + 1 always adds one byte")).toBeInTheDocument();
  });

  it("shows no follow-up block or generic placeholder guide for a primary question", () => {
    render(<FeedbackCard feedback={{ ...base, how_to_answer: "Review standard optimal algorithm for Pointers." }} />);
    expect(screen.queryByText("Follow-up Focus")).toBeNull();
    expect(screen.queryByText("How a Strong Answer Goes")).toBeNull();
  });
});
