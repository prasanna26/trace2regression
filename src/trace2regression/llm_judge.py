"""Stdlib-only LLM-as-a-judge scorer supporting OpenAI-compatible and Anthropic APIs."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any, Literal, NamedTuple
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from trace2regression.schema import CaseScore, DatasetCase

JudgeProvider = Literal["openai", "anthropic"]

DEFAULT_BASE_URLS: dict[JudgeProvider, str] = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
}

DEFAULT_API_KEY_ENVS: dict[JudgeProvider, str] = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
}

RETRYABLE_HTTP_STATUSES: frozenset[int] = frozenset({429, 502, 503, 504})
LOCALHOST_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "::1"})
ANTHROPIC_API_VERSION = "2023-06-01"
ANTHROPIC_MAX_TOKENS = 512
MAX_ERROR_BODY_LEN = 200

SYSTEM_PROMPT = (
    "You are a strict, objective evaluator for enterprise AI agent traces.\n"
    "Grade the agent output based on the provided input, optional tool calls, "
    "optional expected reference, and optional evaluation rubric.\n"
    "Respond with ONLY a single JSON object matching this exact structure "
    "(no markdown commentary outside the JSON):\n"
    '{"score": 0.0, "reason": "Concise 1-2 sentence explanation of the grade.", '
    '"criteria": {"accuracy": 1.0}}\n'
    'Rules: "score" must be a finite number between 0.0 and 1.0 inclusive; '
    '"reason" must be a concise string; "criteria" is optional.'
)

_FENCED_BLOCK_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


class LLMJudgeConfigError(ValueError):
    """Raised when llm_judge configuration, rubric, or required API key env var is invalid."""


class JudgeParseError(ValueError):
    """Raised when an LLM judge HTTP payload or JSON verdict cannot be parsed."""


class HTTPResponse(NamedTuple):
    """Minimal HTTP response returned by an HTTPTransport callable."""

    status_code: int
    body: str


class ParsedJudgeVerdict(NamedTuple):
    """Validated structured verdict extracted from raw LLM text."""

    score: float
    reason: str
    criteria: dict[str, Any] | None = None


HTTPTransport = Callable[[str, dict[str, str], dict[str, Any], float], HTTPResponse]
SleepFn = Callable[[float], None]


def is_localhost_url(url: str) -> bool:
    """Return True when the URL hostname resolves to a local loopback host."""
    hostname = urlparse(url).hostname
    return hostname is not None and hostname.lower() in LOCALHOST_HOSTS


def sanitize_base_url(url: str) -> str:
    """Return host (or host:port) only, stripping scheme, userinfo, path, query, and fragment."""
    parsed = urlparse(url)
    host = parsed.hostname or ""
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port is not None:
        if ":" in host:
            return f"[{host}]:{port}"
        return f"{host}:{port}"
    return host


def redact_secret(text: str, secret: str | None) -> str:
    """Replace all occurrences of a non-empty secret with '[REDACTED]'."""
    if not secret:
        return text
    return text.replace(secret, "[REDACTED]")


class LLMJudgeConfig(BaseModel):
    """Validated configuration for LLMJudgeScorer (never stores literal API secrets)."""

    model_config = ConfigDict(extra="forbid")

    provider: JudgeProvider = "openai"
    model: str
    base_url: str | None = None
    api_key_env: str | None = None
    rubric: str | None = None
    pass_threshold: float = 0.7
    timeout: float = 30.0
    temperature: float = 0.0
    max_retries: int = Field(default=2, ge=0, le=5)
    retry_backoff_seconds: float = 0.5

    @field_validator("model")
    @classmethod
    def _validate_model(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("model must be a non-empty string")
        return stripped

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        parsed = urlparse(stripped)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("base_url must be a valid http:// or https:// URL with a hostname")
        try:
            _ = parsed.port
        except ValueError as exc:
            raise ValueError(f"base_url has an invalid port: {exc}") from exc
        return stripped

    @field_validator("api_key_env")
    @classmethod
    def _validate_api_key_env(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("api_key_env must be a non-empty environment variable name")
        return stripped

    @field_validator("rubric")
    @classmethod
    def _validate_rubric(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.strip():
            raise ValueError("rubric must not be empty or whitespace-only")
        return value

    @field_validator("pass_threshold")
    @classmethod
    def _validate_pass_threshold(cls, value: float) -> float:
        if not math.isfinite(value) or not (0.0 <= value <= 1.0):
            raise ValueError("pass_threshold must be a finite float between 0.0 and 1.0")
        return value

    @field_validator("timeout")
    @classmethod
    def _validate_timeout(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0.0:
            raise ValueError("timeout must be a finite float greater than 0.0")
        return value

    @field_validator("retry_backoff_seconds")
    @classmethod
    def _validate_retry_backoff(cls, value: float) -> float:
        if not math.isfinite(value) or value < 0.0:
            raise ValueError("retry_backoff_seconds must be a finite float >= 0.0")
        return value

    @model_validator(mode="after")
    def _validate_temperature_for_provider(self) -> LLMJudgeConfig:
        max_temp = 1.0 if self.provider == "anthropic" else 2.0
        if not math.isfinite(self.temperature) or not (0.0 <= self.temperature <= max_temp):
            raise ValueError(
                f"temperature must be between 0.0 and {max_temp} for provider '{self.provider}'"
            )
        return self

    @property
    def resolved_base_url(self) -> str:
        return self.base_url if self.base_url is not None else DEFAULT_BASE_URLS[self.provider]

    @property
    def resolved_api_key_env(self) -> str:
        return (
            self.api_key_env
            if self.api_key_env is not None
            else DEFAULT_API_KEY_ENVS[self.provider]
        )

    @property
    def rubric_sha256(self) -> str | None:
        if self.rubric is None:
            return None
        return hashlib.sha256(self.rubric.encode("utf-8")).hexdigest()


def default_urllib_transport(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: float,
) -> HTTPResponse:
    """Send a JSON POST request using Python stdlib urllib.request."""
    encoded = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=encoded, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return HTTPResponse(status_code=resp.status, body=body)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace") if exc.fp is not None else ""
        return HTTPResponse(status_code=exc.code, body=body)


def build_judge_prompt(case: DatasetCase, rubric: str | None = None) -> str:
    """Construct the user prompt sent to the LLM judge for a single dataset case."""
    sections: list[str] = [
        f"## Input\n{case.input}",
        f"## Agent Output\n{case.output}",
    ]

    if case.tool_calls:
        tools_json = json.dumps(
            [tc.model_dump(mode="json") for tc in case.tool_calls],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        sections.append(f"## Tool Calls\n{tools_json}")

    if case.expected is not None:
        sections.append(f"## Expected Reference\n{case.expected}")

    if rubric is not None:
        sections.append(f"## Evaluation Rubric\n{rubric}")

    if case.expected is not None and rubric is not None:
        task = (
            "Evaluate the Agent Output against the Evaluation Rubric using the "
            "Expected Reference as ground truth. Return ONLY the JSON verdict object."
        )
    elif rubric is not None:
        task = (
            "Evaluate the Agent Output strictly against the Evaluation Rubric and Input "
            "(no Expected Reference is provided). Return ONLY the JSON verdict object."
        )
    else:
        task = (
            "Evaluate whether the Agent Output semantically matches the Expected Reference "
            "for the given Input. Return ONLY the JSON verdict object."
        )
    sections.append(task)
    return "\n\n".join(sections)


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    stripped = raw_text.strip()
    if stripped:
        try:
            direct = json.loads(stripped)
        except json.JSONDecodeError:
            direct = None
        if isinstance(direct, dict):
            return direct

    for match in _FENCED_BLOCK_RE.finditer(raw_text):
        candidate = match.group(1).strip()
        if not candidate:
            continue
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed

    decoder = json.JSONDecoder()
    for idx, ch in enumerate(raw_text):
        if ch != "{":
            continue
        try:
            parsed, _ = decoder.raw_decode(raw_text, idx)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed

    raise JudgeParseError("Judge response did not contain a valid JSON object")


def parse_judge_response(
    raw_text: str,
    *,
    pass_threshold: float = 0.7,
) -> ParsedJudgeVerdict:
    """Extract and validate a judge score, reason, and optional criteria from raw text."""
    obj = _extract_json_object(raw_text)

    score: float
    if "score" in obj and obj["score"] is not None:
        raw_score = obj["score"]
        if isinstance(raw_score, bool) or not isinstance(raw_score, int | float):
            raise JudgeParseError(
                f"Judge 'score' must be a number in [0.0, 1.0], got {type(raw_score).__name__}"
            )
        score = float(raw_score)
        if not math.isfinite(score) or not (0.0 <= score <= 1.0):
            raise JudgeParseError(f"Judge 'score' must be between 0.0 and 1.0 (got {score})")
    elif isinstance(obj.get("verdict"), str):
        verdict_val = obj["verdict"].strip().lower()
        if verdict_val == "pass":
            score = 1.0
        elif verdict_val == "fail":
            score = 0.0
        else:
            raise JudgeParseError(
                f"Judge 'verdict' must be 'pass' or 'fail' when 'score' is omitted "
                f"(got {obj['verdict']!r})"
            )
    else:
        raise JudgeParseError("Judge JSON must contain a numeric 'score' in [0.0, 1.0]")

    raw_reason = obj.get("reason")
    if isinstance(raw_reason, str) and raw_reason.strip():
        reason = raw_reason.strip()
    else:
        reason = f"Judge score {score:.2f} (threshold {pass_threshold:.2f})"

    raw_criteria = obj.get("criteria")
    criteria = raw_criteria if isinstance(raw_criteria, dict) else None
    return ParsedJudgeVerdict(score=score, reason=reason, criteria=criteria)


def _is_plain_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _openai_endpoint(base_url: str) -> str:
    stripped = base_url.rstrip("/")
    if stripped.endswith("/chat/completions"):
        return stripped
    return f"{stripped}/chat/completions"


def _anthropic_endpoint(base_url: str) -> str:
    stripped = base_url.rstrip("/")
    if stripped.endswith("/v1/messages"):
        return stripped
    if stripped.endswith("/v1"):
        return f"{stripped}/messages"
    return f"{stripped}/v1/messages"


def _extract_openai_text_and_usage(body: str) -> tuple[str, dict[str, int] | None]:
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise JudgeParseError(f"Invalid JSON in OpenAI response: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise JudgeParseError("OpenAI response envelope must be a JSON object")

    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise JudgeParseError("OpenAI response missing 'choices[0]'")

    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise JudgeParseError("OpenAI response missing 'choices[0].message'")

    content = message.get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts = [
            part["text"]
            for part in content
            if isinstance(part, dict)
            and part.get("type") == "text"
            and isinstance(part.get("text"), str)
        ]
        if not parts:
            raise JudgeParseError("OpenAI message content list contained no text parts")
        text = "".join(parts)
    else:
        raise JudgeParseError("OpenAI response missing text in 'choices[0].message.content'")

    usage: dict[str, int] | None = None
    raw_usage = data.get("usage")
    if (
        isinstance(raw_usage, dict)
        and _is_plain_int(raw_usage.get("prompt_tokens"))
        and _is_plain_int(raw_usage.get("completion_tokens"))
    ):
        usage = {
            "prompt_tokens": raw_usage["prompt_tokens"],
            "completion_tokens": raw_usage["completion_tokens"],
        }
    return text, usage


def _extract_anthropic_text_and_usage(body: str) -> tuple[str, dict[str, int] | None]:
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise JudgeParseError(f"Invalid JSON in Anthropic response: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise JudgeParseError("Anthropic response envelope must be a JSON object")

    blocks = data.get("content")
    if not isinstance(blocks, list):
        raise JudgeParseError("Anthropic response missing 'content' list")

    parts = [
        block["text"]
        for block in blocks
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    ]
    if not parts:
        raise JudgeParseError("Anthropic response contained no text content blocks")
    text = "".join(parts)

    usage: dict[str, int] | None = None
    raw_usage = data.get("usage")
    if (
        isinstance(raw_usage, dict)
        and _is_plain_int(raw_usage.get("input_tokens"))
        and _is_plain_int(raw_usage.get("output_tokens"))
    ):
        usage = {
            "prompt_tokens": raw_usage["input_tokens"],
            "completion_tokens": raw_usage["output_tokens"],
        }
    return text, usage


def _truncate_safe_body(body: str, secret: str | None) -> str:
    redacted = redact_secret(body, secret)
    cleaned = " ".join(redacted.split())
    if len(cleaned) <= MAX_ERROR_BODY_LEN:
        return cleaned
    return cleaned[: MAX_ERROR_BODY_LEN - 3] + "..."


class LLMJudgeScorer:
    """Scorer Protocol implementation backed by an OpenAI-compatible or Anthropic LLM judge."""

    name: str = "llm_judge"

    def __init__(
        self,
        config: LLMJudgeConfig,
        *,
        transport: HTTPTransport | None = None,
        sleep: SleepFn | None = None,
    ) -> None:
        self.config = config
        self._transport: HTTPTransport = (
            transport if transport is not None else default_urllib_transport
        )
        self._sleep: SleepFn = sleep if sleep is not None else time.sleep
        self._base_url = config.resolved_base_url
        self._base_url_host = sanitize_base_url(self._base_url)
        self._rubric_sha256 = config.rubric_sha256

        env_name = config.resolved_api_key_env
        raw_key = os.environ.get(env_name)
        api_key = raw_key.strip() if raw_key and raw_key.strip() else None
        if api_key is None and not is_localhost_url(self._base_url):
            raise LLMJudgeConfigError(
                f"Environment variable '{env_name}' is not set or empty for llm_judge "
                f"provider '{config.provider}' ({self._base_url_host}). "
                f"Set {env_name} or use a localhost --judge-base-url."
            )
        self._api_key: str | None = api_key

    def _base_metadata(self) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "provider": self.config.provider,
            "model": self.config.model,
            "base_url_host": self._base_url_host,
            "pass_threshold": self.config.pass_threshold,
        }
        if self._rubric_sha256 is not None:
            meta["rubric_sha256"] = self._rubric_sha256
        return meta

    def _build_request(self, user_prompt: str) -> tuple[str, dict[str, str], dict[str, Any]]:
        if self.config.provider == "openai":
            url = _openai_endpoint(self._base_url)
            headers: dict[str, str] = {
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
            if self._api_key is not None:
                headers["Authorization"] = f"Bearer {self._api_key}"
            payload: dict[str, Any] = {
                "model": self.config.model,
                "temperature": self.config.temperature,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
            }
            return url, headers, payload

        url = _anthropic_endpoint(self._base_url)
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "anthropic-version": ANTHROPIC_API_VERSION,
        }
        if self._api_key is not None:
            headers["x-api-key"] = self._api_key
        payload = {
            "model": self.config.model,
            "max_tokens": ANTHROPIC_MAX_TOKENS,
            "temperature": self.config.temperature,
            "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        return url, headers, payload

    def score(self, case: DatasetCase) -> CaseScore:
        meta = self._base_metadata()
        if case.expected is None and self.config.rubric is None:
            return CaseScore(
                case_id=case.id,
                scorer=self.name,
                status="unscored",
                score=None,
                reason="No expected value or rubric provided",
                metadata=meta,
            )

        user_prompt = build_judge_prompt(case, self.config.rubric)
        url, headers, payload = self._build_request(user_prompt)

        started = time.monotonic()
        response: HTTPResponse | None = None

        for attempt in range(self.config.max_retries + 1):
            try:
                resp = self._transport(url, headers, payload, self.config.timeout)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt < self.config.max_retries:
                    self._sleep(self.config.retry_backoff_seconds * (2**attempt))
                    continue
                meta["latency_ms"] = int((time.monotonic() - started) * 1000)
                safe_msg = redact_secret(str(exc), self._api_key)
                return CaseScore(
                    case_id=case.id,
                    scorer=self.name,
                    status="error",
                    score=None,
                    reason=f"Transport error calling {self.config.provider}: {safe_msg}",
                    metadata=meta,
                )

            if 200 <= resp.status_code < 300:
                response = resp
                break

            if resp.status_code in RETRYABLE_HTTP_STATUSES and attempt < self.config.max_retries:
                self._sleep(self.config.retry_backoff_seconds * (2**attempt))
                continue

            meta["latency_ms"] = int((time.monotonic() - started) * 1000)
            snippet = _truncate_safe_body(resp.body, self._api_key)
            detail = f": {snippet}" if snippet else ""
            return CaseScore(
                case_id=case.id,
                scorer=self.name,
                status="error",
                score=None,
                reason=f"HTTP {resp.status_code} from {self.config.provider}{detail}",
                metadata=meta,
            )

        meta["latency_ms"] = int((time.monotonic() - started) * 1000)
        assert response is not None

        try:
            if self.config.provider == "openai":
                raw_text, usage = _extract_openai_text_and_usage(response.body)
            else:
                raw_text, usage = _extract_anthropic_text_and_usage(response.body)
            parsed = parse_judge_response(raw_text, pass_threshold=self.config.pass_threshold)
        except JudgeParseError as exc:
            safe_err = redact_secret(str(exc), self._api_key)
            return CaseScore(
                case_id=case.id,
                scorer=self.name,
                status="error",
                score=None,
                reason=f"Judge parse error: {safe_err}",
                metadata=meta,
            )

        if usage is not None:
            meta["usage"] = usage
        if parsed.criteria is not None:
            meta["criteria"] = parsed.criteria

        status: Literal["pass", "fail"] = (
            "pass" if parsed.score >= self.config.pass_threshold else "fail"
        )
        return CaseScore(
            case_id=case.id,
            scorer=self.name,
            status=status,
            score=parsed.score,
            reason=redact_secret(parsed.reason, self._api_key),
            metadata=meta,
        )
