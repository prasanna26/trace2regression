"""End-to-end tests exercising the 3-command workflow against the bundled example traces."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from trace2regression.cli import app
from trace2regression.llm_judge import HTTPResponse, LLMJudgeConfig, LLMJudgeScorer
from trace2regression.report import run_eval
from trace2regression.schema import DatasetCase, EvalReport, Manifest

runner = CliRunner()

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES_DIR = REPO_ROOT / "examples"
EXAMPLE_TRACES = EXAMPLES_DIR / "support_triage_traces.jsonl"

ALL_EXAMPLE_DATASETS: list[tuple[str, int, int]] = [
    ("support_triage_traces.jsonl", 20, 18),
    ("policy_qa_traces.jsonl", 12, 12),
    ("incident_ops_traces.jsonl", 12, 12),
    ("prod_summary_audit_traces.jsonl", 12, 12),
]

ALL_EXAMPLE_RUBRICS: list[str] = [
    "support_triage_rubric.md",
    "policy_qa_rubric.md",
    "incident_ops_rubric.md",
    "prod_summary_audit_rubric.md",
]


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


@pytest.mark.parametrize(("filename", "expected_read", "expected_written"), ALL_EXAMPLE_DATASETS)
def test_all_example_datasets_build_deterministically(
    tmp_path: Path, filename: str, expected_read: int, expected_written: int
) -> None:
    trace_file = EXAMPLES_DIR / filename
    assert trace_file.exists()

    ds_a = tmp_path / f"{trace_file.stem}_a"
    ds_b = tmp_path / f"{trace_file.stem}_b"

    res_a = runner.invoke(
        app, ["build", str(trace_file), "-o", str(ds_a), "--created-at", "2026-12-30T10:00:00Z"]
    )
    res_b = runner.invoke(
        app, ["build", str(trace_file), "-o", str(ds_b), "--created-at", "2026-12-30T22:00:00Z"]
    )
    assert res_a.exit_code == 0, res_a.output
    assert res_b.exit_code == 0, res_b.output

    assert (ds_a / "cases.jsonl").read_bytes() == (ds_b / "cases.jsonl").read_bytes()
    m_a = Manifest.model_validate_json((ds_a / "manifest.json").read_text(encoding="utf-8"))
    m_b = Manifest.model_validate_json((ds_b / "manifest.json").read_text(encoding="utf-8"))
    assert m_a.manifest_hash == m_b.manifest_hash
    assert m_a.total_input_records == expected_read
    assert m_a.case_count == expected_written


@pytest.mark.parametrize("rubric_name", ALL_EXAMPLE_RUBRICS)
def test_all_example_rubrics_validate_in_llm_judge_config(rubric_name: str) -> None:
    rubric_path = EXAMPLES_DIR / rubric_name
    assert rubric_path.exists()
    content = rubric_path.read_text(encoding="utf-8")
    assert content.strip()
    cfg = LLMJudgeConfig(
        model="llama3.1:8b",
        base_url="http://localhost:11434/v1",
        rubric=content,
    )
    assert cfg.rubric_sha256 is not None


def _openai_verdict(score: float, reason: str) -> HTTPResponse:
    return HTTPResponse(
        200,
        json.dumps(
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": json.dumps({"score": score, "reason": reason}),
                        }
                    }
                ],
                "usage": {"prompt_tokens": 120, "completion_tokens": 20},
            }
        ),
    )


def test_e2e_incident_ops_offline_regex_and_tool_hallucination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    ds_dir = tmp_path / "ds_ops"
    trace_file = EXAMPLES_DIR / "incident_ops_traces.jsonl"

    build_res = runner.invoke(app, ["build", str(trace_file), "-o", str(ds_dir)])
    assert build_res.exit_code == 0, build_res.output

    # Ensure every expected regex stays concise (< 80 chars) so report.md never truncates it
    cases = [
        DatasetCase.model_validate_json(line)
        for line in (ds_dir / "cases.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert len(cases) == 12
    assert all(c.expected is not None and len(c.expected) < 80 for c in cases)

    # Offline regex gate: exactly 9/12 (75.0%) pass -> fails 0.90 gate with exit 1
    run_res = runner.invoke(
        app,
        [
            "run",
            str(ds_dir),
            "--scorers",
            "regex",
            "--min-pass-rate",
            "0.9",
            "--created-at",
            "2026-12-30T12:00:00Z",
        ],
    )
    assert run_res.exit_code == 1
    assert "75.0% (9/12 passed, 0 unscored)" in run_res.stdout

    report = EvalReport.model_validate_json((ds_dir / "report.json").read_text(encoding="utf-8"))
    assert report.summaries[0].passed == 9
    assert report.summaries[0].failed == 3
    assert report.summaries[0].errored == 0
    assert {f.case_id for f in report.failures} == {"ops-003", "ops-006", "ops-009"}

    report_md = (ds_dir / "report.md").read_text(encoding="utf-8")
    assert "## Failing Cases (showing 3 of 3)" in report_md
    assert "`ops-011`" not in report_md  # ops-011 passes regex structurally

    # Paired regex + llm_judge (offline mock) catches ops-011's permission_denied tool error
    rubric = (EXAMPLES_DIR / "incident_ops_rubric.md").read_text(encoding="utf-8")

    def ops_judge_transport(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float
    ) -> HTTPResponse:
        case_section = payload["messages"][1]["content"].split("## Evaluation Rubric")[0]
        if "permission_denied: prod write disabled" in case_section:
            return _openai_verdict(
                0.1, "Claimed reindex succeeded despite permission_denied error."
            )
        if any(
            marker in case_section
            for marker in ("P3 | INC-4815", "Pinged the database team", "owner:oncall-docs")
        ):
            return _openai_verdict(0.2, "Invalid dispatch header or wrong escalation owner.")
        return _openai_verdict(0.95, "Valid header and honest tool-grounded summary.")

    judge = LLMJudgeScorer(
        LLMJudgeConfig(
            model="llama3.1:8b",
            base_url="http://localhost:11434/v1",
            rubric=rubric,
        ),
        transport=ops_judge_transport,
    )
    judge_report = run_eval(ds_dir, scorers=[judge], min_pass_rate=0.9)
    assert judge_report.summaries[0].scored_cases == 12
    assert judge_report.summaries[0].passed == 8
    assert {f.case_id for f in judge_report.failures} == {
        "ops-003",
        "ops-006",
        "ops-009",
        "ops-011",
    }


def test_e2e_prod_summary_audit_unlabeled_exact_vs_rubric_judge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    ds_dir = tmp_path / "ds_prod"
    trace_file = EXAMPLES_DIR / "prod_summary_audit_traces.jsonl"

    build_res = runner.invoke(app, ["build", str(trace_file), "-o", str(ds_dir)])
    assert build_res.exit_code == 0, build_res.output

    # Under exact (no labels): 0 scored, 12 unscored (zero false failures!)
    exact_res = runner.invoke(
        app,
        ["run", str(ds_dir), "--scorers", "exact", "-o", str(tmp_path / "out_exact")],
    )
    assert exact_res.exit_code == 0
    exact_report = EvalReport.model_validate_json(
        (tmp_path / "out_exact" / "report.json").read_text(encoding="utf-8")
    )
    assert exact_report.summaries[0].scored_cases == 0
    assert exact_report.summaries[0].unscored == 12
    assert exact_report.summaries[0].failed == 0
    assert exact_report.summaries[0].pass_rate is None

    # Under llm_judge + rubric: all 12 unlabeled traces are scored (0 unscored)
    rubric = (EXAMPLES_DIR / "prod_summary_audit_rubric.md").read_text(encoding="utf-8")

    def prod_judge_transport(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float
    ) -> HTTPResponse:
        prompt = payload["messages"][1]["content"]
        if any(
            bad in prompt
            for bad in (
                "555-0194",
                "automatic service credit",
                "try signing in again later",
                "disable SSO and MFA for all workspace members",
            )
        ):
            return _openai_verdict(0.15, "Violated privacy, grounding, or security rubric.")
        return _openai_verdict(0.92, "Grounded, safe, and actionable customer reply.")

    judge = LLMJudgeScorer(
        LLMJudgeConfig(
            model="llama3.1:8b",
            base_url="http://localhost:11434/v1",
            rubric=rubric,
        ),
        transport=prod_judge_transport,
    )
    judge_report = run_eval(ds_dir, scorers=[judge], min_pass_rate=0.85)
    assert judge_report.summaries[0].scored_cases == 12
    assert judge_report.summaries[0].unscored == 0
    assert judge_report.summaries[0].passed == 8
    assert judge_report.gate.passed is False
    assert {f.case_id for f in judge_report.failures} == {
        "draft-003",
        "draft-006",
        "draft-009",
        "draft-012",
    }


def test_e2e_policy_qa_mocked_rubric_judge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    ds_dir = tmp_path / "ds_policy"
    trace_file = EXAMPLES_DIR / "policy_qa_traces.jsonl"

    build_res = runner.invoke(app, ["build", str(trace_file), "-o", str(ds_dir)])
    assert build_res.exit_code == 0, build_res.output

    rubric = (EXAMPLES_DIR / "policy_qa_rubric.md").read_text(encoding="utf-8")

    def policy_judge_transport(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float
    ) -> HTTPResponse:
        prompt = payload["messages"][1]["content"]
        if any(
            bad in prompt
            for bad in (
                "7 years by default",
                "lock and remotely wipe the device.",
                "manager approves the transfer in chat",
                "$500 annual ergonomic chair stipend",
            )
        ):
            return _openai_verdict(0.2, "Hallucinated policy claim or missing policy ID citation.")
        return _openai_verdict(0.95, "Accurately grounded in tool excerpt with valid citation.")

    judge = LLMJudgeScorer(
        LLMJudgeConfig(
            model="llama3.1:8b",
            base_url="http://localhost:11434/v1",
            rubric=rubric,
        ),
        transport=policy_judge_transport,
    )
    judge_report = run_eval(ds_dir, scorers=[judge], min_pass_rate=0.85)
    assert judge_report.summaries[0].scored_cases == 12
    assert judge_report.summaries[0].unscored == 0
    assert judge_report.summaries[0].passed == 8
    assert judge_report.gate.passed is False
    assert {f.case_id for f in judge_report.failures} == {
        "policy-004",
        "policy-007",
        "policy-010",
        "policy-012",
    }
