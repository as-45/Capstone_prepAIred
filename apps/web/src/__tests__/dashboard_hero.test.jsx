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

  it("shows the latest session's credits with its level, not lifetime credits", async () => {
    renderDashboard({ ...baseData, last_session_credits: {
      session_id: "s9", credits_earned: 20, max_credits: 25, questions_selected: 5, topics: ["arrays_algo"],
      level: "Pro", thresholds: [
        { level: "Beginner", min_credits: 0, min_share: 0 },
        { level: "Medium", min_credits: 10, min_share: 0.4 },
        { level: "Pro", min_credits: 18.75, min_share: 0.75 },
      ] } });
    await waitFor(() => expect(screen.getByText("Credits earned")).toBeInTheDocument());
    expect(screen.getByText("20.0")).toBeInTheDocument();
    expect(screen.queryByText("23.5")).not.toBeInTheDocument(); // lifetime total is not the KPI
    expect(screen.getByText(/of 25 possible \(5 questions × 5\)/i)).toBeInTheDocument();
    expect(screen.getByText("Pro")).toBeInTheDocument();
    expect(screen.getByText(/Medium from 10 · Pro from 18\.8/)).toBeInTheDocument();
  });

  it("shows 0 credits and no level for a new candidate with no session yet", async () => {
    renderDashboard({ ...baseData, last_session_credits: {
      session_id: null, credits_earned: 0, max_credits: 0, questions_selected: null, topics: [], level: null, thresholds: [] } });
    await waitFor(() => expect(screen.getByText("Credits earned")).toBeInTheDocument());
    expect(screen.getByText("0.0")).toBeInTheDocument();
    expect(screen.getByText(/No session yet/i)).toBeInTheDocument();
    expect(screen.queryByText("Beginner")).not.toBeInTheDocument();
  });

  it("credit trend dropdown groups sessions that chose the same set of topics", async () => {
    const { fireEvent } = await import("@testing-library/react");
    const pt = (id, earned, topics) => ({ session_id: id, date: "2026-11-18", credits_earned: earned, max_possible_credits: 25,
      session_max_credits: 25, questions_selected: 5, topics, topic_key: topics.join("|") });
    renderDashboard({ ...baseData, credit_trend: [
      pt("a", 10, ["arrays_algo", "hashing"]), pt("b", 5, ["trees"]), pt("c", 15, ["arrays_algo", "hashing"]),
    ] });
    const select = await screen.findByLabelText(/Filter credit trend by topics chosen/i);
    const labels = [...select.options].map((o) => o.textContent);
    expect(labels).toEqual(["All sessions (3)", "Array Algorithms + Hashing (2 sessions)", "Trees & BSTs (1 session)"]);
    fireEvent.change(select, { target: { value: "arrays_algo|hashing" } });
    expect(screen.getByText(/only sessions with exactly these topics: Array Algorithms \+ Hashing/i)).toBeInTheDocument();
  });
});
