"""
Unit and regression tests for ScoreValidator guardrails.
Tests out-of-range numeric values, missing scores, missing required fields,
malformed schemas, wrong types, and contradictory evaluator outputs.
"""

import math
import pytest
from agents.validation.score_validator import ScoreValidator, aggregate_scores


def test_validator_clamps_out_of_range_numeric():
    """ScoreValidator clamps scores > 1.0 down to 1.0 and scores < 0.0 up to 0.0."""
    validator = ScoreValidator()
    
    res_high = validator.validate(1.45, evidence={}, is_coding=False)
    assert res_high["validated_score"] == 1.0
    assert any(t["rule"] == "clamp_0_1" for t in res_high["validation_trace"])

    res_low = validator.validate(-0.25, evidence={}, is_coding=False)
    assert res_low["validated_score"] == 0.0
    assert any(t["rule"] == "clamp_0_1" for t in res_low["validation_trace"])

    res_extreme = validator.validate(999.0, evidence={}, is_coding=False)
    assert res_extreme["validated_score"] == 1.0


def test_validator_handles_missing_and_none_score():
    """ScoreValidator safely converts None score to 0.0 with explicit trace."""
    validator = ScoreValidator()
    res = validator.validate(None, evidence={}, is_coding=False)
    assert res["validated_score"] == 0.0
    assert any(t["rule"] == "missing_score" for t in res["validation_trace"])


def test_validator_handles_wrong_type_and_non_numeric():
    """ScoreValidator safely handles non-numeric strings, objects, and lists."""
    validator = ScoreValidator()
    
    res_str = validator.validate("invalid_score_string", evidence={}, is_coding=False)
    assert res_str["validated_score"] == 0.0
    assert any(t["rule"] == "type_error" for t in res_str["validation_trace"])

    res_list = validator.validate([0.85], evidence={}, is_coding=False)
    assert res_list["validated_score"] == 0.0
    assert any(t["rule"] == "type_error" for t in res_list["validation_trace"])


def test_validator_handles_nan_and_inf():
    """ScoreValidator replaces NaN and Inf with 0.0."""
    validator = ScoreValidator()
    
    res_nan = validator.validate(float("nan"), evidence={}, is_coding=False)
    assert res_nan["validated_score"] == 0.0
    assert any(t["rule"] == "non_finite_score" for t in res_nan["validation_trace"])

    res_inf = validator.validate(float("inf"), evidence={}, is_coding=False)
    assert res_inf["validated_score"] == 0.0
    assert any(t["rule"] == "non_finite_score" for t in res_inf["validation_trace"])


def test_validator_handles_malformed_and_none_evidence():
    """ScoreValidator does not crash when evidence is None, string, or non-dict."""
    validator = ScoreValidator()
    
    res_none = validator.validate(0.75, evidence=None, is_coding=False)
    assert res_none["validated_score"] == 0.75

    res_str_ev = validator.validate(0.75, evidence="malformed_string", is_coding=False)
    assert res_str_ev["validated_score"] == 0.75
    assert any(t["rule"] == "malformed_evidence" for t in res_str_ev["validation_trace"])


def test_validator_enforces_mandatory_cap_on_contradictory_evaluation():
    """When mandatory_pass is False, scores above 0.65 are capped at 0.65."""
    validator = ScoreValidator(mandatory_cap=0.65)
    
    # Contradictory output: raw score 0.95 despite failing mandatory concept
    res = validator.validate(0.95, evidence={"mandatory_pass": False}, is_coding=False)
    assert res["validated_score"] == 0.65
    assert any(t["rule"] == "mandatory_cap" for t in res["validation_trace"])

    # If raw score is already below cap, it is not modified
    res_low = validator.validate(0.50, evidence={"mandatory_pass": False}, is_coding=False)
    assert res_low["validated_score"] == 0.50
    assert not any(t["rule"] == "mandatory_cap" for t in res_low["validation_trace"])


def test_validator_applies_mistake_penalty():
    """Mistake penalties are subtracted up to max_mistake_penalty."""
    validator = ScoreValidator(max_mistake_penalty=0.25)
    
    res = validator.validate(0.80, evidence={"mistake_penalty": 0.15}, is_coding=False)
    assert res["validated_score"] == pytest.approx(0.65, abs=1e-4)

    # Penalty exceeding cap is bounded
    res_capped = validator.validate(0.80, evidence={"mistake_penalty": 0.50}, is_coding=False)
    assert res_capped["validated_score"] == pytest.approx(0.55, abs=1e-4)


def test_validator_penalizes_coding_failures():
    """Coding runtime errors, timeouts, or policy blocks scale down the score."""
    validator = ScoreValidator(coding_failure_multiplier=0.7)
    
    res_fail = validator.validate(0.80, evidence={"execution_status": "runtime_error"}, is_coding=True)
    assert res_fail["validated_score"] == pytest.approx(0.80 * 0.7, abs=1e-4)
    assert any(t["rule"] == "coding_execution_penalty" for t in res_fail["validation_trace"])

    # Passed execution receives no penalty
    res_pass = validator.validate(0.80, evidence={"execution_status": "accepted"}, is_coding=True)
    assert res_pass["validated_score"] == 0.80


def test_validator_distinguishes_infrastructure_failure_from_candidate_failure():
    """ScoreValidator explicitly flags infrastructure failure separately from candidate technical failure."""
    validator = ScoreValidator()

    # 1. Success case
    res_succ = validator.validate(0.85, evidence={"mandatory_pass": True}, is_coding=False)
    assert res_succ["evaluation_status"] == "success"
    assert res_succ["is_infrastructure_failure"] is False
    assert res_succ["validated_score"] == 0.85

    # 2. Candidate technical failure (answered poorly, low score)
    res_poor = validator.validate(0.15, evidence={"mandatory_pass": False}, is_coding=False)
    assert res_poor["evaluation_status"] == "success"
    assert res_poor["is_infrastructure_failure"] is False
    assert res_poor["validated_score"] == 0.15

    # 3. Evaluator unavailable (infrastructure failure)
    res_unavail = validator.validate(None, evidence={"evaluation_status": "unavailable"}, is_coding=False)
    assert res_unavail["evaluation_status"] == "unavailable"
    assert res_unavail["is_infrastructure_failure"] is True
    assert res_unavail["validated_score"] == 0.0

    # 4. Evaluator malformed response
    res_malformed = validator.validate(None, evidence={"evaluation_status": "malformed"}, is_coding=False)
    assert res_malformed["evaluation_status"] == "malformed"
    assert res_malformed["is_infrastructure_failure"] is True
    assert res_malformed["validated_score"] == 0.0


def test_validator_flags_non_finite_score_as_infrastructure_failure():
    """X1-A FLT-04 regression: NaN/Inf must not look like a genuine 0.0 candidate answer."""
    validator = ScoreValidator()

    for raw_score in (float("nan"), float("inf"), float("-inf")):
        result = validator.validate(raw_score, evidence={}, is_coding=False)
        assert result["validated_score"] == 0.0
        assert result["evaluation_status"] == "non_finite_score"
        assert result["is_infrastructure_failure"] is True

    # A contradictory upstream success label must not mask the invalid numeric output.
    contradictory_status = validator.validate(
        float("nan"), evidence={"evaluation_status": "success"}, is_coding=False
    )
    assert contradictory_status["evaluation_status"] == "non_finite_score"
    assert contradictory_status["is_infrastructure_failure"] is True

    # Preserve a more specific infrastructure status when one was already supplied.
    unavailable = validator.validate(
        float("nan"), evidence={"evaluation_status": "unavailable"}, is_coding=False
    )
    assert unavailable["evaluation_status"] == "unavailable"
    assert unavailable["is_infrastructure_failure"] is True

    genuine_zero = validator.validate(0.0, evidence={}, is_coding=False)
    assert genuine_zero["evaluation_status"] == "success"
    assert genuine_zero["is_infrastructure_failure"] is False

    finite_extreme = validator.validate(999.0, evidence={}, is_coding=False)
    assert finite_extreme["evaluation_status"] == "success"
    assert finite_extreme["is_infrastructure_failure"] is False


@pytest.mark.parametrize("pass_rate,expected", [(0.10, 0.10), (0.25, 0.25), (0.45, 0.30), (0.80, 0.30)])
def test_validator_caps_memory_limit_score_at_min_030_pass_rate(pass_rate, expected):
    """A confirmed candidate-caused memory-limit termination caps the score at
    min(0.30, pass_rate) -- a partial-credit ceiling, not a flat 0.30 regardless of
    how many tests actually passed before the OOM kill."""
    validator = ScoreValidator()
    res = validator.validate(0.95, evidence={"execution_status": "memory_limit", "pass_rate": pass_rate}, is_coding=True)
    assert res["validated_score"] == pytest.approx(expected, abs=1e-4)
    assert any(t["rule"] == "memory_limit_cap" for t in res["validation_trace"])
    # Must never be treated as an infrastructure failure -- it's a candidate-caused cap.
    assert res["is_infrastructure_failure"] is False


def test_validator_memory_limit_cap_does_not_apply_to_non_coding_turns():
    """The memory-limit cap is coding-specific; a verbal turn's score is untouched
    even if `execution_status` is (incorrectly) set to memory_limit."""
    validator = ScoreValidator()
    res = validator.validate(0.90, evidence={"execution_status": "memory_limit", "pass_rate": 0.10}, is_coding=False)
    assert res["validated_score"] == 0.90
    assert not any(t["rule"] == "memory_limit_cap" for t in res["validation_trace"])


def test_validator_sandbox_error_is_infrastructure_failure_not_candidate_penalty():
    """A Docker/sandbox-daemon outage must be flagged as an infrastructure failure and
    must never be penalized via the coding_execution_penalty multiplier or the
    memory-limit cap -- it's not something the candidate's code caused."""
    validator = ScoreValidator()
    res = validator.validate(0.50, evidence={"execution_status": "sandbox_error", "pass_rate": 0.0}, is_coding=True)
    assert res["is_infrastructure_failure"] is True
    assert res["evaluation_status"] == "unavailable"
    assert res["validated_score"] == 0.50  # unmodified by any coding-penalty rule
    assert not any(t["rule"] in ("memory_limit_cap", "coding_execution_penalty") for t in res["validation_trace"])
