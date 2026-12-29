"""Smoke tests for the trace2regression CLI entrypoint."""

import subprocess
import sys
from importlib.metadata import entry_points
from pathlib import Path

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


def test_t2r_alias_console_script_registered_and_executable() -> None:
    scripts = {ep.name: ep.value for ep in entry_points(group="console_scripts")}
    assert scripts.get("trace2regression") == "trace2regression.cli:app"
    assert scripts.get("t2r") == "trace2regression.cli:app"

    t2r_bin = Path(sys.executable).parent / "t2r"
    assert t2r_bin.exists()
    proc = subprocess.run([str(t2r_bin), "--version"], check=True, capture_output=True, text=True)
    assert proc.stdout.strip() == f"trace2regression {__version__}"
