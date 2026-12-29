"""End-to-end tests exercising the 3-command workflow against the bundled example traces."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from trace2regression.cli import app
from trace2regression.schema import EvalReport, Manifest

runner = CliRunner()

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_TRACES = REPO_ROOT / "examples" / "support_triage_traces.jsonl"


def test_e2e_support_triage_workflow(tmp_path: Path) -> None:
    assert EXAMPLE_TRACES.exists()

    ds_first = tmp_path / "ds_first"
    ds_second = tmp_path / "ds_second"

    # 1. Build dataset twice with different timestamps and assert full determinism
    build_1 = runner.invoke(
        app,
        [
            "build",
            str(EXAMPLE_TRACES),
            "-o",
            str(ds_first),
            "--created-at",
            "2026-12-28T10:00:00Z",
        ],
    )
    assert build_1.exit_code == 0, build_1.output

    build_2 = runner.invoke(
        app,
        [
            "build",
            str(EXAMPLE_TRACES),
            "-o",
            str(ds_second),
            "--created-at",
            "2026-12-28T23:59:59Z",
        ],
    )
    assert build_2.exit_code == 0, build_2.output

    assert (ds_first / "cases.jsonl").read_bytes() == (ds_second / "cases.jsonl").read_bytes()

    m1 = Manifest.model_validate_json((ds_first / "manifest.json").read_text(encoding="utf-8"))
    m2 = Manifest.model_validate_json((ds_second / "manifest.json").read_text(encoding="utf-8"))
    assert m1.manifest_hash == m2.manifest_hash
    assert m1.total_input_records == 20
    assert m1.duplicates_removed == 2
    assert m1.dropped_duplicate_ids == ["triage-019", "triage-020"]
    assert m1.case_count == 18
    assert sum(m1.split_counts.values()) == 18

    # 2. Run deterministic scorers with a 90% release gate (deliberately fails -> exit 1)
    run_res = runner.invoke(
        app,
        [
            "run",
            str(ds_first),
            "--scorers",
            "exact,contains,regex",
            "--min-pass-rate",
            "0.9",
            "--created-at",
            "2026-12-28T10:05:00Z",
        ],
    )
    assert run_res.exit_code == 1
    assert "Gate: FAIL" in run_res.stdout

    report_json_path = ds_first / "report.json"
    report_md_path = ds_first / "report.md"
    assert report_json_path.exists()
    assert report_md_path.exists()

    eval_report = EvalReport.model_validate_json(report_json_path.read_text(encoding="utf-8"))
    assert eval_report.total_cases == 18
    assert eval_report.dataset_manifest_hash == m1.manifest_hash
    assert eval_report.gate.passed is False
    assert eval_report.gate.failing_scorers == ["exact", "contains", "regex"]

    by_scorer = {s.scorer: s for s in eval_report.summaries}
    assert by_scorer["exact"].unscored == 2
    assert by_scorer["exact"].scored_cases == 16
    assert by_scorer["exact"].passed == 11
    assert by_scorer["contains"].passed == 13
    assert by_scorer["regex"].passed == 13

    # report.json stays lossless (11 per-(case, scorer) failures); report.md groups per case
    assert len(eval_report.failures) == 11

    report_md = report_md_path.read_text(encoding="utf-8")
    assert "# trace2regression Evaluation Report" in report_md
    assert "❌ FAIL" in report_md
    assert "## Scorer Summary" in report_md
    assert "## Failing Cases (showing 5 of 5)" in report_md
    # Verbose responses fail exact only (1 row each); wrong queues fail all three (1 row each)
    assert report_md.count("| `triage-004` |") == 1
    assert report_md.count("| `triage-008` |") == 1
    assert report_md.count("| `triage-011` |") == 1
    assert report_md.count("| `triage-014` |") == 1
    assert report_md.count("| `triage-016` |") == 1
    assert "| `exact`, `contains`, `regex` |" in report_md
    # Unscored cases are never listed as failures
    assert "`triage-017`" not in report_md
    assert "`triage-018`" not in report_md

    # 3. Standalone report re-renders Markdown without re-scoring
    rerender_ok = runner.invoke(app, ["report", str(report_json_path)])
    assert rerender_ok.exit_code == 0
    assert rerender_ok.stdout == report_md

    # Re-applying --min-pass-rate 0.9 on report.json exits 1
    rerender_gate_fail = runner.invoke(
        app,
        ["report", str(report_json_path), "--min-pass-rate", "0.9"],
    )
    assert rerender_gate_fail.exit_code == 1
    assert "❌ FAIL" in rerender_gate_fail.stdout
