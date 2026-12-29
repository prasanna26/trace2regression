"""trace2regression: trace-to-regression CLI for enterprise agents."""

from trace2regression.llm_judge import (
    LLMJudgeConfig,
    LLMJudgeConfigError,
    LLMJudgeScorer,
)
from trace2regression.schema import (
    MANIFEST_HASH_FIELDS,
    SCHEMA_VERSION,
    CaseScore,
    DatasetCase,
    EvalReport,
    FailingCaseExcerpt,
    GateResult,
    Manifest,
    ScorerSummary,
    ScoreStatus,
    SplitName,
    ToolCall,
    TraceRecord,
)
from trace2regression.scorers import (
    BUILTIN_SCORERS,
    SUPPORTED_SCORER_NAMES,
    ContainsScorer,
    ExactScorer,
    RegexScorer,
    Scorer,
    resolve_scorers,
)

__version__ = "0.2.0"

__all__ = [
    "__version__",
    "SCHEMA_VERSION",
    "MANIFEST_HASH_FIELDS",
    "ScoreStatus",
    "SplitName",
    "ToolCall",
    "TraceRecord",
    "DatasetCase",
    "Manifest",
    "CaseScore",
    "ScorerSummary",
    "GateResult",
    "FailingCaseExcerpt",
    "EvalReport",
    "Scorer",
    "ExactScorer",
    "ContainsScorer",
    "RegexScorer",
    "LLMJudgeConfig",
    "LLMJudgeConfigError",
    "LLMJudgeScorer",
    "BUILTIN_SCORERS",
    "SUPPORTED_SCORER_NAMES",
    "resolve_scorers",
]
