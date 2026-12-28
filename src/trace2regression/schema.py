"""Versioned Pydantic v2 schemas for trace2regression artifacts."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

SCHEMA_VERSION: Literal["1.0"] = "1.0"
ScoreStatus = Literal["pass", "fail", "unscored", "error"]
SplitName = Literal["train", "dev"]

MANIFEST_HASH_FIELDS: tuple[str, ...] = (
    "schema_version",
    "source_sha256",
    "cases_sha256",
    "total_input_records",
    "case_count",
    "duplicates_removed",
    "dropped_duplicate_ids",
    "split_seed",
    "train_ratio",
    "split_counts",
)


class ToolCall(BaseModel):
    """Structured tool invocation captured inside an agent trace."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    args: dict[str, Any] = Field(default_factory=dict)
    result: Any = None
    error: str | None = None

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("tool_call.name must not be blank")
        return v


class TraceRecord(BaseModel):
    """Input contract for each non-empty line in raw traces JSONL."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    input: str
    output: str
    expected: str | None = None
    label: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def _id_valid(cls, v: str) -> str:
        if not v.strip() or v != v.strip():
            raise ValueError("id must be non-empty without leading/trailing whitespace")
        return v

    @field_validator("input")
    @classmethod
    def _input_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("input must not be empty or whitespace-only")
        return v


class DatasetCase(BaseModel):
    """Output contract for each line in dataset/cases.jsonl."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    input: str
    output: str
    expected: str | None = None
    label: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    split: SplitName


class Manifest(BaseModel):
    """Output contract for dataset/manifest.json."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = SCHEMA_VERSION
    source_file: str
    source_sha256: str
    cases_sha256: str
    total_input_records: int = Field(ge=1)
    case_count: int = Field(ge=1)
    duplicates_removed: int = Field(ge=0)
    dropped_duplicate_ids: list[str] = Field(default_factory=list)
    split_seed: int
    train_ratio: float = Field(ge=0.0, le=1.0)
    split_counts: dict[SplitName, int]
    created_at: str
    manifest_hash: str


class CaseScore(BaseModel):
    """Single (case, scorer) evaluation result."""

    model_config = ConfigDict(extra="forbid")

    case_id: str
    scorer: str
    status: ScoreStatus
    score: float | None = Field(default=None, ge=0.0, le=1.0)
    reason: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ScorerSummary(BaseModel):
    """Aggregated metrics for one scorer."""

    model_config = ConfigDict(extra="forbid")

    scorer: str
    total_cases: int = Field(ge=0)
    scored_cases: int = Field(ge=0)
    passed: int = Field(ge=0)
    failed: int = Field(ge=0)
    errored: int = Field(ge=0)
    unscored: int = Field(ge=0)
    pass_rate: float | None = Field(default=None, ge=0.0, le=1.0)


class GateResult(BaseModel):
    """Release gate verdict."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool
    min_pass_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    passed: bool
    failing_scorers: list[str] = Field(default_factory=list)
    reason: str


class FailingCaseExcerpt(BaseModel):
    """Self-contained excerpt for failing/errored cases so report.md needs only report.json."""

    model_config = ConfigDict(extra="forbid")

    case_id: str
    split: SplitName
    scorer: str
    status: Literal["fail", "error"]
    reason: str | None = None
    input_excerpt: str
    expected_excerpt: str | None = None
    actual_excerpt: str


class EvalReport(BaseModel):
    """Output contract for report.json."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = SCHEMA_VERSION
    dataset_path: str
    dataset_cases_sha256: str
    dataset_manifest_hash: str | None = None
    split: Literal["all", "train", "dev"]
    scorers: list[str]
    total_cases: int = Field(ge=0)
    overall_scored: int = Field(ge=0)
    overall_passed: int = Field(ge=0)
    overall_pass_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    summaries: list[ScorerSummary]
    gate: GateResult
    failures: list[FailingCaseExcerpt]
    scores: list[CaseScore]
    created_at: str
