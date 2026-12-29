"""Unit tests for Scorer Protocol, built-in deterministic scorers, and registry."""

from __future__ import annotations

import pytest

from trace2regression.llm_judge import HTTPResponse, LLMJudgeConfig
from trace2regression.schema import CaseScore, DatasetCase
from trace2regression.scorers import (
    BUILTIN_SCORERS,
    SUPPORTED_SCORER_NAMES,
    ContainsScorer,
    ExactScorer,
    RegexScorer,
    Scorer,
    parse_scorer_names,
    resolve_scorers,
)


def _case(
    *,
    case_id: str = "c-1",
    output: str = "BILLING_REFUND",
    expected: str | None = "BILLING_REFUND",
) -> DatasetCase:
    return DatasetCase(
        id=case_id,
        input="Customer requested refund",
        output=output,
        expected=expected,
        split="train",
    )


def test_builtin_scorers_conform_to_protocol() -> None:
    for scorer in BUILTIN_SCORERS.values():
        assert isinstance(scorer, Scorer)


def test_exact_scorer() -> None:
    scorer = ExactScorer()

    passed = scorer.score(_case(output="BILLING_REFUND", expected="BILLING_REFUND"))
    assert passed.status == "pass"
    assert passed.score == 1.0

    failed = scorer.score(_case(output="Route to BILLING_REFUND", expected="BILLING_REFUND"))
    assert failed.status == "fail"
    assert failed.score == 0.0

    unscored = scorer.score(_case(output="BILLING_REFUND", expected=None))
    assert unscored.status == "unscored"
    assert unscored.score is None


def test_contains_scorer() -> None:
    scorer = ContainsScorer()

    passed = scorer.score(
        _case(output="Routed ticket to BILLING_REFUND queue.", expected="BILLING_REFUND")
    )
    assert passed.status == "pass"
    assert passed.score == 1.0

    # Case-sensitive mismatch
    failed = scorer.score(_case(output="routed to billing_refund", expected="BILLING_REFUND"))
    assert failed.status == "fail"
    assert failed.score == 0.0

    unscored = scorer.score(_case(output="anything", expected=None))
    assert unscored.status == "unscored"
    assert unscored.score is None


def test_regex_scorer_match_mismatch_unscored_and_invalid_pattern() -> None:
    scorer = RegexScorer()

    passed = scorer.score(
        _case(output="Queue: BILLING_REFUND (P2)", expected=r"BILLING_(REFUND|INVOICE)")
    )
    assert passed.status == "pass"
    assert passed.score == 1.0

    failed = scorer.score(_case(output="Queue: GENERAL_SUPPORT", expected=r"^BILLING_"))
    assert failed.status == "fail"
    assert failed.score == 0.0

    unscored = scorer.score(_case(output="Queue: GENERAL_SUPPORT", expected=None))
    assert unscored.status == "unscored"
    assert unscored.score is None

    # Invalid regex must never raise; returns status="error"
    errored = scorer.score(_case(output="Queue: BILLING_REFUND", expected="[unclosed"))
    assert errored.status == "error"
    assert errored.score is None
    assert errored.reason is not None
    assert "Invalid regex pattern" in errored.reason


def test_custom_scorer_protocol_conformance() -> None:
    class MockLLMJudgeScorer:
        name = "llm_judge"

        def score(self, case: DatasetCase) -> CaseScore:
            return CaseScore(
                case_id=case.id,
                scorer=self.name,
                status="pass",
                score=0.92,
                reason="Rubric match: polite and accurate routing",
                metadata={"model": "mock-judge-v1", "latency_ms": 12},
            )

    judge = MockLLMJudgeScorer()
    assert isinstance(judge, Scorer)
    result = judge.score(_case())
    assert result.status == "pass"
    assert result.score == 0.92
    assert result.metadata["model"] == "mock-judge-v1"


def test_parse_and_resolve_scorers() -> None:
    names = parse_scorer_names(" exact , contains , regex , exact ")
    assert names == ["exact", "contains", "regex"]

    scorers = resolve_scorers(names)
    assert [s.name for s in scorers] == ["exact", "contains", "regex"]

    with pytest.raises(ValueError, match="At least one scorer"):
        parse_scorer_names("   ")

    with pytest.raises(ValueError, match="Empty scorer name"):
        parse_scorer_names("exact,")

    with pytest.raises(ValueError, match="Unknown scorer"):
        resolve_scorers(["exact", "nonexistent"])

    # BUILTIN_SCORERS remains strictly deterministic-only
    assert set(BUILTIN_SCORERS) == {"exact", "contains", "regex"}
    assert SUPPORTED_SCORER_NAMES == ("exact", "contains", "regex", "llm_judge")

    # Requesting llm_judge without config raises clear ValueError
    with pytest.raises(ValueError, match="requires an LLMJudgeConfig"):
        resolve_scorers(["exact", "llm_judge"])

    # Requesting llm_judge with config and fake transport resolves cleanly
    cfg = LLMJudgeConfig(model="llama3.2", base_url="http://localhost:11434/v1")
    mixed = resolve_scorers(
        ["exact", "llm_judge"],
        llm_judge_config=cfg,
        llm_judge_transport=lambda *_args: HTTPResponse(200, "{}"),
    )
    assert [s.name for s in mixed] == ["exact", "llm_judge"]
