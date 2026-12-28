"""Smoke tests for the trace2regression CLI entrypoint."""

from typer.testing import CliRunner

from trace2regression import __version__
from trace2regression.cli import app

runner = CliRunner()


def test_help() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "trace2regression" in result.stdout
    assert "build" in result.stdout
    assert "run" in result.stdout
    assert "report" in result.stdout


def test_version_long_and_short() -> None:
    for flag in ("--version", "-V"):
        result = runner.invoke(app, [flag])
        assert result.exit_code == 0
        assert result.stdout.strip() == f"trace2regression {__version__}"


def test_unknown_command_exits_2() -> None:
    result = runner.invoke(app, ["does-not-exist"])
    assert result.exit_code == 2
