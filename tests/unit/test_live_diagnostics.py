"""
Phase 6 tests: GCC diagnostic parsing (pure, no Docker needed), diagnose_syntax's
non-Docker-dependent paths (policy_blocked), and the /api/diagnose_code endpoint's
isolation from scoring/progression plus its rate limit.

Run with:
    EVALUATOR_MOCK_MODE=1 pytest tests/unit/test_live_diagnostics.py -v
"""

import time

import pytest
from fastapi.testclient import TestClient

from agents.coding_executor.coding_executor import DockerCSandbox, _parse_gcc_diagnostics
from apps.backend.main import app, _DIAGNOSE_LAST_CALL


@pytest.fixture
def client():
    return TestClient(app)


# ── GCC diagnostic parsing (pure) ────────────────────────────────────────────

def test_parses_a_single_error_line():
    stderr = "solution.c:5:9: error: expected ';' before 'return'"
    diags = _parse_gcc_diagnostics(stderr)
    assert diags == [{"line": 5, "column": 9, "severity": "error", "message": "expected ';' before 'return'"}]


def test_parses_multiple_errors_and_warnings():
    stderr = (
        "solution.c:3:5: warning: unused variable 'x' [-Wunused-variable]\n"
        "solution.c:7:1: error: expected declaration or statement at end of input\n"
    )
    diags = _parse_gcc_diagnostics(stderr)
    assert len(diags) == 2
    assert diags[0]["severity"] == "warning" and diags[0]["line"] == 3
    assert diags[1]["severity"] == "error" and diags[1]["line"] == 7


def test_ignores_non_diagnostic_continuation_lines():
    stderr = (
        "solution.c:5:9: error: expected ';' before 'return'\n"
        "    4 |     int x = 5\n"
        "      |              ^\n"
    )
    diags = _parse_gcc_diagnostics(stderr)
    assert len(diags) == 1  # the code-snippet/caret continuation lines are skipped


def test_empty_output_has_no_diagnostics():
    assert _parse_gcc_diagnostics("") == []


# ── diagnose_syntax (no Docker required for this path) ──────────────────────

def test_diagnose_syntax_blocks_unsafe_source_without_touching_docker():
    sandbox = DockerCSandbox()
    unsafe_code = "int main() { ptrace(0,0,0,0); return 0; }"
    result = sandbox.diagnose_syntax(unsafe_code)
    assert result["status"] == "policy_blocked"
    assert result["diagnostics"] == []


# ── /api/diagnose_code endpoint: isolation + rate limiting ─────────────────

def test_diagnose_endpoint_response_shape_is_not_a_scoring_result(client):
    """The diagnose endpoint's response must structurally be a diagnostics result
    (status/diagnostics/raw_output), never the execution pipeline's scoring shape
    (passed/tests_passed/coding_score/...) -- proof it never ran the full pipeline,
    not just that it was labeled differently."""
    _DIAGNOSE_LAST_CALL.clear()
    resp = client.post("/api/diagnose_code", json={"code": "int main() { ptrace(0,0,0,0); return 0; }", "session_id": "diag_test_1"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "policy_blocked"
    assert "diagnostics" in body
    for scoring_field in ("passed", "tests_passed", "tests_total", "coding_score", "test_results"):
        assert scoring_field not in body


def test_diagnose_endpoint_rate_limits_rapid_requests(client):
    """A second request from the same session within the rate-limit window must be
    rejected (429), not silently queued or run concurrently."""
    _DIAGNOSE_LAST_CALL.clear()
    payload = {"code": "int main() { ptrace(0,0,0,0); return 0; }", "session_id": "diag_rate_test"}
    r1 = client.post("/api/diagnose_code", json=payload)
    assert r1.status_code == 200
    r2 = client.post("/api/diagnose_code", json=payload)
    assert r2.status_code == 429


def test_diagnose_endpoint_rate_limit_is_per_session(client):
    """The rate limit must be keyed per session, not global -- two different
    sessions diagnosing back-to-back must not block each other."""
    _DIAGNOSE_LAST_CALL.clear()
    r1 = client.post("/api/diagnose_code", json={"code": "int main(){return 0;}", "session_id": "sess_a"})
    r2 = client.post("/api/diagnose_code", json={"code": "int main(){return 0;}", "session_id": "sess_b"})
    assert r1.status_code == 200
    assert r2.status_code == 200


def test_diagnose_endpoint_allows_request_after_window_elapses(client):
    _DIAGNOSE_LAST_CALL.clear()
    payload = {"code": "int main(){return 0;}", "session_id": "diag_window_test"}
    r1 = client.post("/api/diagnose_code", json=payload)
    assert r1.status_code == 200
    time.sleep(0.35)
    r2 = client.post("/api/diagnose_code", json=payload)
    assert r2.status_code == 200
