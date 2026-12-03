import { describe, it, expect, beforeEach, vi } from "vitest";
import { render, screen, act, waitFor } from "@testing-library/react";
import { computeBadges, levelInfo, levelStart, takeNewBadges, setFocusMode } from "../game";
import ComboMeter from "../ComboMeter";

vi.mock("../api", () => ({ api: { getReport: vi.fn() } }));
import RunSummary from "../RunSummary";

beforeEach(() => {
  localStorage.clear();
});

describe("levels (XP = stored lifetime credits)", () => {
  it("uses fixed cumulative thresholds", () => {
    expect(levelStart(1)).toBe(0);
    expect(levelStart(2)).toBe(10);
    expect(levelStart(3)).toBe(25);
    expect(levelInfo(0).level).toBe(1);
    expect(levelInfo(9.5).level).toBe(1);
    expect(levelInfo(10).level).toBe(2);
    expect(levelInfo(23.5)).toMatchObject({ level: 2, into: 13.5, need: 15 });
  });
  it("never goes negative on bad input", () => {
    expect(levelInfo(undefined).xp).toBe(0);
    expect(levelInfo(-5).level).toBe(1);
  });
});

describe("badges", () => {
  const dash = {
    totals: { sessions_with_answers: 6, questions_attempted: 12, best_score: 0.92, credits_earned: 23.5 },
    streak: { longest_days: 3 },
    difficulty: [{ level: 2, attempts: 4 }, { level: 3, attempts: 2 }],
    comparable_questions: [{ delta: 0.1 }],
    topics: [{ band: "strong" }, { band: "developing" }],
  };

  it("unlocks only from stored values", () => {
    const by = Object.fromEntries(computeBadges(dash, null).map((b) => [b.id, b]));
    expect(by.first_steps.unlocked).toBe(true);
    expect(by.regular.unlocked).toBe(true);
    expect(by.dedicated.unlocked).toBe(false);
    expect(by.streak3.unlocked).toBe(true);
    expect(by.ace.unlocked).toBe(true);
    expect(by.medium.unlocked).toBe(true);
    expect(by.hard.unlocked).toBe(false);
    expect(by.comeback.unlocked).toBe(true);
    // analytics missing -> coding badges report "no data", never a fake 0/locked count
    expect(by.coder.available).toBe(false);
  });

  it("celebrates a badge once; first run records existing ones silently", () => {
    const first = takeNewBadges("c1", computeBadges(dash, null));
    expect(first).toEqual([]);
    const more = { ...dash, streak: { longest_days: 7 } };
    const fresh = takeNewBadges("c1", computeBadges(more, null));
    expect(fresh.map((b) => b.id)).toEqual(["streak7"]);
    expect(takeNewBadges("c1", computeBadges(more, null))).toEqual([]);
  });
});

describe("ComboMeter", () => {
  it("counts consecutive Strong grades and resets otherwise", () => {
    const { rerender } = render(<ComboMeter feedback={{ grade: "A" }} />);
    expect(screen.queryByText(/Strong streak/)).toBeNull();
    rerender(<ComboMeter feedback={{ grade: "B" }} />);
    expect(screen.getByText("Strong streak ×2")).toBeInTheDocument();
    rerender(<ComboMeter feedback={{ grade: "C" }} />);
    expect(screen.queryByText(/Strong streak/)).toBeNull();
  });
  it("is hidden in focus mode", () => {
    const { rerender } = render(<ComboMeter feedback={{ grade: "A" }} />);
    rerender(<ComboMeter feedback={{ grade: "A" }} />);
    rerender(<ComboMeter feedback={{ grade: "B" }} />);
    expect(screen.getByText(/Strong streak/)).toBeInTheDocument();
    act(() => setFocusMode(true));
    expect(screen.queryByText(/Strong streak/)).toBeNull();
  });
});

describe("RunSummary", () => {
  it("renders nothing when the dashboard API is unavailable", async () => {
    const { container } = render(<RunSummary report={{ credits_earned: 5, question_results: [] }} candidateId="c1" sessionKey="s1" />);
    await waitFor(() => expect(container.querySelector(".run-card")).toBeNull());
  });
});
