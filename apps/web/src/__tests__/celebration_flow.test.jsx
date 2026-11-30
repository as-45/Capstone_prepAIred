import { render, screen, act, fireEvent, waitFor } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import InterviewRoom from "../InterviewRoom";
import { SessionContext } from "../contexts";
import { api } from "../api";

const ws = vi.hoisted(() => ({ handlers: null }));
vi.mock("../useInterviewWS", () => ({
  useInterviewWS: (_id, handlers) => {
    ws.handlers = handlers;
    return { send: vi.fn() };
  },
}));
vi.mock("../useVoiceRecorder", () => ({
  useVoiceRecorder: () => ({
    isRecording: false, isPreparing: false, audioLevel: 0, durationLabel: "0:00", micError: "",
    startRecording: vi.fn(), stopRecording: vi.fn(),
  }),
}));
vi.mock("../MonacoEditor", () => ({ default: () => null }));
vi.mock("../api", () => ({
  api: {
    getSessionMilestones: vi.fn(),
    acknowledgeMilestone: vi.fn(),
    listComprehensiveFeedback: vi.fn(),
  },
}));

function renderRoom() {
  return render(
    <SessionContext.Provider value={{ session: { id: "s1", num_questions: 15, duration_minutes: 30 },
      candidate: { id: "c" }, setSession: vi.fn(), setCandidate: vi.fn() }}>
      <InterviewRoom navigate={vi.fn()} />
    </SessionContext.Provider>
  );
}

beforeEach(() => {
  api.getSessionMilestones.mockReset().mockResolvedValue({ events: [] });
  api.acknowledgeMilestone.mockReset().mockResolvedValue({});
  api.listComprehensiveFeedback.mockReset().mockResolvedValue({ reports: [] });
});

describe("milestone celebration (Phase 7)", () => {
  it("shows the celebration dialog when a WS milestone event arrives", async () => {
    renderRoom();
    await act(async () => { ws.handlers.onOpen(); });

    act(() => {
      ws.handlers.onMilestone({ id: "ev1", milestone_key: "completed_easy", created_at: "t", acknowledged_at: null });
    });

    expect(screen.getByRole("alertdialog")).toBeInTheDocument();
    expect(screen.getByText(/Promoted to Medium/i)).toBeInTheDocument();
  });

  it("dismissing acknowledges the event and closes the dialog", async () => {
    renderRoom();
    await act(async () => { ws.handlers.onOpen(); });
    act(() => {
      ws.handlers.onMilestone({ id: "ev1", milestone_key: "reached_hard", created_at: "t", acknowledged_at: null });
    });
    expect(screen.getByRole("alertdialog")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /continue/i }));

    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(api.acknowledgeMilestone).toHaveBeenCalledWith("s1", "ev1");
  });

  it("a duplicate WS push of the same event id is not queued/shown twice", async () => {
    renderRoom();
    await act(async () => { ws.handlers.onOpen(); });
    const event = { id: "ev1", milestone_key: "completed_easy", created_at: "t", acknowledged_at: null };
    act(() => { ws.handlers.onMilestone(event); });
    act(() => { ws.handlers.onMilestone(event); }); // duplicate resend

    fireEvent.click(screen.getByRole("button", { name: /continue/i }));
    // If it had been queued twice, a second dialog would appear now.
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it("multiple distinct milestones are shown one at a time, in arrival order", async () => {
    renderRoom();
    await act(async () => { ws.handlers.onOpen(); });
    act(() => {
      ws.handlers.onMilestone({ id: "ev1", milestone_key: "reached_medium", created_at: "t", acknowledged_at: null });
      ws.handlers.onMilestone({ id: "ev2", milestone_key: "completed_easy", created_at: "t", acknowledged_at: null });
    });

    expect(screen.getByText(/Medium difficulty reached/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /continue/i }));

    await waitFor(() => expect(screen.getByText(/Promoted to Medium/i)).toBeInTheDocument());
  });

  it("on reconnect, an unacknowledged persisted event is replayed and shown", async () => {
    api.getSessionMilestones.mockResolvedValue({
      events: [{ id: "ev_old", milestone_key: "reached_medium", created_at: "t", acknowledged_at: null }],
    });
    renderRoom();
    await act(async () => { ws.handlers.onOpen(); });

    await waitFor(() => expect(screen.getByRole("alertdialog")).toBeInTheDocument());
    expect(screen.getByText(/Medium difficulty reached/i)).toBeInTheDocument();
  });

  it("on reconnect, an already-acknowledged event is never shown again", async () => {
    api.getSessionMilestones.mockResolvedValue({
      events: [{ id: "ev_old", milestone_key: "reached_medium", created_at: "t", acknowledged_at: "t2" }],
    });
    renderRoom();
    await act(async () => { ws.handlers.onOpen(); });
    await act(async () => { await Promise.resolve(); });

    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });
});
