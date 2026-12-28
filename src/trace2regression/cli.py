"""Command-line interface for trace2regression."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from trace2regression import __version__
from trace2regression.curate import BuildValidationError, CurateError, build_dataset

app = typer.Typer(
    name="trace2regression",
    help="Turn agent JSONL traces into deterministic eval datasets and CI release gates.",
    add_completion=False,
    pretty_exceptions_enable=False,
    no_args_is_help=True,
)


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
def run() -> None:
    """Run deterministic scorers against a curated dataset and evaluate release gates."""
    typer.echo("run command is not yet implemented.", err=True)
    raise typer.Exit(code=2)


@app.command()
def report() -> None:
    """Render a Markdown report from an existing report.json artifact."""
    typer.echo("report command is not yet implemented.", err=True)
    raise typer.Exit(code=2)
