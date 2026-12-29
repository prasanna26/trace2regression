"""Scorer Protocol and built-in deterministic scorers."""

from __future__ import annotations

import re
from typing import Protocol, runtime_checkable

from trace2regression.llm_judge import (
    HTTPTransport,
    LLMJudgeConfig,
    LLMJudgeScorer,
    SleepFn,
)
from trace2regression.schema import CaseScore, DatasetCase


@runtime_checkable
class Scorer(Protocol):
    """Pluggable evaluation scorer interface (v0 deterministic, v1 LLM-as-judge ready)."""

    name: str

    def score(self, case: DatasetCase) -> CaseScore:
        """Evaluate a single dataset case and return a structured CaseScore."""
        ...


class ExactScorer:
    """Checks literal string equality between case.output and case.expected."""

    name: str = "exact"

    def score(self, case: DatasetCase) -> CaseScore:
        if case.expected is None:
            return CaseScore(
                case_id=case.id,
                scorer=self.name,
                status="unscored",
                score=None,
                reason="No expected value provided",
            )
        if case.output == case.expected:
            return CaseScore(
                case_id=case.id,
                scorer=self.name,
                status="pass",
                score=1.0,
                reason="Output matches expected exactly",
            )
        return CaseScore(
            case_id=case.id,
            scorer=self.name,
            status="fail",
            score=0.0,
            reason="Output does not match expected exactly",
        )


class ContainsScorer:
    """Checks case-sensitive substring containment of case.expected within case.output."""

    name: str = "contains"

    def score(self, case: DatasetCase) -> CaseScore:
        if case.expected is None:
            return CaseScore(
                case_id=case.id,
                scorer=self.name,
                status="unscored",
                score=None,
                reason="No expected value provided",
            )
        if case.expected in case.output:
            return CaseScore(
                case_id=case.id,
                scorer=self.name,
                status="pass",
                score=1.0,
                reason="Output contains expected substring",
            )
        return CaseScore(
            case_id=case.id,
            scorer=self.name,
            status="fail",
            score=0.0,
            reason="Output does not contain expected substring",
        )


class RegexScorer:
    """Checks whether Python regex pattern case.expected matches anywhere in case.output."""

    name: str = "regex"

    def score(self, case: DatasetCase) -> CaseScore:
        if case.expected is None:
            return CaseScore(
                case_id=case.id,
                scorer=self.name,
                status="unscored",
                score=None,
                reason="No expected value provided",
            )
        try:
            matched = re.search(case.expected, case.output) is not None
        except re.error as exc:
            return CaseScore(
                case_id=case.id,
                scorer=self.name,
                status="error",
                score=None,
                reason=f"Invalid regex pattern: {exc}",
            )
        if matched:
            return CaseScore(
                case_id=case.id,
                scorer=self.name,
                status="pass",
                score=1.0,
                reason="Output matches expected regex",
            )
        return CaseScore(
            case_id=case.id,
            scorer=self.name,
            status="fail",
            score=0.0,
            reason="Output does not match expected regex",
        )


BUILTIN_SCORERS: dict[str, Scorer] = {
    "exact": ExactScorer(),
    "contains": ContainsScorer(),
    "regex": RegexScorer(),
}

SUPPORTED_SCORER_NAMES: tuple[str, ...] = ("exact", "contains", "regex", "llm_judge")


def parse_scorer_names(raw: str) -> list[str]:
    """Parse comma-separated scorer names, trimming whitespace and preserving order."""
    if not raw or not raw.strip():
        choices = ", ".join(SUPPORTED_SCORER_NAMES)
        raise ValueError(f"At least one scorer must be specified (choices: {choices})")

    seen: set[str] = set()
    parsed: list[str] = []
    for part in raw.split(","):
        name = part.strip()
        if not name:
            raise ValueError(f"Empty scorer name in '{raw}'")
        if name not in seen:
            seen.add(name)
            parsed.append(name)
    return parsed


def resolve_scorers(
    names: list[str],
    *,
    llm_judge_config: LLMJudgeConfig | None = None,
    llm_judge_transport: HTTPTransport | None = None,
    llm_judge_sleep: SleepFn | None = None,
) -> list[Scorer]:
    """Resolve scorer names against built-in deterministic scorers and optional llm_judge."""
    if not names:
        choices = ", ".join(SUPPORTED_SCORER_NAMES)
        raise ValueError(f"At least one scorer must be specified (choices: {choices})")

    ordered_unique: list[str] = []
    seen: set[str] = set()
    unknown: list[str] = []

    for raw_name in names:
        name = raw_name.strip()
        if name in seen:
            continue
        if name not in SUPPORTED_SCORER_NAMES:
            unknown.append(name)
            continue
        seen.add(name)
        ordered_unique.append(name)

    if unknown:
        choices = ", ".join(SUPPORTED_SCORER_NAMES)
        bad = ", ".join(repr(u) for u in unknown)
        raise ValueError(f"Unknown scorer(s): {bad} (choices: {choices})")

    resolved: list[Scorer] = []
    for name in ordered_unique:
        if name == "llm_judge":
            if llm_judge_config is None:
                raise ValueError(
                    "Scorer 'llm_judge' requires an LLMJudgeConfig (pass --judge-model on the CLI)."
                )
            resolved.append(
                LLMJudgeScorer(
                    llm_judge_config,
                    transport=llm_judge_transport,
                    sleep=llm_judge_sleep,
                )
            )
        else:
            resolved.append(BUILTIN_SCORERS[name])

    return resolved
