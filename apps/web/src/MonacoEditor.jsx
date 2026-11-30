import { useRef, useEffect, useState } from "react";
import { api } from "./api";

// Phase 6: live syntax diagnostics are advisory-only and fully isolated from the
// authoritative submission pipeline -- see apps/backend's /api/diagnose_code and
// agents/coding_executor/coding_executor.py's diagnose_syntax. Debounced so we don't
// fire a Docker-backed check on every keystroke.
const DIAGNOSTICS_DEBOUNCE_MS = 700;
const DIAGNOSTICS_OWNER = "prepaired-diagnostics";

// Dynamic import of Monaco from CDN (loaded in index.html)
const STARTER_C = `#include <stdio.h>

int main() {
    // Write your solution here
    
    return 0;
}
`;

export default function MonacoEditor({ value, onChange, readOnly = false, height = "100%", sessionId = "", diagnosticsEnabled = true }) {
  const containerRef = useRef(null);
  const editorRef = useRef(null);
  const monacoRef = useRef(null);
  const [isMonacoReady, setIsMonacoReady] = useState(Boolean(window.monaco));
  const [useFallback, setUseFallback] = useState(false);
  const diagnosticsTimerRef = useRef(null);
  const diagnosticsSeqRef = useRef(0);
  const sessionIdRef = useRef(sessionId);
  sessionIdRef.current = sessionId;

  const scheduleDiagnostics = (code) => {
    if (!diagnosticsEnabled) return;
    if (diagnosticsTimerRef.current) clearTimeout(diagnosticsTimerRef.current);
    const seq = ++diagnosticsSeqRef.current;
    diagnosticsTimerRef.current = setTimeout(async () => {
      const editor = editorRef.current;
      const monacoApi = monacoRef.current;
      if (!editor || !monacoApi) return;
      if (!code || !code.trim()) {
        monacoApi.editor.setModelMarkers(editor.getModel(), DIAGNOSTICS_OWNER, []);
        return;
      }
      try {
        const result = await api.diagnoseCode(code, sessionIdRef.current);
        // A newer keystroke scheduled another request while this one was in
        // flight -- its result (once it lands) is authoritative, not this one.
        if (seq !== diagnosticsSeqRef.current) return;
        const model = editor.getModel();
        if (!model) return;
        const diags = Array.isArray(result?.diagnostics) ? result.diagnostics : [];
        const markers = diags.map((d) => ({
          severity: d.severity === "error" ? monacoApi.MarkerSeverity.Error
            : d.severity === "warning" ? monacoApi.MarkerSeverity.Warning
            : monacoApi.MarkerSeverity.Info,
          startLineNumber: d.line, endLineNumber: d.line,
          startColumn: d.column, endColumn: d.column + 1,
          message: d.message,
          source: "gcc",
        }));
        monacoApi.editor.setModelMarkers(model, DIAGNOSTICS_OWNER, markers);
      } catch {
        // Advisory only -- a failed/rate-limited diagnostic request must never
        // disrupt typing or be shown as an editor error. Leave existing markers
        // as-is rather than clearing them on a transient failure.
      }
    }, DIAGNOSTICS_DEBOUNCE_MS);
  };

  useEffect(() => {
    let timer = null;
    let interval = null;

    const initEditor = () => {
      if (!window.monaco || !containerRef.current) return;
      monacoRef.current = window.monaco;
      setIsMonacoReady(true);
      setUseFallback(false);

      // Register C language tokens
      try {
        window.monaco.languages.register({ id: "c" });
      } catch {
        // Ignore if already registered
      }

      const editor = window.monaco.editor.create(containerRef.current, {
        value: value ?? STARTER_C,
        language: "c",
        theme: document.documentElement.getAttribute("data-theme") === "light"
          ? "vs" : "prepaired-dark",
        fontSize: 14,
        fontFamily: "'JetBrains Mono', 'Courier New', monospace",
        fontLigatures: true,
        minimap: { enabled: false },
        lineNumbers: "on",
        scrollBeyondLastLine: false,
        wordWrap: "on",
        readOnly,
        automaticLayout: true,
        padding: { top: 16, bottom: 16 },
        scrollbar: { verticalScrollbarSize: 6, horizontalScrollbarSize: 6 },
        suggestOnTriggerCharacters: true,
        quickSuggestions: true,
        renderLineHighlight: "gutter",
        cursorBlinking: "smooth",
        cursorSmoothCaretAnimation: "on",
        bracketPairColorization: { enabled: true },
        formatOnPaste: true,
      });

      // Define custom dark theme
      window.monaco.editor.defineTheme("prepaired-dark", {
        base: "vs-dark",
        inherit: true,
        rules: [
          { token: "keyword", foreground: "f59e0b", fontStyle: "bold" },
          { token: "type", foreground: "00e5c8" },
          { token: "comment", foreground: "7a7d82", fontStyle: "italic" },
          { token: "string", foreground: "36d98f" },
          { token: "number", foreground: "ffb84f" },
          { token: "delimiter", foreground: "a5a5a5" },
        ],
        colors: {
          "editor.background": "#16181b",
          "editor.foreground": "#f5f3ef",
          "editor.lineHighlightBackground": "#1b1d20",
          "editorLineNumber.foreground": "#44474b",
          "editorLineNumber.activeForeground": "#a5a5a5",
          "editor.selectionBackground": "#f59e0b33",
          "editor.inactiveSelectionBackground": "#f59e0b1a",
          "editorCursor.foreground": "#f59e0b",
          "editorIndentGuide.background": "#202225",
          "editorIndentGuide.activeBackground": "#252629",
        },
      });

      window.monaco.editor.setTheme(
        document.documentElement.getAttribute("data-theme") === "light" ? "vs" : "prepaired-dark"
      );

      editor.onDidChangeModelContent(() => {
        const code = editor.getValue();
        onChange?.(code);
        scheduleDiagnostics(code);
      });

      editorRef.current = editor;
    };

    // Check if Monaco is already loaded
    if (window.monaco) {
      initEditor();
    } else {
      window.__onMonacoReady = initEditor;
      interval = setInterval(() => {
        if (window.monaco) {
          clearInterval(interval);
          initEditor();
        }
      }, 100);

      // Fallback timeout after 2.5 seconds if CDN is blocked / offline
      timer = setTimeout(() => {
        if (!window.monaco) {
          clearInterval(interval);
          setUseFallback(true);
        }
      }, 2500);
    }

    return () => {
      if (interval) clearInterval(interval);
      if (timer) clearTimeout(timer);
      if (diagnosticsTimerRef.current) clearTimeout(diagnosticsTimerRef.current);
      editorRef.current?.dispose();
    };
  }, []);

  // Sync theme changes
  useEffect(() => {
    const observer = new MutationObserver(() => {
      if (!monacoRef.current) return;
      const t = document.documentElement.getAttribute("data-theme");
      monacoRef.current.editor.setTheme(t === "light" ? "vs" : "prepaired-dark");
    });
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => observer.disconnect();
  }, []);

  // Sync external value changes (e.g. question template). A new question's starter
  // code has nothing to do with the previous question's diagnostics, so invalidate
  // any in-flight request and clear markers rather than leaving stale ones visible.
  useEffect(() => {
    if (editorRef.current && value !== undefined) {
      const current = editorRef.current.getValue();
      if (current !== value) {
        editorRef.current.setValue(value);
        diagnosticsSeqRef.current++;
        if (diagnosticsTimerRef.current) clearTimeout(diagnosticsTimerRef.current);
        if (monacoRef.current) {
          monacoRef.current.editor.setModelMarkers(editorRef.current.getModel(), DIAGNOSTICS_OWNER, []);
        }
      }
    }
  }, [value]);

  if (useFallback) {
    return (
      <div className="monaco-fallback-container" style={{ width: "100%", height, display: "flex", flexDirection: "column" }}>
        <div className="fallback-editor-banner" style={{
          fontSize: 11,
          padding: "6px 12px",
          background: "rgba(255, 184, 79, 0.12)",
          borderBottom: "1px solid rgba(255, 184, 79, 0.3)",
          color: "var(--warn)",
          display: "flex",
          alignItems: "center",
          gap: 6,
        }}>
          <span>⚠️</span>
          <span>Advanced editor unavailable. Basic code editor is active.</span>
        </div>
        <textarea
          className="fallback-code-editor"
          value={value ?? STARTER_C}
          onChange={(e) => onChange?.(e.target.value)}
          readOnly={readOnly}
          spellCheck={false}
          style={{
            flex: 1,
            width: "100%",
            height: "100%",
            minHeight: 220,
            background: "var(--surface)",
            color: "var(--text-1)",
            fontFamily: "'JetBrains Mono', 'Courier New', monospace",
            fontSize: 14,
            lineHeight: 1.5,
            padding: 14,
            border: "none",
            outline: "none",
            resize: "none",
            boxSizing: "border-box",
          }}
        />
      </div>
    );
  }

  return (
    <div ref={containerRef} style={{ width: "100%", height, minHeight: 200 }} />
  );
}
