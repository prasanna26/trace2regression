"""Evaluation runner, release gate calculation, and JSON/Markdown report rendering."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from trace2regression.curate import CurateError, _write_files_atomically, resolve_created_at
from trace2regression.schema import (
    SCHEMA_VERSION,
    CaseScore,
    DatasetCase,
    EvalReport,
    FailingCaseExcerpt,
    GateResult,
    Manifest,
    ScorerSummary,
)
from trace2regression.scorers import Scorer


class ReportError(Exception):
    """Raised when evaluation or report rendering fails due to invalid inputs or artifacts."""


def truncate_excerpt(text: str, max_len: int = 120) -> str:
    """Collapse whitespace runs into single spaces and truncate with ellipsis."""
    cleaned = " ".join(text.split())
    if len(cleaned) <= max_len:
        return cleaned
    if max_len <= 3:
        return cleaned[:max_len]
    return cleaned[: max_len - 3] + "..."


def _escape_md_cell(text: str) -> str:
    """Escape Markdown table delimiters and backticks inside table cells."""
    return text.replace("|", "\\|").replace("`", "\\`")


def _validate_min_pass_rate(min_pass_rate: float | None) -> None:
    if min_pass_rate is None:
        return
    if not math.isfinite(min_pass_rate) or not (0.0 <= min_pass_rate <= 1.0):
        raise ReportError(f"--min-pass-rate must be between 0.0 and 1.0 (got {min_pass_rate})")


def evaluate_gate(
    summaries: list[ScorerSummary],
    min_pass_rate: float | None,
) -> GateResult:
    """Evaluate release gate: every scorer must have >0 scored cases and pass_rate >= threshold."""
    _validate_min_pass_rate(min_pass_rate)

    if min_pass_rate is None:
        return GateResult(
            enabled=False,
            min_pass_rate=None,
            passed=True,
            failing_scorers=[],
            reason="No min_pass_rate gate configured",
        )

    if not summaries:
        return GateResult(
            enabled=True,
            min_pass_rate=min_pass_rate,
            passed=False,
            failing_scorers=[],
            reason=f"Gate failed (min_pass_rate={min_pass_rate:.1%}): no scorers evaluated",
        )

    failing_scorers: list[str] = []
    details: list[str] = []

    for summary in summaries:
        if summary.scored_cases == 0 or summary.pass_rate is None:
            failing_scorers.append(summary.scorer)
            details.append(f"{summary.scorer} has 0 scored cases")
        elif summary.pass_rate < min_pass_rate:
            failing_scorers.append(summary.scorer)
            rate_pct = f"{summary.pass_rate:.1%}"
            details.append(f"{summary.scorer}={rate_pct} ({summary.passed}/{summary.scored_cases})")

    if failing_scorers:
        return GateResult(
            enabled=True,
            min_pass_rate=min_pass_rate,
            passed=False,
            failing_scorers=failing_scorers,
            reason=f"Gate failed (min_pass_rate={min_pass_rate:.1%}): " + ", ".join(details),
        )

    return GateResult(
        enabled=True,
        min_pass_rate=min_pass_rate,
        passed=True,
        failing_scorers=[],
        reason=f"All scorers met min_pass_rate ({min_pass_rate:.1%})",
    )


def load_dataset(dataset_dir: Path) -> tuple[list[DatasetCase], str, str | None]:
    """Load cases.jsonl and optional manifest.json from a curated dataset directory."""
    if not dataset_dir.exists():
        raise ReportError(f"Dataset directory not found: {dataset_dir}")
    if not dataset_dir.is_dir():
        raise ReportError(f"Dataset path is not a directory: {dataset_dir}")

    cases_path = dataset_dir / "cases.jsonl"
    if not cases_path.exists() or not cases_path.is_file():
        raise ReportError(f"Dataset cases file not found: {cases_path}")

    try:
        cases_bytes = cases_path.read_bytes()
    except OSError as exc:
        raise ReportError(f"Failed to read '{cases_path}': {exc}") from exc

    cases_sha256 = hashlib.sha256(cases_bytes).hexdigest()

    try:
        cases_text = cases_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ReportError(f"Dataset file '{cases_path}' is not valid UTF-8: {exc}") from exc

    cases: list[DatasetCase] = []
    for line_no, raw_line in enumerate(cases_text.splitlines(), start=1):
        if not raw_line.strip():
            continue
        try:
            cases.append(DatasetCase.model_validate_json(raw_line))
        except ValidationError as exc:
            raise ReportError(f"Invalid case on line {line_no} of '{cases_path}': {exc}") from exc

    manifest_hash: str | None = None
    manifest_path = dataset_dir / "manifest.json"
    if manifest_path.exists():
        try:
            manifest_text = manifest_path.read_text(encoding="utf-8")
            manifest = Manifest.model_validate_json(manifest_text)
        except (OSError, UnicodeDecodeError, ValidationError) as exc:
            raise ReportError(f"Failed to load manifest '{manifest_path}': {exc}") from exc
        manifest_hash = manifest.manifest_hash

    return cases, cases_sha256, manifest_hash


def run_eval(
    dataset_dir: Path,
    *,
    scorers: list[Scorer],
    split: Literal["all", "train", "dev"] = "all",
    min_pass_rate: float | None = None,
    created_at: str | None = None,
) -> EvalReport:
    """Run deterministic scorers over a dataset directory and return an EvalReport."""
    if not scorers:
        raise ReportError("At least one scorer is required.")
    _validate_min_pass_rate(min_pass_rate)

    try:
        resolved_created_at = resolve_created_at(created_at)
    except CurateError as exc:
        raise ReportError(str(exc)) from exc

    all_cases, cases_sha256, manifest_hash = load_dataset(dataset_dir)
    if split == "all":
        selected_cases = list(all_cases)
    else:
        selected_cases = [case for case in all_cases if case.split == split]

    selected_cases.sort(key=lambda c: c.id)

    scores: list[CaseScore] = []
    failures: list[FailingCaseExcerpt] = []
    summaries: list[ScorerSummary] = []

    for scorer in scorers:
        passed = 0
        failed = 0
        errored = 0
        unscored = 0

        for case in selected_cases:
            result = scorer.score(case)
            scores.append(result)

            if result.status == "pass":
                passed += 1
            elif result.status == "fail":
                failed += 1
                failures.append(
                    FailingCaseExcerpt(
                        case_id=case.id,
                        split=case.split,
                        scorer=result.scorer,
                        status="fail",
                        reason=result.reason,
                        input_excerpt=truncate_excerpt(case.input),
                        expected_excerpt=(
                            truncate_excerpt(case.expected) if case.expected is not None else None
                        ),
                        actual_excerpt=truncate_excerpt(case.output),
                    )
                )
            elif result.status == "error":
                errored += 1
                failures.append(
                    FailingCaseExcerpt(
                        case_id=case.id,
                        split=case.split,
                        scorer=result.scorer,
                        status="error",
                        reason=result.reason,
                        input_excerpt=truncate_excerpt(case.input),
                        expected_excerpt=(
                            truncate_excerpt(case.expected) if case.expected is not None else None
                        ),
                        actual_excerpt=truncate_excerpt(case.output),
                    )
                )
            else:
                unscored += 1

        scored_cases = passed + failed + errored
        pass_rate = None if scored_cases == 0 else passed / scored_cases
        summaries.append(
            ScorerSummary(
                scorer=scorer.name,
                total_cases=len(selected_cases),
                scored_cases=scored_cases,
                passed=passed,
                failed=failed,
                errored=errored,
                unscored=unscored,
                pass_rate=pass_rate,
            )
        )

    scores.sort(key=lambda s: (s.case_id, s.scorer))
    failures.sort(key=lambda f: (f.case_id, f.scorer))

    overall_scored = sum(s.scored_cases for s in summaries)
    overall_passed = sum(s.passed for s in summaries)
    overall_pass_rate = None if overall_scored == 0 else overall_passed / overall_scored

    gate = evaluate_gate(summaries, min_pass_rate)
    display_name = dataset_dir.name or str(dataset_dir)

    return EvalReport(
        schema_version=SCHEMA_VERSION,
        dataset_path=display_name,
        dataset_cases_sha256=cases_sha256,
        dataset_manifest_hash=manifest_hash,
        split=split,
        scorers=[s.name for s in scorers],
        total_cases=len(selected_cases),
        overall_scored=overall_scored,
        overall_passed=overall_passed,
        overall_pass_rate=overall_pass_rate,
        summaries=summaries,
        gate=gate,
        failures=failures,
        scores=scores,
        created_at=resolved_created_at,
    )


def render_markdown(report: EvalReport, *, max_failures: int = 20) -> str:
    """Render a PR-comment-friendly Markdown summary from a self-contained EvalReport."""
    if max_failures < 0:
        raise ReportError(f"--max-failures must be >= 0 (got {max_failures})")

    if not report.gate.enabled:
        gate_line = f"ℹ️ NO GATE — {report.gate.reason}"
    elif report.gate.passed:
        gate_line = f"✅ PASS — {report.gate.reason}"
    else:
        gate_line = f"❌ FAIL — {report.gate.reason}"

    if report.dataset_manifest_hash is not None:
        lineage = f"manifest: `{report.dataset_manifest_hash[:12]}`"
    else:
        lineage = f"cases_sha256: `{report.dataset_cases_sha256[:12]}`"

    lines: list[str] = [
        "# trace2regression Evaluation Report",
        "",
        f"- **Gate:** {gate_line}",
        f"- **Dataset:** `{report.dataset_path}` "
        f"(split: `{report.split}`, cases: {report.total_cases}, {lineage})",
        f"- **Generated:** `{report.created_at}`",
        "",
        "## Scorer Summary",
        "",
        "| Scorer | Pass Rate | Passed | Failed | Errored | Unscored | Scored |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]

    for summary in report.summaries:
        rate_str = "N/A" if summary.pass_rate is None else f"{summary.pass_rate:.1%}"
        lines.append(
            f"| `{summary.scorer}` | {rate_str} | {summary.passed} | {summary.failed} "
            f"| {summary.errored} | {summary.unscored} | {summary.scored_cases} |"
        )

    lines.extend(
        [
            "",
            "> Note: Unscored cases (missing `expected`) are excluded from pass-rate denominators "
            "and never counted as failures.",
            "",
        ]
    )

    if not report.failures:
        lines.extend(["## Failing Cases", "", "None."])
    else:
        scorer_rank = {name: idx for idx, name in enumerate(report.scorers)}
        grouped_map: dict[str, list[FailingCaseExcerpt]] = {}
        for item in sorted(report.failures, key=lambda f: f.case_id):
            grouped_map.setdefault(item.case_id, []).append(item)

        grouped_cases: list[list[FailingCaseExcerpt]] = [
            sorted(
                items,
                key=lambda f: (scorer_rank.get(f.scorer, len(scorer_rank)), f.scorer),
            )
            for items in grouped_map.values()
        ]

        shown = grouped_cases[:max_failures]
        lines.append(f"## Failing Cases (showing {len(shown)} of {len(grouped_cases)})")
        lines.append("")
        if shown:
            lines.append(
                "| Case ID | Split | Failed Scorers | Input | Expected | Actual | Reasons |"
            )
            lines.append("|---|---|---|---|---|---|---|")
            for items in shown:
                first = items[0]
                scorers_cell = ", ".join(
                    f"`{_escape_md_cell(item.scorer)}` (error)"
                    if item.status == "error"
                    else f"`{_escape_md_cell(item.scorer)}`"
                    for item in items
                )
                input_cell = _escape_md_cell(first.input_excerpt)
                expected_cell = (
                    f"`{_escape_md_cell(first.expected_excerpt)}`"
                    if first.expected_excerpt is not None
                    else "—"
                )
                actual_cell = (
                    f"`{_escape_md_cell(first.actual_excerpt)}`"
                    if first.actual_excerpt
                    else "*(empty)*"
                )
                if len(items) == 1:
                    reasons_cell = _escape_md_cell(first.reason or "")
                else:
                    reasons_cell = _escape_md_cell(
                        "; ".join(f"{item.scorer}: {item.reason}" for item in items if item.reason)
                    )
                lines.append(
                    f"| `{_escape_md_cell(first.case_id)}` | `{first.split}` | {scorers_cell} "
                    f"| {input_cell} | {expected_cell} | {actual_cell} | {reasons_cell} |"
                )

        remaining = len(grouped_cases) - len(shown)
        if remaining > 0:
            noun = "failing case" if remaining == 1 else "failing cases"
            lines.append("")
            lines.append(f"_... and {remaining} more {noun} (see report.json)._")

    return "\n".join(lines) + "\n"


def write_report_artifacts(
    report: EvalReport,
    output_dir: Path,
    *,
    max_failures: int = 20,
) -> tuple[Path, Path]:
    """Write report.json and report.md atomically into output_dir."""
    report_md = render_markdown(report, max_failures=max_failures)
    report_json_bytes = (
        json.dumps(
            report.model_dump(mode="json"),
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
        )
        + "\n"
    ).encode("utf-8")
    report_md_bytes = report_md.encode("utf-8")

    _write_files_atomically(
        output_dir,
        {
            "report.json": report_json_bytes,
            "report.md": report_md_bytes,
        },
    )
    return output_dir / "report.json", output_dir / "report.md"


def load_report(report_path: Path) -> EvalReport:
    """Load and validate an existing report.json artifact."""
    if not report_path.exists():
        raise ReportError(f"Report file not found: {report_path}")
    if not report_path.is_file():
        raise ReportError(f"Report path is not a file: {report_path}")

    try:
        raw_text = report_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ReportError(f"Failed to read report '{report_path}': {exc}") from exc

    try:
        return EvalReport.model_validate_json(raw_text)
    except ValidationError as exc:
        raise ReportError(f"Invalid report JSON in '{report_path}': {exc}") from exc


def reevaluate_report_gate(report: EvalReport, min_pass_rate: float) -> EvalReport:
    """Return a copy of report with a re-evaluated GateResult against stored summaries."""
    new_gate = evaluate_gate(report.summaries, min_pass_rate)
    return report.model_copy(update={"gate": new_gate})
