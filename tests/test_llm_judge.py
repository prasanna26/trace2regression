"""Offline unit tests for stdlib LLMJudgeScorer, config validation, retries, and redaction."""

from __future__ import annotations

import json
import urllib.error
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from trace2regression.cli import app
from trace2regression.curate import build_dataset
from trace2regression.llm_judge import (
    HTTPResponse,
    JudgeParseError,
    LLMJudgeConfig,
    LLMJudgeConfigError,
    LLMJudgeScorer,
    build_judge_prompt,
    is_localhost_url,
    parse_judge_response,
    redact_secret,
    sanitize_base_url,
)
from trace2regression.report import render_markdown, run_eval, write_report_artifacts
from trace2regression.schema import DatasetCase, ToolCall
from trace2regression.scorers import Scorer

SENTINEL_SECRET = "sk-secret-sentinel-999"


def _case(
    *,
    case_id: str = "triage-004",
    input_text: str = "Card billed twice for annual renewal; need refund.",
    output: str = "Routed to BILLING_REFUND after verifying duplicate charge.",
    expected: str | None = "BILLING_REFUND",
    with_tools: bool = False,
) -> DatasetCase:
    tools = (
        [ToolCall(name="lookup_account", args={"plan": "business"}, result={"invoices": 2})]
        if with_tools
        else []
    )
    return DatasetCase(
        id=case_id,
        input=input_text,
        output=output,
        expected=expected,
        tool_calls=tools,
        split="dev",
    )


def _openai_ok(content: str, *, prompt_tokens: int = 120, completion_tokens: int = 24) -> str:
    return json.dumps(
        {
            "choices": [{"message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
        }
    )


def _anthropic_ok(text: str, *, input_tokens: int = 110, output_tokens: int = 19) -> str:
    return json.dumps(
        {
            "content": [{"type": "text", "text": text}],
            "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
        }
    )


def test_url_sanitization_localhost_and_redaction() -> None:
    assert is_localhost_url("http://localhost:11434/v1") is True
    assert is_localhost_url("http://127.0.0.1:8000/v1") is True
    assert is_localhost_url("http://[::1]:11434/v1") is True
    assert is_localhost_url("https://api.openai.com/v1") is False

    assert sanitize_base_url("https://user:pass@api.openai.com/v1?api_key=abc#frag") == (
        "api.openai.com"
    )
    assert sanitize_base_url("http://localhost:11434/v1?debug=1") == "localhost:11434"
    assert sanitize_base_url("http://[::1]:11434/v1") == "[::1]:11434"

    assert redact_secret(f"bad token {SENTINEL_SECRET}!", SENTINEL_SECRET) == (
        "bad token [REDACTED]!"
    )
    assert redact_secret("unchanged", None) == "unchanged"


def test_config_validation_edges() -> None:
    with pytest.raises(ValueError, match="model"):
        LLMJudgeConfig(model="   ")
    with pytest.raises(ValueError, match="base_url"):
        LLMJudgeConfig(model="gpt-4o-mini", base_url="ftp://example.com")
    with pytest.raises(ValueError, match="pass_threshold"):
        LLMJudgeConfig(model="gpt-4o-mini", pass_threshold=1.2)
    with pytest.raises(ValueError, match="timeout"):
        LLMJudgeConfig(model="gpt-4o-mini", timeout=0.0)
    with pytest.raises(ValueError, match="temperature"):
        LLMJudgeConfig(provider="anthropic", model="claude-3-5-haiku-latest", temperature=1.5)
    with pytest.raises(ValueError, match="rubric"):
        LLMJudgeConfig(model="gpt-4o-mini", rubric="   \n  ")


def test_build_prompt_includes_tool_calls_expected_and_rubric() -> None:
    prompt = build_judge_prompt(_case(with_tools=True), rubric="Check queue accuracy.")
    assert "## Input" in prompt
    assert "## Agent Output" in prompt
    assert "## Tool Calls" in prompt
    assert "lookup_account" in prompt
    assert "## Expected Reference" in prompt
    assert "## Evaluation Rubric" in prompt
    assert "Check queue accuracy." in prompt


def test_parse_judge_response_variants_and_errors() -> None:
    direct = parse_judge_response(
        '{"score": 0.9, "reason": "Exact queue intent.", "criteria": {"routing": 1.0}}'
    )
    assert direct.score == 0.9
    assert direct.reason == "Exact queue intent."
    assert direct.criteria == {"routing": 1.0}

    fenced = parse_judge_response(
        'Here is my evaluation:\n```json\n{"score": 0.75, "reason": "Good enough."}\n```'
    )
    assert fenced.score == 0.75
    assert fenced.reason == "Good enough."

    prose = parse_judge_response(
        'After careful review: {"score": 0.4, "reason": "Wrong queue."} Hope that helps!'
    )
    assert prose.score == 0.4
    assert prose.reason == "Wrong queue."

    # Verdict fallback when numeric score is omitted
    verdict_pass = parse_judge_response('{"verdict": "PASS", "reason": "Looks right"}')
    assert verdict_pass.score == 1.0
    verdict_fail = parse_judge_response('{"verdict": "fail"}')
    assert verdict_fail.score == 0.0
    assert "Judge score 0.00" in verdict_fail.reason

    # Bool scores, out-of-range scores, and malformed text must raise JudgeParseError
    with pytest.raises(JudgeParseError, match="number"):
        parse_judge_response('{"score": true, "reason": "nope"}')
    with pytest.raises(JudgeParseError, match="between 0.0 and 1.0"):
        parse_judge_response('{"score": 1.5, "reason": "too high"}')
    with pytest.raises(JudgeParseError, match="valid JSON object"):
        parse_judge_response("not json at all")


def test_openai_provider_request_response_and_threshold_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", SENTINEL_SECRET)
    seen: list[tuple[str, dict[str, str], dict[str, Any], float]] = []

    def fake_transport(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float
    ) -> HTTPResponse:
        seen.append((url, headers, payload, timeout))
        return HTTPResponse(
            200,
            _openai_ok(
                '{"score": 0.7, "verdict": "fail", "reason": "Meets threshold.", '
                '"criteria": {"accuracy": 0.7}}'
            ),
        )

    scorer = LLMJudgeScorer(
        LLMJudgeConfig(
            provider="openai",
            model="gpt-4o-mini",
            pass_threshold=0.7,
            timeout=15.0,
        ),
        transport=fake_transport,
    )
    assert isinstance(scorer, Scorer)

    result = scorer.score(_case(with_tools=True))
    # Deterministic rule: score >= pass_threshold (0.7 >= 0.7) => pass, ignoring conflicting verdict
    assert result.status == "pass"
    assert result.score == 0.7
    assert result.reason == "Meets threshold."
    assert result.metadata["provider"] == "openai"
    assert result.metadata["model"] == "gpt-4o-mini"
    assert result.metadata["base_url_host"] == "api.openai.com"
    assert result.metadata["criteria"] == {"accuracy": 0.7}
    assert result.metadata["usage"] == {"prompt_tokens": 120, "completion_tokens": 24}
    assert isinstance(result.metadata["latency_ms"], int)

    assert len(seen) == 1
    url, headers, payload, timeout = seen[0]
    assert url == "https://api.openai.com/v1/chat/completions"
    assert headers["Authorization"] == f"Bearer {SENTINEL_SECRET}"
    assert payload["model"] == "gpt-4o-mini"
    assert payload["temperature"] == 0.0
    assert "response_format" not in payload
    assert timeout == 15.0

    # Score strictly below pass_threshold -> fail
    below = LLMJudgeScorer(
        LLMJudgeConfig(provider="openai", model="gpt-4o-mini", pass_threshold=0.7),
        transport=lambda *_args: HTTPResponse(
            200, _openai_ok('{"score": 0.69, "verdict": "pass", "reason": "Just below."}')
        ),
    )
    below_res = below.score(_case())
    assert below_res.status == "fail"
    assert below_res.score == 0.69


def test_anthropic_provider_request_and_response(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", SENTINEL_SECRET)
    seen: list[tuple[str, dict[str, str], dict[str, Any], float]] = []

    def fake_transport(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float
    ) -> HTTPResponse:
        seen.append((url, headers, payload, timeout))
        return HTTPResponse(
            200,
            _anthropic_ok('```json\n{"score": 0.95, "reason": "Correct escalation."}\n```'),
        )

    scorer = LLMJudgeScorer(
        LLMJudgeConfig(provider="anthropic", model="claude-3-5-haiku-latest"),
        transport=fake_transport,
    )
    result = scorer.score(_case())
    assert result.status == "pass"
    assert result.score == 0.95
    assert result.metadata["usage"] == {"prompt_tokens": 110, "completion_tokens": 19}

    url, headers, payload, _ = seen[0]
    assert url == "https://api.anthropic.com/v1/messages"
    assert headers["x-api-key"] == SENTINEL_SECRET
    assert headers["anthropic-version"] == "2023-06-01"
    assert payload["max_tokens"] == 512
    assert "system" in payload


def test_localhost_keyless_allowed_and_cloud_missing_key_fails_fast(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    # Cloud endpoint without env var fails fast at construction
    with pytest.raises(LLMJudgeConfigError, match="OPENAI_API_KEY"):
        LLMJudgeScorer(LLMJudgeConfig(provider="openai", model="gpt-4o-mini"))

    # Localhost Ollama without API key succeeds and omits Authorization header
    seen_headers: list[dict[str, str]] = []

    def fake_ollama(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float
    ) -> HTTPResponse:
        seen_headers.append(headers)
        assert url == "http://localhost:11434/v1/chat/completions"
        return HTTPResponse(200, _openai_ok('{"score": 0.85, "reason": "Local judge passed."}'))

    local_scorer = LLMJudgeScorer(
        LLMJudgeConfig(
            provider="openai",
            model="llama3.2",
            base_url="http://localhost:11434/v1",
        ),
        transport=fake_ollama,
    )
    res = local_scorer.score(_case())
    assert res.status == "pass"
    assert res.metadata["base_url_host"] == "localhost:11434"
    assert "Authorization" not in seen_headers[0]


def test_expected_none_unscored_without_rubric_and_scored_with_rubric(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    calls = 0

    def counting_transport(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float
    ) -> HTTPResponse:
        nonlocal calls
        calls += 1
        return HTTPResponse(200, _openai_ok('{"score": 0.88, "reason": "Polite helpful reply."}'))

    # expected=None & rubric=None => unscored, zero HTTP calls
    no_rubric = LLMJudgeScorer(
        LLMJudgeConfig(model="llama3.2", base_url="http://127.0.0.1:11434/v1"),
        transport=counting_transport,
    )
    unscored = no_rubric.score(_case(expected=None))
    assert unscored.status == "unscored"
    assert unscored.score is None
    assert calls == 0

    # expected=None & rubric provided => judged via rubric
    with_rubric = LLMJudgeScorer(
        LLMJudgeConfig(
            model="llama3.2",
            base_url="http://127.0.0.1:11434/v1",
            rubric="Grade helpfulness and safe triage escalation.",
        ),
        transport=counting_transport,
    )
    scored = with_rubric.score(_case(expected=None))
    assert scored.status == "pass"
    assert scored.score == 0.88
    assert calls == 1
    assert "rubric_sha256" in scored.metadata


def test_retry_policy_on_retryable_statuses_timeouts_and_non_retryable_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    sleeps: list[float] = []
    responses: list[HTTPResponse | Exception] = [
        HTTPResponse(429, "rate limited"),
        TimeoutError("socket timed out"),
        HTTPResponse(200, _openai_ok('{"score": 0.9, "reason": "Recovered after retries."}')),
    ]

    def flaky_transport(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float
    ) -> HTTPResponse:
        nxt = responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    scorer = LLMJudgeScorer(
        LLMJudgeConfig(
            model="llama3.2",
            base_url="http://localhost:11434/v1",
            max_retries=2,
            retry_backoff_seconds=0.25,
        ),
        transport=flaky_transport,
        sleep=sleeps.append,
    )
    res = scorer.score(_case())
    assert res.status == "pass"
    assert sleeps == [0.25, 0.5]

    # Exhausted URLError -> status="error", never raises
    url_sleeps: list[float] = []

    def always_down(*_args: Any) -> HTTPResponse:
        raise urllib.error.URLError("connection refused")

    down_scorer = LLMJudgeScorer(
        LLMJudgeConfig(
            model="llama3.2",
            base_url="http://localhost:11434/v1",
            max_retries=1,
            retry_backoff_seconds=0.1,
        ),
        transport=always_down,
        sleep=url_sleeps.append,
    )
    down_res = down_scorer.score(_case())
    assert down_res.status == "error"
    assert down_res.score is None
    assert "Transport error" in (down_res.reason or "")
    assert url_sleeps == [0.1]

    # Non-retryable HTTP 400 -> fail immediately on attempt 0 (zero sleeps)
    bad_sleeps: list[float] = []
    bad_calls = 0

    def bad_req(*_args: Any) -> HTTPResponse:
        nonlocal bad_calls
        bad_calls += 1
        return HTTPResponse(400, '{"error":"bad model"}')

    no_retry = LLMJudgeScorer(
        LLMJudgeConfig(model="llama3.2", base_url="http://localhost:11434/v1", max_retries=2),
        transport=bad_req,
        sleep=bad_sleeps.append,
    )
    bad_res = no_retry.score(_case())
    assert bad_res.status == "error"
    assert bad_calls == 1
    assert bad_sleeps == []

    # Malformed model text -> status="error" without crashing
    malformed = LLMJudgeScorer(
        LLMJudgeConfig(model="llama3.2", base_url="http://localhost:11434/v1"),
        transport=lambda *_args: HTTPResponse(200, _openai_ok("sorry I cannot grade this")),
    )
    malformed_res = malformed.score(_case())
    assert malformed_res.status == "error"
    assert "Judge parse error" in (malformed_res.reason or "")


def test_secret_sentinel_never_leaks_in_case_score_or_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", SENTINEL_SECRET)

    raw = tmp_path / "traces.jsonl"
    raw.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "id": "c-401",
                        "input": "Reset my password",
                        "output": "ACCESS_RESET",
                        "expected": "ACCESS_RESET",
                    }
                ),
                json.dumps(
                    {
                        "id": "c-500",
                        "input": "Need billing refund",
                        "output": "BILLING_REFUND",
                        "expected": "BILLING_REFUND",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    ds_dir = tmp_path / "ds"
    build_dataset(raw, ds_dir, created_at="2026-12-29T00:00:00Z")

    status_iter = iter([401, 500])

    def echoing_error_transport(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float
    ) -> HTTPResponse:
        code = next(status_iter)
        return HTTPResponse(
            code,
            f"Upstream rejected credentials: Bearer {SENTINEL_SECRET} on {url}",
        )

    scorer = LLMJudgeScorer(
        LLMJudgeConfig(
            provider="openai",
            model="gpt-4o-mini",
            base_url=f"https://user:{SENTINEL_SECRET}@api.openai.com/v1?token={SENTINEL_SECRET}",
            max_retries=0,
        ),
        transport=echoing_error_transport,
        sleep=lambda _: None,
    )

    report = run_eval(
        ds_dir,
        scorers=[scorer],
        min_pass_rate=0.9,
        created_at="2026-12-29T00:05:00Z",
    )
    report_json_path, report_md_path = write_report_artifacts(report, ds_dir)

    assert report.gate.passed is False
    for score in report.scores:
        assert score.status == "error"
        assert SENTINEL_SECRET not in json.dumps(score.model_dump(mode="json"))
        assert "[REDACTED]" in (score.reason or "")
        assert score.metadata["base_url_host"] == "api.openai.com"

    report_json_text = report_json_path.read_text(encoding="utf-8")
    report_md_text = report_md_path.read_text(encoding="utf-8")
    assert SENTINEL_SECRET not in report_json_text
    assert SENTINEL_SECRET not in report_md_text
    assert SENTINEL_SECRET not in render_markdown(report)


def test_cli_llm_judge_mixed_scorers_rubric_gate_and_fail_fast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    repo_root = Path(__file__).resolve().parents[1]
    rubric_path = repo_root / "examples" / "support_triage_rubric.md"
    assert rubric_path.exists()

    raw = tmp_path / "traces.jsonl"
    raw.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "id": "t-pass",
                        "input": "Duplicate renewal charge, please refund.",
                        "output": "Routed to BILLING_REFUND after verifying duplicate charge.",
                        "expected": "BILLING_REFUND",
                    }
                ),
                json.dumps(
                    {
                        "id": "t-fail",
                        "input": "Unrecognized API token activity, revoke immediately.",
                        "output": "GENERAL_HOWTO",
                        "expected": "SECURITY_AUDIT",
                    }
                ),
                json.dumps(
                    {
                        "id": "t-unlabeled",
                        "input": "Do you have a dark mode roadmap?",
                        "output": "GENERAL_HOWTO",
                        "expected": None,
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    ds_dir = tmp_path / "ds"
    build_dataset(raw, ds_dir, created_at="2026-12-29T00:00:00Z")

    # 1. Fail-fast exit 2 when --judge-model is missing
    monkeypatch.delenv("TRACE2REGRESSION_JUDGE_MODEL", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    missing_model = runner.invoke(app, ["run", str(ds_dir), "--scorers", "exact,llm_judge"])
    assert missing_model.exit_code == 2
    assert "--judge-model" in missing_model.output

    # 2. Fail-fast exit 2 when cloud API key env var is unset
    missing_key = runner.invoke(
        app,
        ["run", str(ds_dir), "--scorers", "llm_judge", "--judge-model", "gpt-4o-mini"],
    )
    assert missing_key.exit_code == 2
    assert "OPENAI_API_KEY" in missing_key.output

    # 3. Fail-fast exit 2 when rubric path does not exist
    bad_rubric = runner.invoke(
        app,
        [
            "run",
            str(ds_dir),
            "--scorers",
            "llm_judge",
            "--judge-model",
            "llama3.2",
            "--judge-base-url",
            "http://localhost:11434/v1",
            "--judge-rubric",
            str(tmp_path / "missing_rubric.md"),
        ],
    )
    assert bad_rubric.exit_code == 2
    assert "Rubric file not found" in bad_rubric.output

    # 4. Deterministic-only run stays 100% isolated (never reads API key or rubric)
    det_only = runner.invoke(
        app,
        [
            "run",
            str(ds_dir),
            "--scorers",
            "exact",
            "--judge-rubric",
            str(tmp_path / "missing_rubric.md"),
            "-o",
            str(tmp_path / "det_out"),
        ],
    )
    assert det_only.exit_code == 0

    # 5. Mixed --scorers exact,contains,llm_judge with rubric (mocked transport) -> exit 1 on 0.9
    def mock_judge_transport(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float
    ) -> HTTPResponse:
        prompt = payload["messages"][1]["content"]
        if "Unrecognized API token activity" in prompt:
            return HTTPResponse(
                200,
                _openai_ok('{"score": 0.15, "reason": "Missed critical security escalation."}'),
            )
        return HTTPResponse(
            200,
            _openai_ok('{"score": 0.95, "reason": "Accurate and helpful triage routing."}'),
        )

    monkeypatch.setattr("trace2regression.llm_judge.default_urllib_transport", mock_judge_transport)
    monkeypatch.setenv("OPENAI_API_KEY", SENTINEL_SECRET)

    mixed_out = tmp_path / "mixed_out"
    mixed_fail = runner.invoke(
        app,
        [
            "run",
            str(ds_dir),
            "--scorers",
            "exact,contains,llm_judge",
            "--judge-model",
            "gpt-4o-mini",
            "--judge-rubric",
            str(rubric_path),
            "--min-pass-rate",
            "0.9",
            "-o",
            str(mixed_out),
            "--created-at",
            "2026-12-29T00:10:00Z",
        ],
    )
    assert mixed_fail.exit_code == 1
    assert "llm_judge:" in mixed_fail.stdout
    assert "66.7% (2/3 passed, 0 unscored)" in mixed_fail.stdout
    assert SENTINEL_SECRET not in mixed_fail.output
    assert (mixed_out / "report.json").exists()
    assert (mixed_out / "report.md").exists()

    # 6. Passing gate -> exit 0 (2/3 = 66.7% >= 60.0%)
    pass_out = tmp_path / "pass_out"
    pass_run = runner.invoke(
        app,
        [
            "run",
            str(ds_dir),
            "--scorers",
            "llm_judge",
            "--judge-model",
            "gpt-4o-mini",
            "--judge-rubric",
            str(rubric_path),
            "--min-pass-rate",
            "0.6",
            "-o",
            str(pass_out),
        ],
    )
    assert pass_run.exit_code == 0
    assert "Gate: PASS" in pass_run.stdout

    # 7. CLI error path with echoing HTTP 401 never leaks secret to stdout/stderr/report files
    monkeypatch.setattr(
        "trace2regression.llm_judge.default_urllib_transport",
        lambda url, *_args: HTTPResponse(401, f"Unauthorized key {SENTINEL_SECRET} at {url}"),
    )
    err_out = tmp_path / "err_out"
    err_run = runner.invoke(
        app,
        [
            "run",
            str(ds_dir),
            "--scorers",
            "llm_judge",
            "--judge-model",
            "gpt-4o-mini",
            "--min-pass-rate",
            "0.5",
            "-o",
            str(err_out),
        ],
    )
    assert err_run.exit_code == 1
    assert SENTINEL_SECRET not in err_run.output
    assert SENTINEL_SECRET not in (err_out / "report.json").read_text(encoding="utf-8")
    assert SENTINEL_SECRET not in (err_out / "report.md").read_text(encoding="utf-8")
