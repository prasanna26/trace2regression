"""Command-line interface for trace2regression."""

from __future__ import annotations

import typer

from trace2regression import __version__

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
def build() -> None:
    """Validate, deduplicate, and split JSONL traces into a deterministic dataset."""
    typer.echo("build command is not yet implemented.", err=True)
    raise typer.Exit(code=2)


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
