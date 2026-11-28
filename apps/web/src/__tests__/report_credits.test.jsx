import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import { describe, it, expect, vi } from "vitest";
import Report from "../Report";
import { ThemeContext, SessionContext } from "../contexts";
import { api } from "../api";

vi.mock("../api", () => ({
  api: {
    getReport: vi.fn(),
    reportPdfUrl: vi.fn(() => "http://x/report.pdf"),
  },
}));

function renderReport(report) {
  api.getReport.mockResolvedValue(report);
  return render(
    <ThemeContext.Provider value={{ theme: "dark", setTheme: vi.fn() }}>
      <SessionContext.Provider value={{ session: { id: "s1", report_id: "r1" }, candidate: { name: "Alex" }, setSession: vi.fn(), setCandidate: vi.fn() }}>
        <Report navigate={vi.fn()} />
      </SessionContext.Provider>
    </ThemeContext.Provider>
  );
}

const baseReport = {
  overall_score: 0.8, c_score: 0.8, dsa_score: 0.8, total_questions: 2, duration_minutes: 10,
  strengths: [], missing_concepts: [], topic_scores: {}, recommendations: [],
  question_results: [
    { question_id: "q0", question_text: "Q1", topic: "arrays", type: "code", difficulty: 2, grade: "A", score: 0.95, stars: 3, credits: 5, trend: "stable" },
    { question_id: "q1", question_text: "Q2", topic: "arrays", type: "verbal", difficulty: 2, grade: "D", score: 0.2, stars: 0, credits: 0, trend: "stable" },
  ],
  score_history: [0.95, 0.2], difficulty_history: [2], all_concepts: {},
  milestones: { reached_medium: false, completed_easy: false, reached_hard: false, completed_medium: false, completed_hard: null },
  credits_earned: 5,
  max_possible_first_attempt_credits: 10,
};

describe("Report.jsx credit allocation display", () => {
  it("shows actual and max-possible credits as two separate numbers in the Overview tab", async () => {
    renderReport(baseReport);
    await waitFor(() => expect(screen.getByText(/Your Report/i)).toBeInTheDocument());
    expect(screen.getByText("Credits Earned")).toBeInTheDocument();
    expect(screen.getByText("5")).toBeInTheDocument();
    expect(screen.getByText(/\/ 10 max possible \(first attempt\)/)).toBeInTheDocument();
  });

  it("never renders a combined difference/bonus value", async () => {
    renderReport(baseReport);
    await waitFor(() => expect(screen.getByText(/Your Report/i)).toBeInTheDocument());
    expect(screen.queryByText(/difference/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/bonus/i)).not.toBeInTheDocument();
  });

  it("renders a per-question credit badge from q_results.credits", async () => {
    renderReport(baseReport);
    await waitFor(() => expect(screen.getByText(/Your Report/i)).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Questions" }));
    expect(screen.getByText(/🪙 5 pts/)).toBeInTheDocument();
    expect(screen.getByText(/🪙 0 pts/)).toBeInTheDocument();
  });

  it("does not show the Credits card when the fields are absent (older/cached report)", async () => {
    const legacy = { ...baseReport, credits_earned: undefined, max_possible_first_attempt_credits: undefined };
    renderReport(legacy);
    await waitFor(() => expect(screen.getByText(/Your Report/i)).toBeInTheDocument());
    expect(screen.queryByText("Credits Earned")).not.toBeInTheDocument();
  });
});
