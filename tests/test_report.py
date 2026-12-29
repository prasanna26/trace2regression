"""Unit and CLI integration tests for evaluation runner, release gates, and reports."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from trace2regression.cli import app
from trace2regression.curate import build_dataset
from trace2regression.report import (
    ReportError,
    evaluate_gate,
    load_report,
    render_markdown,
    run_eval,
    truncate_excerpt,
)
from trace2regression.schema import CaseScore, DatasetCase, EvalReport, ScorerSummary
from trace2regression.scorers import resolve_scorers

runner = CliRunner()


def _build_fixture_dataset(tmp_path: Path, records: list[dict]) -> Path:
    raw = tmp_path / "traces.jsonl"
    raw.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    ds_dir = tmp_path / "ds"
    build_dataset(raw, ds_dir, seed=42, train_ratio=0.8, created_at="2026-12-28T00:00:00Z")
    return ds_dir


def test_truncate_excerpt() -> None:
    assert truncate_excerpt("hello\n\tworld   again", max_len=50) == "hello world again"
    assert truncate_excerpt("a" * 20, max_len=10) == "aaaaaaa..."
    assert truncate_excerpt("abcdef", max_len=3) == "abc"


def test_evaluate_gate_variants() -> None:
    s_pass = ScorerSummary(
        scorer="contains",
        total_cases=10,
        scored_cases=10,
        passed=9,
        failed=1,
        errored=0,
        unscored=0,
        pass_rate=0.9,
    )
    s_fail = ScorerSummary(
        scorer="exact",
        total_cases=10,
        scored_cases=10,
        passed=8,
        failed=2,
        errored=0,
        unscored=0,
        pass_rate=0.8,
    )
    s_zero = ScorerSummary(
        scorer="regex",
        total_cases=5,
        scored_cases=0,
        passed=0,
        failed=0,
        errored=0,
        unscored=5,
        pass_rate=None,
    )

    disabled = evaluate_gate([s_fail], None)
    assert disabled.enabled is False
    assert disabled.passed is True

    # Exact threshold passes
    passed = evaluate_gate([s_pass], 0.9)
    assert passed.enabled is True
    assert passed.passed is True
    assert passed.failing_scorers == []

    # Multi-scorer gate fails if ANY scorer misses threshold
    multi_fail = evaluate_gate([s_pass, s_fail], 0.9)
    assert multi_fail.passed is False
    assert multi_fail.failing_scorers == ["exact"]
    assert "exact=80.0% (8/10)" in multi_fail.reason

    # 0 scored cases fails active gate (never silently passes 0/0)
    zero_fail = evaluate_gate([s_zero], 0.5)
    assert zero_fail.passed is False
    assert zero_fail.failing_scorers == ["regex"]
    assert "regex has 0 scored cases" in zero_fail.reason

    with pytest.raises(ReportError, match="--min-pass-rate"):
        evaluate_gate([s_pass], 1.5)
    with pytest.raises(ReportError, match="--min-pass-rate"):
        evaluate_gate([s_pass], float("nan"))


def test_run_eval_unscored_error_split_and_custom_scorer(tmp_path: Path) -> None:
    ds_dir = _build_fixture_dataset(
        tmp_path,
        [
            {
                "id": "case-1",
                "input": "Need invoice PDF | urgent",
                "output": "BILLING_INVOICE",
                "expected": "BILLING_INVOICE",
            },
            {
                "id": "case-2",
                "input": "Verbose answer case",
                "output": "Routed to BILLING_REFUND queue.",
                "expected": "BILLING_REFUND",
            },
            {
                "id": "case-3",
                "input": "Unlabeled production trace",
                "output": "GENERAL_INQUIRY",
                "expected": None,
            },
            {
                "id": "case-4",
                "input": "Bad regex pattern in expected",
                "output": "ACCESS_SSO",
                "expected": "[broken-regex",
            },
        ],
    )

    report = run_eval(
        ds_dir,
        scorers=resolve_scorers(["exact", "contains", "regex"]),
        min_pass_rate=0.9,
        created_at="2026-12-28T12:00:00Z",
    )
    assert report.total_cases == 4
    assert report.dataset_manifest_hash is not None
    assert report.gate.passed is False

    by_scorer = {s.scorer: s for s in report.summaries}
    # case-3 is unscored -> scored_cases == 3 for every scorer
    assert by_scorer["exact"].unscored == 1
    assert by_scorer["exact"].scored_cases == 3
    assert by_scorer["exact"].passed == 1
    assert by_scorer["exact"].failed == 2

    # contains passes case-1 and case-2, fails case-4
    assert by_scorer["contains"].passed == 2
    assert by_scorer["contains"].failed == 1
    assert by_scorer["contains"].errored == 0

    # regex passes case-1 and case-2, errors on case-4
    assert by_scorer["regex"].passed == 2
    assert by_scorer["regex"].failed == 0
    assert by_scorer["regex"].errored == 1
    assert by_scorer["regex"].scored_cases == 3
    assert by_scorer["regex"].pass_rate == pytest.approx(2 / 3)

    # Unscored case-3 never appears in failures
    assert all(f.case_id != "case-3" for f in report.failures)
    assert any(f.case_id == "case-4" and f.status == "error" for f in report.failures)

    # Custom Scorer Protocol works seamlessly in run_eval
    class AlwaysPassJudge:
        name = "custom_judge"

        def score(self, case: DatasetCase) -> CaseScore:
            return CaseScore(
                case_id=case.id,
                scorer=self.name,
                status="pass",
                score=1.0,
                reason="Looks good",
            )

    custom_report = run_eval(ds_dir, scorers=[AlwaysPassJudge()], min_pass_rate=1.0)
    assert custom_report.gate.passed is True
    assert custom_report.summaries[0].scorer == "custom_judge"


def test_render_markdown_escapes_tables_and_truncates_failures(tmp_path: Path) -> None:
    ds_dir = _build_fixture_dataset(
        tmp_path,
        [
            {
                "id": f"case-{i:02d}",
                "input": f"Input with | pipe and `tick` #{i}",
                "output": "WRONG | `VAL`",
                "expected": "RIGHT | `VAL`",
            }
            for i in range(1, 5)
        ],
    )
    # Remove manifest.json to also verify fallback to cases_sha256 in Markdown
    (ds_dir / "manifest.json").unlink()

    report = run_eval(
        ds_dir,
        scorers=resolve_scorers(["exact"]),
        min_pass_rate=0.9,
        created_at="2026-12-28T12:00:00Z",
    )
    md = render_markdown(report, max_failures=2)
    assert "❌ FAIL" in md
    assert "cases_sha256:" in md
    assert "## Failing Cases (showing 2 of 4)" in md
    assert "_... and 2 more failing cases (see report.json)._" in md
    assert "\\|" in md
    assert "\\`" in md


def test_render_markdown_groups_multi_scorer_failures_and_errors_per_case(
    tmp_path: Path,
) -> None:
    ds_dir = _build_fixture_dataset(
        tmp_path,
        [
            {
                "id": "case-a",
                "input": "Bad regex pattern in expected",
                "output": "WRONG_QUEUE",
                "expected": "[unclosed",
            },
            {
                "id": "case-b",
                "input": "Verbose answer only fails exact",
                "output": "Routed to BILLING_REFUND.",
                "expected": "BILLING_REFUND",
            },
        ],
    )

    report = run_eval(
        ds_dir,
        scorers=resolve_scorers(["exact", "contains", "regex"]),
        min_pass_rate=0.9,
        created_at="2026-12-28T12:00:00Z",
    )
    # Lossless per-(case_id, scorer) failures preserved in report.json model:
    # case-a fails exact, contains, regex(error) = 3; case-b fails exact = 1 -> 4 raw failures
    assert len(report.failures) == 4

    md = render_markdown(report, max_failures=20)
    assert "## Failing Cases (showing 2 of 2)" in md
    assert "| Case ID | Split | Failed Scorers | Input | Expected | Actual | Reasons |" in md
    # case-a appears once with scorer order preserved and error status tagged
    assert md.count("| `case-a` |") == 1
    assert "| `exact`, `contains`, `regex` (error) |" in md
    assert "regex: Invalid regex pattern" in md
    # case-b appears once with single scorer and unprefixed reason
    assert md.count("| `case-b` |") == 1
    assert "| `exact` |" in md

    # max_failures truncates on unique failing cases (1 of 2, not 1 of 4)
    truncated = render_markdown(report, max_failures=1)
    assert "## Failing Cases (showing 1 of 2)" in truncated
    assert "| `case-a` |" in truncated
    assert "| `case-b` |" not in truncated
    assert "_... and 1 more failing case (see report.json)._" in truncated


def test_cli_run_and_standalone_report_exit_codes(tmp_path: Path) -> None:
    ds_dir = _build_fixture_dataset(
        tmp_path,
        [
            {
                "id": "c-1",
                "input": "Reset password",
                "output": "ACCESS_RESET",
                "expected": "ACCESS_RESET",
            },
            {"id": "c-2", "input": "Billing question", "output": "GENERAL", "expected": "BILLING"},
            {"id": "c-3", "input": "Unlabeled trace", "output": "OTHER", "expected": None},
        ],
    )
    out_dir = tmp_path / "reports"

    # Gate fails (50% < 90%) -> exit 1, but artifacts are still written
    fail_run = runner.invoke(
        app,
        [
            "run",
            str(ds_dir),
            "--scorers",
            "exact,contains",
            "--min-pass-rate",
            "0.9",
            "-o",
            str(out_dir),
            "--created-at",
            "2026-12-28T15:00:00Z",
        ],
    )
    assert fail_run.exit_code == 1
    assert "Gate: FAIL" in fail_run.stdout
    report_json = out_dir / "report.json"
    report_md = out_dir / "report.md"
    assert report_json.exists()
    assert report_md.exists()

    parsed = EvalReport.model_validate_json(report_json.read_text(encoding="utf-8"))
    assert parsed.gate.passed is False
    assert parsed.total_cases == 3

    # Gate passes (50% >= 50%) -> exit 0
    pass_run = runner.invoke(
        app,
        [
            "run",
            str(ds_dir),
            "--scorers",
            "exact",
            "--min-pass-rate",
            "0.5",
            "-o",
            str(tmp_path / "pass_reports"),
        ],
    )
    assert pass_run.exit_code == 0
    assert "Gate: PASS" in pass_run.stdout

    # Delete cases.jsonl to prove `report` is completely self-contained from report.json
    (ds_dir / "cases.jsonl").unlink()

    # Standalone report without --min-pass-rate preserves stored verdict and exits 0
    rerender = runner.invoke(app, ["report", str(report_json)])
    assert rerender.exit_code == 0
    assert "# trace2regression Evaluation Report" in rerender.stdout
    assert "❌ FAIL" in rerender.stdout
    assert "`c-2`" in rerender.stdout

    # Standalone report with relaxed --min-pass-rate 0.5 re-evaluates to PASS and exits 0
    relaxed_md = tmp_path / "relaxed.md"
    relaxed = runner.invoke(
        app,
        ["report", str(report_json), "--min-pass-rate", "0.5", "-o", str(relaxed_md)],
    )
    assert relaxed.exit_code == 0
    assert "✅ PASS" in relaxed_md.read_text(encoding="utf-8")

    # Standalone report with strict --min-pass-rate 0.95 fails gate and exits 1
    strict = runner.invoke(app, ["report", str(report_json), "--min-pass-rate", "0.95"])
    assert strict.exit_code == 1
    assert "❌ FAIL" in strict.stdout

    # Bad scorer or missing file -> exit 2
    bad_scorer = runner.invoke(app, ["run", str(ds_dir), "--scorers", "nonexistent"])
    assert bad_scorer.exit_code == 2

    missing_report = runner.invoke(app, ["report", str(tmp_path / "missing.json")])
    assert missing_report.exit_code == 2


def test_cli_run_zero_scored_cases_fails_active_gate(tmp_path: Path) -> None:
    ds_dir = _build_fixture_dataset(
        tmp_path,
        [
            {"id": "u-1", "input": "Trace without expected", "output": "OK", "expected": None},
            {"id": "u-2", "input": "Another unlabeled trace", "output": "OK", "expected": None},
        ],
    )
    res = runner.invoke(app, ["run", str(ds_dir), "--scorers", "exact", "--min-pass-rate", "0.5"])
    assert res.exit_code == 1
    assert "0 scored cases" in res.stdout
    assert (ds_dir / "report.json").exists()
    assert (ds_dir / "report.md").exists()

    loaded = load_report(ds_dir / "report.json")
    assert loaded.summaries[0].pass_rate is None
    assert loaded.gate.passed is False
    assert "| `exact` | N/A |" in (ds_dir / "report.md").read_text(encoding="utf-8")


def test_cli_run_split_filter(tmp_path: Path) -> None:
    ds_dir = _build_fixture_dataset(
        tmp_path,
        [
            {
                "id": f"item-{i:02d}",
                "input": f"Help request {i}",
                "output": "GENERAL_SUPPORT",
                "expected": "GENERAL_SUPPORT",
            }
            for i in range(1, 11)
        ],
    )
    train_out = tmp_path / "train_out"
    dev_out = tmp_path / "dev_out"

    train_res = runner.invoke(app, ["run", str(ds_dir), "--split", "train", "-o", str(train_out)])
    dev_res = runner.invoke(app, ["run", str(ds_dir), "--split", "dev", "-o", str(dev_out)])

    assert train_res.exit_code == 0
    assert dev_res.exit_code == 0

    train_report = load_report(train_out / "report.json")
    dev_report = load_report(dev_out / "report.json")
    assert train_report.split == "train"
    assert dev_report.split == "dev"
    assert train_report.total_cases + dev_report.total_cases == 10
    assert train_report.total_cases > 0
    assert dev_report.total_cases > 0
