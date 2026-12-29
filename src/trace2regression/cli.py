"""Command-line interface for trace2regression."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError

from trace2regression import __version__
from trace2regression.curate import (
    BuildValidationError,
    CurateError,
    _write_files_atomically,
    build_dataset,
)
from trace2regression.llm_judge import LLMJudgeConfig, LLMJudgeConfigError
from trace2regression.report import (
    ReportError,
    load_report,
    reevaluate_report_gate,
    render_markdown,
    run_eval,
    write_report_artifacts,
)
from trace2regression.scorers import parse_scorer_names, resolve_scorers

app = typer.Typer(
    name="trace2regression",
    help="Turn agent JSONL traces into deterministic eval datasets and CI release gates.",
    add_completion=False,
    pretty_exceptions_enable=False,
    no_args_is_help=True,
)


class SplitFilter(StrEnum):
    """Dataset split filter for `run`."""

    all = "all"
    train = "train"
    dev = "dev"


class JudgeProviderChoice(StrEnum):
    """LLM judge API provider choices."""

    openai = "openai"
    anthropic = "anthropic"


def _load_rubric_file(rubric_path: Path) -> str:
    if not rubric_path.exists():
        raise LLMJudgeConfigError(f"Rubric file not found: {rubric_path}")
    if not rubric_path.is_file():
        raise LLMJudgeConfigError(f"Rubric path is not a file: {rubric_path}")
    try:
        content = rubric_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise LLMJudgeConfigError(f"Failed to read rubric file '{rubric_path}': {exc}") from exc
    if not content.strip():
        raise LLMJudgeConfigError(f"Rubric file is empty: {rubric_path}")
    return content


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"trace2regression {__version__}")
        raise typer.Exit(code=0)


@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        help="Show version and exit.",
        callback=_version_callback,
        is_eager=True,
    ),
) -> None:
    """trace2regression CLI."""


@app.command()
def build(
    input_path: Annotated[
        Path,
        typer.Argument(help="Path to raw JSONL traces file."),
    ],
    output: Annotated[
        Path,
        typer.Option("-o", "--output", help="Output dataset directory."),
    ],
    seed: Annotated[
        int,
        typer.Option("--seed", help="Deterministic seed for train/dev split."),
    ] = 42,
    train_ratio: Annotated[
        float,
        typer.Option("--train-ratio", help="Fraction of cases assigned to train (0.0 to 1.0)."),
    ] = 0.8,
    created_at: Annotated[
        str | None,
        typer.Option("--created-at", help="Optional ISO-8601 UTC timestamp override."),
    ] = None,
) -> None:
    """Validate, deduplicate, and split JSONL traces into a deterministic dataset."""
    try:
        manifest = build_dataset(
            input_path,
            output,
            seed=seed,
            train_ratio=train_ratio,
            created_at=created_at,
        )
    except BuildValidationError as exc:
        for line_err in exc.errors:
            typer.echo(line_err, err=True)
        raise typer.Exit(code=2) from None
    except (CurateError, OSError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from None

    typer.echo(f"Built dataset: {output}")
    typer.echo(f"  Records read:       {manifest.total_input_records}")
    typer.echo(f"  Duplicates removed: {manifest.duplicates_removed}")
    typer.echo(
        f"  Cases written:      {manifest.case_count} "
        f"(train: {manifest.split_counts['train']}, dev: {manifest.split_counts['dev']})"
    )
    typer.echo(f"  Manifest hash:      {manifest.manifest_hash}")


@app.command()
def run(
    dataset_dir: Annotated[
        Path,
        typer.Argument(help="Dataset directory containing cases.jsonl."),
    ],
    scorers: Annotated[
        str,
        typer.Option(
            "--scorers",
            help="Comma-separated scorers (exact,contains,regex,llm_judge).",
        ),
    ] = "exact",
    split: Annotated[
        SplitFilter,
        typer.Option("--split", help="Dataset split to evaluate (all, train, dev)."),
    ] = SplitFilter.all,
    min_pass_rate: Annotated[
        float | None,
        typer.Option(
            "--min-pass-rate",
            help="Minimum required pass rate per scorer (0.0 to 1.0).",
        ),
    ] = None,
    output: Annotated[
        Path | None,
        typer.Option(
            "-o",
            "--output",
            help="Output directory for report.json and report.md (defaults to DATASET_DIR).",
        ),
    ] = None,
    max_failures: Annotated[
        int,
        typer.Option("--max-failures", help="Maximum failing case rows included in report.md."),
    ] = 20,
    created_at: Annotated[
        str | None,
        typer.Option("--created-at", help="Optional ISO-8601 UTC timestamp override."),
    ] = None,
    judge_provider: Annotated[
        JudgeProviderChoice,
        typer.Option(
            "--judge-provider",
            envvar="TRACE2REGRESSION_JUDGE_PROVIDER",
            help="LLM judge API provider (openai or anthropic).",
        ),
    ] = JudgeProviderChoice.openai,
    judge_model: Annotated[
        str | None,
        typer.Option(
            "--judge-model",
            envvar="TRACE2REGRESSION_JUDGE_MODEL",
            help="Model ID for llm_judge (required when llm_judge is selected).",
        ),
    ] = None,
    judge_base_url: Annotated[
        str | None,
        typer.Option(
            "--judge-base-url",
            envvar="TRACE2REGRESSION_JUDGE_BASE_URL",
            help="Override API base URL (e.g. http://localhost:11434/v1 for Ollama).",
        ),
    ] = None,
    judge_api_key_env: Annotated[
        str | None,
        typer.Option(
            "--judge-api-key-env",
            help="Env var name holding the judge API key (defaults to provider standard).",
        ),
    ] = None,
    judge_rubric: Annotated[
        Path | None,
        typer.Option(
            "--judge-rubric",
            help="Optional UTF-8 rubric file path for llm_judge evaluation.",
        ),
    ] = None,
    judge_pass_threshold: Annotated[
        float,
        typer.Option(
            "--judge-pass-threshold",
            help="Minimum score in [0.0, 1.0] required for llm_judge to pass a case.",
        ),
    ] = 0.7,
    judge_timeout: Annotated[
        float,
        typer.Option(
            "--judge-timeout",
            help="HTTP timeout in seconds for llm_judge calls.",
        ),
    ] = 30.0,
    judge_temperature: Annotated[
        float,
        typer.Option(
            "--judge-temperature",
            help="Sampling temperature for llm_judge.",
        ),
    ] = 0.0,
) -> None:
    """Run deterministic and/or LLM-as-a-judge scorers and evaluate release gates."""
    try:
        scorer_names = parse_scorer_names(scorers)
        llm_judge_config: LLMJudgeConfig | None = None
        if "llm_judge" in scorer_names:
            if judge_model is None or not judge_model.strip():
                raise LLMJudgeConfigError(
                    "--judge-model (or TRACE2REGRESSION_JUDGE_MODEL) is required when using "
                    "the 'llm_judge' scorer."
                )
            rubric_text = _load_rubric_file(judge_rubric) if judge_rubric is not None else None
            try:
                llm_judge_config = LLMJudgeConfig(
                    provider=judge_provider.value,
                    model=judge_model,
                    base_url=judge_base_url,
                    api_key_env=judge_api_key_env,
                    rubric=rubric_text,
                    pass_threshold=judge_pass_threshold,
                    timeout=judge_timeout,
                    temperature=judge_temperature,
                )
            except ValidationError as exc:
                details = "; ".join(err.get("msg", "validation error") for err in exc.errors())
                raise LLMJudgeConfigError(f"Invalid llm_judge configuration: {details}") from None

        resolved_scorers = resolve_scorers(scorer_names, llm_judge_config=llm_judge_config)
        eval_report = run_eval(
            dataset_dir,
            scorers=resolved_scorers,
            split=split.value,
            min_pass_rate=min_pass_rate,
            created_at=created_at,
        )
        out_dir = output if output is not None else dataset_dir
        report_json_path, report_md_path = write_report_artifacts(
            eval_report,
            out_dir,
            max_failures=max_failures,
        )
    except (ValueError, ReportError, OSError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from None

    typer.echo(
        f"Evaluated dataset: {dataset_dir} "
        f"(split: {eval_report.split}, cases: {eval_report.total_cases})"
    )
    pad = max(len(s.scorer) for s in eval_report.summaries) + 1
    for summary in eval_report.summaries:
        rate_str = "N/A" if summary.pass_rate is None else f"{summary.pass_rate:.1%}"
        extra = f", {summary.errored} errored" if summary.errored else ""
        label = f"{summary.scorer}:".ljust(pad)
        typer.echo(
            f"  {label} {rate_str} "
            f"({summary.passed}/{summary.scored_cases} passed, "
            f"{summary.unscored} unscored{extra})"
        )

    if not eval_report.gate.enabled:
        gate_label = "DISABLED"
    elif eval_report.gate.passed:
        gate_label = "PASS"
    else:
        gate_label = "FAIL"

    typer.echo(f"Gate: {gate_label} — {eval_report.gate.reason}")
    typer.echo("Reports written:")
    typer.echo(f"  {report_json_path}")
    typer.echo(f"  {report_md_path}")

    if eval_report.gate.enabled and not eval_report.gate.passed:
        raise typer.Exit(code=1)


@app.command()
def report(
    report_json: Annotated[
        Path,
        typer.Argument(help="Path to an existing report.json artifact."),
    ],
    output: Annotated[
        Path | None,
        typer.Option(
            "-o",
            "--output",
            help="Write Markdown report to file path (prints to stdout if omitted).",
        ),
    ] = None,
    min_pass_rate: Annotated[
        float | None,
        typer.Option(
            "--min-pass-rate",
            help="Re-evaluate gate against stored summaries without re-running scorers.",
        ),
    ] = None,
    max_failures: Annotated[
        int,
        typer.Option("--max-failures", help="Maximum failing case rows included in report.md."),
    ] = 20,
) -> None:
    """Render a Markdown report from an existing report.json artifact."""
    try:
        eval_report = load_report(report_json)
        if min_pass_rate is not None:
            eval_report = reevaluate_report_gate(eval_report, min_pass_rate)
        markdown = render_markdown(eval_report, max_failures=max_failures)
        if output is not None:
            _write_files_atomically(output.parent, {output.name: markdown.encode("utf-8")})
        else:
            typer.echo(markdown, nl=False)
    except (ReportError, OSError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from None

    if min_pass_rate is not None and not eval_report.gate.passed:
        raise typer.Exit(code=1)
