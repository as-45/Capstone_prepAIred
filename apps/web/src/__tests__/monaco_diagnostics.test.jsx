import { render, act } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import MonacoEditor from "../MonacoEditor";
import { api } from "../api";

vi.mock("../api", () => ({
  api: { diagnoseCode: vi.fn() },
}));

// Minimal fake Monaco: just enough surface for MonacoEditor's init/onChange/markers code
// paths to run deterministically in jsdom (the real CDN-loaded Monaco never runs in tests).
function installFakeMonaco() {
  const listeners = [];
  const model = { __fake_model: true };
  let currentValue = "";

  const editorInstance = {
    getValue: () => currentValue,
    setValue: (v) => { currentValue = v; },
    getModel: () => model,
    onDidChangeModelContent: (cb) => { listeners.push(cb); return { dispose() {} }; },
    dispose: vi.fn(),
  };

  const setModelMarkers = vi.fn();

  window.monaco = {
    languages: { register: vi.fn() },
    editor: {
      create: (_container, opts) => { currentValue = opts.value ?? ""; return editorInstance; },
      defineTheme: vi.fn(),
      setTheme: vi.fn(),
      setModelMarkers,
    },
    MarkerSeverity: { Error: 8, Warning: 4, Info: 2 },
  };

  return {
    fireChange: (newValue) => {
      currentValue = newValue;
      listeners.forEach((cb) => cb());
    },
    setModelMarkers,
    model,
  };
}

describe("MonacoEditor live diagnostics (Phase 6)", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    api.diagnoseCode.mockReset();
  });

  afterEach(() => {
    vi.useRealTimers();
    delete window.monaco;
  });

  it("debounces: rapid keystrokes within the window trigger exactly one diagnostic call", async () => {
    const fake = installFakeMonaco();
    api.diagnoseCode.mockResolvedValue({ status: "ok", diagnostics: [] });
    render(<MonacoEditor value="" onChange={() => {}} sessionId="s1" />);

    act(() => { fake.fireChange("int main() {"); });
    act(() => { vi.advanceTimersByTime(300); });
    act(() => { fake.fireChange("int main() { return"); });
    act(() => { vi.advanceTimersByTime(300); });
    act(() => { fake.fireChange("int main() { return 0; }"); });

    // Still inside the debounce window relative to the last keystroke -- no call yet.
    expect(api.diagnoseCode).not.toHaveBeenCalled();

    await act(async () => { vi.advanceTimersByTime(700); });
    expect(api.diagnoseCode).toHaveBeenCalledTimes(1);
    expect(api.diagnoseCode).toHaveBeenCalledWith("int main() { return 0; }", "s1");
  });

  it("applies returned diagnostics as Monaco markers with 1-indexed line/column", async () => {
    const fake = installFakeMonaco();
    api.diagnoseCode.mockResolvedValue({
      status: "compilation_error",
      diagnostics: [{ line: 3, column: 5, severity: "error", message: "expected ';'" }],
    });
    render(<MonacoEditor value="" onChange={() => {}} sessionId="s1" />);

    act(() => { fake.fireChange("int main() { invalid"); });
    await act(async () => { vi.advanceTimersByTime(700); });
    await act(async () => { await Promise.resolve(); });

    expect(fake.setModelMarkers).toHaveBeenCalledWith(
      fake.model,
      "prepaired-diagnostics",
      [{ severity: 8, startLineNumber: 3, endLineNumber: 3, startColumn: 5, endColumn: 6, message: "expected ';'", source: "gcc" }],
    );
  });

  it("clears markers once the code compiles cleanly", async () => {
    const fake = installFakeMonaco();
    api.diagnoseCode.mockResolvedValue({ status: "ok", diagnostics: [] });
    render(<MonacoEditor value="" onChange={() => {}} sessionId="s1" />);

    act(() => { fake.fireChange("int main() { return 0; }"); });
    await act(async () => { vi.advanceTimersByTime(700); });
    await act(async () => { await Promise.resolve(); });

    expect(fake.setModelMarkers).toHaveBeenCalledWith(fake.model, "prepaired-diagnostics", []);
  });

  it("a slower response for older code cannot overwrite markers from a newer request", async () => {
    const fake = installFakeMonaco();
    let resolveFirst;
    api.diagnoseCode
      .mockImplementationOnce(() => new Promise((res) => { resolveFirst = res; }))
      .mockResolvedValueOnce({ status: "ok", diagnostics: [] });

    render(<MonacoEditor value="" onChange={() => {}} sessionId="s1" />);

    // First (slow) request.
    act(() => { fake.fireChange("int main() { bad"); });
    await act(async () => { vi.advanceTimersByTime(700); });

    // Second (fast) request supersedes it before the first resolves.
    act(() => { fake.fireChange("int main() { return 0; }"); });
    await act(async () => { vi.advanceTimersByTime(700); });
    await act(async () => { await Promise.resolve(); });

    // Now the stale first request resolves with an error marker -- it must be ignored.
    await act(async () => {
      resolveFirst({ status: "compilation_error", diagnostics: [{ line: 1, column: 1, severity: "error", message: "stale" }] });
      await Promise.resolve();
    });

    const calls = fake.setModelMarkers.mock.calls;
    const lastCall = calls[calls.length - 1];
    expect(lastCall[2]).toEqual([]);  // the newer (clean) result, not the stale error
  });

  it("does not schedule a diagnostic request when diagnosticsEnabled is false", async () => {
    const fake = installFakeMonaco();
    render(<MonacoEditor value="" onChange={() => {}} sessionId="s1" diagnosticsEnabled={false} />);
    act(() => { fake.fireChange("int main() { return 0; }"); });
    await act(async () => { vi.advanceTimersByTime(1000); });
    expect(api.diagnoseCode).not.toHaveBeenCalled();
  });

  it("a diagnose_code failure (e.g. rate-limited) never throws or clears existing markers", async () => {
    const fake = installFakeMonaco();
    api.diagnoseCode.mockRejectedValue(new Error("429 Too Many Requests"));
    render(<MonacoEditor value="" onChange={() => {}} sessionId="s1" />);

    act(() => { fake.fireChange("int main() { return 0; }"); });
    await act(async () => {
      vi.advanceTimersByTime(700);
      await Promise.resolve();
    });
    // No throw, and markers were never cleared/set as a result of the failure.
    expect(fake.setModelMarkers).not.toHaveBeenCalled();
  });
});
