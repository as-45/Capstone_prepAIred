import { render, screen, waitFor } from "@testing-library/react";
import { describe, it, expect, vi, beforeAll } from "vitest";
import Dashboard from "../Dashboard";
import { SessionContext, ThemeContext } from "../contexts";
import { api } from "../api";

vi.mock("../api", () => ({
  api: {
    getDashboard: vi.fn(),
    getStudyGoal: vi.fn(),
    saveStudyGoal: vi.fn(),
  },
}));

// Deterministic KPI count-up: jump straight to the final value instead of animating.
beforeAll(() => {
  window.matchMedia = window.matchMedia || (() => ({}));
  vi.spyOn(window, "matchMedia").mockImplementation((query) => ({
    matches: query.includes("prefers-reduced-motion"),
    media: query, addListener: () => {}, removeListener: () => {},
    addEventListener: () => {}, removeEventListener: () => {},
  }));
});

const baseData = {
  has_history: true,
  totals: {
    questions_attempted: 42, primary_attempts: 30, followups_answered: 12,
    sessions_completed: 5, sessions_with_answers: 6, sessions_started: 7,
    avg_score: 0.73, best_score: 0.95,
    credits_earned: 23.5, max_possible_credits: 35,
  },
  streak: { current_days: 3, longest_days: 9, last_active: "2026-11-20T10:00:00Z" },
  week: { sessions: 2, attempts: 8, active_days: 3, window_start: "2026-11-18", window_end: "2026-11-24" },
  score_trend: [{ session_id: "s1", date: "2026-11-18", avg_score: 0.7, answered: 4 }],
  recent_vs_earlier: null,
  topics: [],
  difficulty: [],
  recent_sessions: [],
  weakness_summary: {}, revise_first: [], declining_topics: [],
  comparable_questions: [], next_steps: [], last_session_config: null,
  notes: [],
};

function renderDashboard(data = baseData) {
  api.getDashboard.mockResolvedValue(data);
  api.getStudyGoal.mockResolvedValue(null);
  return render(
    <ThemeContext.Provider value={{ theme: "dark", setTheme: vi.fn() }}>
      <SessionContext.Provider value={{ candidate: { id: "c1", name: "Alex" }, setSession: vi.fn() }}>
        <Dashboard navigate={vi.fn()} />
      </SessionContext.Provider>
    </ThemeContext.Provider>
  );
}

describe("Dashboard hero and KPI display", () => {
  it("shows the animated hero with real weekly-goal data, not invented stats", async () => {
    const { container } = renderDashboard();
    await waitFor(() => expect(screen.getByText(/2\/3 sessions this week/i)).toBeInTheDocument());
    const hero = container.querySelector(".dash-hero");
    expect(hero).not.toBeNull();
    expect(hero.textContent).toMatch(/1 more session/i);
  });

  it("shows the first-time message when there is no history yet", async () => {
    renderDashboard({ ...baseData, has_history: false, totals: { ...baseData.totals, avg_score: null, best_score: null } });
    await waitFor(() => expect(screen.getByText(/Ready for your first practice session/i)).toBeInTheDocument());
  });

  it("KPI values reflect the real fetched numbers (count-up settles to the exact value)", async () => {
    renderDashboard();
    await waitFor(() => expect(screen.getByText("42")).toBeInTheDocument()); // questions_attempted
    expect(screen.getByText("73%")).toBeInTheDocument(); // avg_score
    expect(screen.getByText("3 days")).toBeInTheDocument(); // streak
  });

  it("renders '—' for average score when no scored answers exist yet, never a fabricated 0%", async () => {
    renderDashboard({ ...baseData, totals: { ...baseData.totals, avg_score: null, best_score: null } });
    await waitFor(() => expect(screen.getByText("—")).toBeInTheDocument());
    expect(screen.queryByText("0%")).not.toBeInTheDocument();
  });

  it("shows the real lifetime Credits earned KPI, with the gap to max possible below it", async () => {
    renderDashboard();
    await waitFor(() => expect(screen.getByText("Credits earned")).toBeInTheDocument());
    expect(screen.getByText("23.5")).toBeInTheDocument();
    // 35 max - 23.5 earned = 11.5 credits remaining to reach max.
    expect(screen.getByText(/11\.5 credits away from max \(35\)/i)).toBeInTheDocument();
  });

  it("shows 0 credits (not blank/fabricated) for a candidate with no history yet", async () => {
    renderDashboard({ ...baseData, totals: { ...baseData.totals, credits_earned: undefined, max_possible_credits: undefined } });
    await waitFor(() => expect(screen.getByText("Credits earned")).toBeInTheDocument());
    expect(screen.getByText("0.0")).toBeInTheDocument();
    expect(screen.getByText(/Answer questions to start earning credits/i)).toBeInTheDocument();
  });

  it("shows a 'max reached' message instead of a negative/zero gap when earned equals max", async () => {
    renderDashboard({ ...baseData, totals: { ...baseData.totals, credits_earned: 35, max_possible_credits: 35 } });
    await waitFor(() => expect(screen.getByText("Credits earned")).toBeInTheDocument());
    expect(screen.getByText(/Max possible credits reached \(35\)/i)).toBeInTheDocument();
  });
});
