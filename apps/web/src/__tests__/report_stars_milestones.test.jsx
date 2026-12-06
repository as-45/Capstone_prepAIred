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
  overall_score: 0.8, c_score: 0.8, dsa_score: 0.8, total_questions: 1, duration_minutes: 10,
  strengths: [], missing_concepts: [], topic_scores: {}, recommendations: [],
  question_results: [
    { question_text: "Q1", topic: "arrays", type: "code", difficulty: 2, grade: "A", score: 0.95, stars: 3, trend: "stable" },
  ],
  score_history: [0.95], difficulty_history: [2], all_concepts: {},
  milestones: { reached_medium: true, completed_easy: true, reached_hard: false, completed_medium: false, completed_hard: null },
};

describe("Report.jsx stars and milestones display (Phase 5/7)", () => {
  it("renders the star rating for a question from q_results.stars", async () => {
    renderReport(baseReport);
    await waitFor(() => expect(screen.getByText(/Your Report/i)).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Questions" }));
    expect(screen.getByTitle("3 of 3 stars")).toBeInTheDocument();
  });

  it("renders only achieved milestones as badges, in the Overview tab", async () => {
    renderReport(baseReport);
    await waitFor(() => expect(screen.getByText(/Your Report/i)).toBeInTheDocument());
    expect(screen.getByText(/Reached Medium difficulty/i)).toBeInTheDocument();
    expect(screen.getByText(/Strong streak: Easy\/Medium level/i)).toBeInTheDocument();
    expect(screen.queryByText(/Reached Hard difficulty/i)).not.toBeInTheDocument();
  });

  it("shows no Milestones card at all when nothing was achieved", async () => {
    renderReport({ ...baseReport, milestones: { reached_medium: false, completed_easy: false, reached_hard: false, completed_medium: false, completed_hard: null } });
    await waitFor(() => expect(screen.getByText(/Your Report/i)).toBeInTheDocument());
    expect(screen.queryByText(/Milestones Reached/i)).not.toBeInTheDocument();
  });

  it("does not render a star badge for a question missing the stars field (older/cached report)", async () => {
    renderReport({ ...baseReport, question_results: [{ question_text: "Q1", topic: "arrays", type: "verbal", difficulty: 2, grade: "B", score: 0.7, trend: "stable" }] });
    await waitFor(() => expect(screen.getByText(/Your Report/i)).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Questions" }));
    expect(screen.queryByTitle(/of 3 stars/)).not.toBeInTheDocument();
  });
});
