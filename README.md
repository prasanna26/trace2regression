# trace2regression

`trace2regression` (CLI alias: `t2r`) converts agent execution traces into a versioned evaluation dataset. It scores each case with deterministic checks or an LLM judge, then gates releases in CI with exit codes.

![trace2regression architecture — from raw agent traces to CI release gates](docs/assets/architecture.png)

## Walkthrough Video

![trace2regression graphical product presentation](docs/assets/demo.gif)

Full HD video (1280×720, 30 fps): [`docs/assets/trace2regression-demo.mp4`](docs/assets/trace2regression-demo.mp4).
To regenerate the image and video locally, run:

```bash
uv run --no-project --with pillow --with imageio --with imageio-ffmpeg scripts/render_media.py
```

---

## What It Does

Agent teams log production runs, then edit prompts or tools without checking those past runs. Inspired by **Trace2Eval** ([arXiv:2611.06506](https://arxiv.org/abs/2611.06506)), `trace2regression` turns real execution traces into repeatable regression tests for any enterprise agent (support triage, helpdesk, operations routing, document QA).

The CLI has three commands:

1. **`build`** — Validates a JSONL trace file, removes duplicate inputs, assigns a deterministic `train`/`dev` split, and writes `cases.jsonl` and `manifest.json`.
2. **`run`** — Runs one or more scorers (`exact`, `contains`, `regex`, `llm_judge`) against `cases.jsonl`, writes `report.json` and `report.md`, and enforces `--min-pass-rate`.
3. **`report`** — Renders `report.md` from an existing `report.json` or re-evaluates `--min-pass-rate` without running scorers again.

```mermaid
flowchart LR
    T["Raw Agent Traces<br/>(traces.jsonl)"] --> B["1. t2r build<br/>Validate (Pydantic v2)<br/>NFKC Dedup · Seeded Split<br/>SHA-256 Manifest"]
    B -->|Malformed line / dup ID| E2["Exit 2<br/>1-based line errors<br/>(output untouched)"]
    B --> D["Versioned Dataset<br/>cases.jsonl + manifest.json"]
    D --> R["2. t2r run<br/>Pluggable Scorer Protocol"]

    subgraph Scorers["Scoring Tracks"]
        direction TB
        S1["Deterministic (Offline)<br/>exact · contains · regex"]
        S2["LLM-as-a-Judge (Stdlib HTTP)<br/>OpenAI · Anthropic · Ollama<br/>+ --judge-rubric"]
    end

    R --> S1
    R --> S2
    S1 --> A["3. Artifacts<br/>report.json (lossless)<br/>report.md (per-case PR table)"]
    S2 --> A
    A --> G{"--min-pass-rate<br/>Release Gate"}
    G -->|"All scorers >= threshold"| P["Exit 0<br/>PASS · Ready to Ship"]
    G -->|"Any scorer < threshold<br/>or 0 scored cases"| F["Exit 1<br/>FAIL · Merge Blocked"]
    A -. "Re-render / re-gate later" .-> REP["t2r report report.json"]
```

---

## Input Traces: How to Generate `traces.jsonl`

`trace2regression` does not depend on any agent framework. Your application or log pipeline produces a **JSON Lines (`.jsonl`)** file: one JSON object per line, UTF-8 encoded.

### Required Format

Only three fields are required: `id`, `input`, and `output`. Four fields are optional: `expected`, `label`, `tool_calls`, and `metadata`.

**Minimum valid trace (1 line in `traces.jsonl`):**

```json
{"id": "ticket-001", "input": "Reset my SSO password.", "output": "ACCESS_SSO"}
```

**Full trace with ground truth, tool calls, label, and metadata:**

```json
{"id": "ticket-008", "input": "Unknown API token activity detected; revoke keys.", "output": "GENERAL_HOWTO", "expected": "SECURITY_AUDIT", "label": "regression", "tool_calls": [{"name": "classify_ticket", "args": {"priority": "high"}, "result": {"queue": "GENERAL_HOWTO"}}], "metadata": {"agent_version": "1.3.0", "channel": "email", "latency_ms": 420}}
```

Validation rules enforced by `build`:
- **Strict keys (`extra="forbid"`):** Only the 7 fields listed above are allowed at the top level. Put custom application fields inside `metadata`.
- **Unique `id`:** Each trace must have a unique, non-blank `id` with no leading or trailing spaces. Duplicate IDs fail `build` with exit code `2`.
- **Non-blank `input`:** `input` must contain non-whitespace text. `output` may be an empty string (`""`).
- **Atomic failure:** If any line has invalid JSON or fails schema validation, `build` prints every failing 1-based line number to stderr, exits `2`, and writes nothing to the output directory.

### How Teams Generate `traces.jsonl`

Use whichever path fits your stack:

1. **Log directly from your agent code (simplest).** Append one JSON line per completed run:

```python
import json
from pathlib import Path


def record_trace(
    trace_file: Path,
    *,
    trace_id: str,
    user_input: str,
    agent_output: str,
    tool_calls: list[dict] | None = None,
    metadata: dict | None = None,
    expected: str | None = None,
    label: str | None = None,
) -> None:
    record = {
        "id": trace_id,
        "input": user_input,
        "output": agent_output,
        "tool_calls": tool_calls or [],
        "metadata": metadata or {},
    }
    if expected is not None:
        record["expected"] = expected
    if label is not None:
        record["label"] = label

    with trace_file.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
```

2. **Export from existing telemetry.** Run a small script to map rows from your database, OpenTelemetry collector, Langfuse, LangSmith, or Datadog logs into the 7-field JSONL shape above.
3. **Add `expected` only where you have ground truth.**
   - Leave `expected` out for raw production logs. Deterministic scorers mark those cases `unscored` rather than `fail`.
   - When an engineer finds a bad production run (such as a misrouted ticket), copy that trace into your regression file and set `expected` to the correct target output. That trace now gates future releases.

---

## Quickstart (3 Commands)

Requirements: Python `>=3.11` and [`uv`](https://docs.astral.sh/uv/). Installing creates both `trace2regression` and the short alias `t2r`.

```bash
uv sync
```

The repository includes [`examples/support_triage_traces.jsonl`](examples/support_triage_traces.jsonl) with 20 synthetic support-triage traces:
- 2 normalized-input duplicates (removed by `build`)
- 2 unlabeled traces with no `expected` value (reported as `unscored`)
- 2 verbose answers that include the right queue name (fail `exact`, pass `contains` and `regex`)
- 3 misrouted tickets (fail all deterministic scorers)

### 1. Build the dataset

```bash
uv run trace2regression build examples/support_triage_traces.jsonl -o dataset/
```

```text
Built dataset: dataset
  Records read:       20
  Duplicates removed: 2
  Cases written:      18 (train: 15, dev: 3)
  Manifest hash:      b559a7c12e7e9d1dd0af4de4a8e55a6803c212f0ec9ecdca670f8400da39e120
```

Running `build` again on unchanged input produces byte-identical `cases.jsonl` and the same `manifest_hash`.

### 2. Run scorers and check the release gate

```bash
uv run trace2regression run dataset/ --scorers exact,contains,regex --min-pass-rate 0.9
```

```text
Evaluated dataset: dataset (split: all, cases: 18)
  exact:    68.8% (11/16 passed, 2 unscored)
  contains: 81.2% (13/16 passed, 2 unscored)
  regex:    81.2% (13/16 passed, 2 unscored)
Gate: FAIL — Gate failed (min_pass_rate=90.0%): exact=68.8% (11/16), contains=81.2% (13/16), regex=81.2% (13/16)
Reports written:
  dataset/report.json
  dataset/report.md
```

This command exits with code **`1`** because all three scorers fell below `90.0%`. Both `report.json` and `report.md` are still written so CI can attach them to the pull request.

### 3. Print the Markdown report

```bash
uv run trace2regression report dataset/report.json
```

```markdown
# trace2regression Evaluation Report

- **Gate:** ❌ FAIL — Gate failed (min_pass_rate=90.0%): exact=68.8% (11/16), contains=81.2% (13/16), regex=81.2% (13/16)
- **Dataset:** `dataset` (split: `all`, cases: 18, manifest: `b559a7c12e7e`)
- **Generated:** `2026-12-29T20:05:48Z`

## Scorer Summary

| Scorer | Pass Rate | Passed | Failed | Errored | Unscored | Scored |
|---|---:|---:|---:|---:|---:|---:|
| `exact` | 68.8% | 11 | 5 | 0 | 2 | 16 |
| `contains` | 81.2% | 13 | 3 | 0 | 2 | 16 |
| `regex` | 81.2% | 13 | 3 | 0 | 2 | 16 |

> Note: Unscored cases (missing `expected`) are excluded from pass-rate denominators and never counted as failures.

## Failing Cases (showing 5 of 5)

| Case ID | Split | Failed Scorers | Input | Expected | Actual | Reasons |
|---|---|---|---|---|---|---|
| `triage-004` | `dev` | `exact` | Our card was billed twice for the annual workspace renewal; please refund the duplicate charge. | `BILLING_REFUND` | `Routed to BILLING_REFUND after verifying duplicate renewal charge.` | Output does not match expected exactly |
| `triage-008` | `train` | `exact`, `contains`, `regex` | We detected unrecognized API token activity from an unknown IP range and need immediate token revocation and audit logs. | `SECURITY_AUDIT` | `GENERAL_HOWTO` | exact: Output does not match expected exactly; contains: Output does not contain expected substring; regex: Output does not match expected regex |
| `triage-011` | `train` | `exact` | An employee lost their hardware security key and is locked out of MFA recovery. | `ACCESS_MFA` | `Assigned ticket to ACCESS_MFA for hardware key recovery.` | Output does not match expected exactly |
| `triage-014` | `train` | `exact`, `contains`, `regex` | All EU workspaces have been completely unreachable with 502 gateway errors for the last 35 minutes. | `INCIDENT_OUTAGE` | `INTEGRATION_WEBHOOK` | exact: Output does not match expected exactly; contains: Output does not contain expected substring; regex: Output does not match expected regex |
| `triage-016` | `train` | `exact`, `contains`, `regex` | Please permanently delete our workspace and purge all personal user data under GDPR Article 17. | `ACCOUNT_DELETION` | `BILLING_SEATS` | exact: Output does not match expected exactly; contains: Output does not contain expected substring; regex: Output does not match expected regex |
```

This command exits with code **`0`**. Pass `--min-pass-rate 0.9` to `report` to enforce the gate in a later CI job without running scorers again.

---

## Scorers: How Each Scorer Works

Every scorer returns a `CaseScore` with one of four statuses: `pass`, `fail`, `unscored`, or `error`.

Pass rate for each scorer is:

```text
pass_rate = passed / (passed + failed + errored)
```

- `unscored` cases are excluded from the denominator. They never count as failures.
- `error` cases stay in the denominator (they count as not passed) and appear in the failing-cases table with an `(error)` label.
- When `--min-pass-rate` is set, **every** enabled scorer must have at least 1 scored case and `pass_rate >= min_pass_rate`.

### Scorer Comparison

| Scorer | Network | Requires `expected` | How It Grades | Best For |
|---|---|---|---|---|
| `exact` | No | Yes | `case.output == case.expected` | Classification queues, enums, structured JSON keys |
| `contains` | No | Yes | `case.expected in case.output` | Verbose replies that must contain a token, queue, or ID |
| `regex` | No | Yes | `re.search(case.expected, case.output)` | Pattern formats, ticket IDs, alternation (`A\|B`) |
| `llm_judge` | Yes (or local Ollama) | Only if no `--judge-rubric` | LLM grades on `0.0–1.0`; passes if `score >= threshold` | Free-text answers, tool-use audits, rubric checks |

### 1. `exact`

Checks strict string equality (`case.output == case.expected`). Matching is case-sensitive and preserves whitespace.

- `expected: "BILLING_REFUND"`, `output: "BILLING_REFUND"` → `pass` (`score: 1.0`)
- `expected: "BILLING_REFUND"`, `output: "Routed to BILLING_REFUND."` → `fail` (`score: 0.0`)
- `expected: null` → `unscored` (`score: null`)

Use `exact` when downstream code parses the agent output directly and extra words are a bug.

### 2. `contains`

Checks substring presence (`case.expected in case.output`). Matching is case-sensitive.

- `expected: "BILLING_REFUND"`, `output: "Routed to BILLING_REFUND after verifying charge."` → `pass` (`score: 1.0`)
- `expected: "SECURITY_AUDIT"`, `output: "GENERAL_HOWTO"` → `fail` (`score: 0.0`)
- `expected: null` → `unscored` (`score: null`)

Use `contains` when your agent writes natural sentences around a required keyword, entity, or queue name.

### 3. `regex`

Treats `case.expected` as a Python regular expression and runs `re.search(case.expected, case.output)`.

- `expected: "TICKET-[0-9]{4}"`, `output: "Opened TICKET-4821 for ops."` → `pass` (`score: 1.0`)
- `expected: "^(SECURITY_AUDIT|INCIDENT_OUTAGE)$"`, `output: "GENERAL_HOWTO"` → `fail` (`score: 0.0`)
- `expected: "[unclosed"`, `output: "anything"` → `error` (`Invalid regex pattern`, run continues)
- `expected: null` → `unscored` (`score: null`)

Use `regex` when valid outputs follow a known pattern or allow a fixed set of alternatives. Note that `expected` strings with literal `[` or `(` characters are parsed as regex syntax by this scorer.

### 4. `llm_judge`

Evaluates each case with a language model over Python stdlib HTTP (`urllib.request`). No third-party SDK is installed.

For each case, `llm_judge` executes five steps:

1. **Check preconditions.** If `case.expected` is `None` and `--judge-rubric` is not set, it returns `unscored` immediately and makes no network call. If `--judge-rubric` is set, it grades the case even without `expected`.
2. **Build the prompt.** It sends `input`, `output`, `tool_calls` (when present), `expected` (when present), and your rubric text (when provided) to the model, asking for JSON: `{"score": <0.0..1.0>, "reason": "<1-2 sentences>", "criteria": {...}}`.
3. **Call the provider.** It sends a POST request to an OpenAI-compatible `/chat/completions` endpoint (OpenAI, Ollama, vLLM, OpenRouter, LiteLLM, Gemini OpenAI-compat) or Anthropic `/v1/messages`. Transient HTTP `429`/`502`/`503`/`504` responses and timeouts retry up to 2 times with backoff.
4. **Parse and threshold deterministically.** It extracts the JSON object (stripping Markdown fences if present), validates `score` is a finite number in `[0.0, 1.0]`, and sets `status = "pass"` if `score >= --judge-pass-threshold` (default `0.7`), else `status = "fail"`.
5. **Isolate errors and redact secrets.** HTTP errors, timeouts, or unparseable model outputs return `status = "error"` so one bad call never aborts the suite. API keys are read only from environment variables, redacted from all error text, and never written to `report.json` or `report.md`.

---

## Examples

### 1. Deterministic + OpenAI LLM Judge

```bash
export OPENAI_API_KEY="sk-..."

uv run t2r run dataset/ \
  --scorers exact,contains,llm_judge \
  --judge-provider openai \
  --judge-model gpt-4o-mini \
  --judge-rubric examples/support_triage_rubric.md \
  --judge-pass-threshold 0.7 \
  --min-pass-rate 0.9
```

With [`examples/support_triage_rubric.md`](examples/support_triage_rubric.md):
- Verbose answers like `triage-004` fail `exact` but pass `llm_judge`.
- Misrouted security or outage tickets (`triage-008`, `triage-014`, `triage-016`) fail both deterministic scorers and `llm_judge`.
- Unlabeled cases (`triage-019`, `triage-020`) are graded against the rubric because `--judge-rubric` is set.

### 2. Anthropic Claude LLM Judge

```bash
export ANTHROPIC_API_KEY="sk-ant-..."

uv run t2r run dataset/ \
  --scorers llm_judge \
  --judge-provider anthropic \
  --judge-model claude-3-5-haiku-latest \
  --judge-rubric examples/support_triage_rubric.md \
  --min-pass-rate 0.85
```

### 3. Local Ollama LLM Judge (No API Key)

Loopback URLs (`localhost`, `127.0.0.1`, `::1`) do not require an API key:

```bash
uv run t2r run dataset/ \
  --scorers exact,llm_judge \
  --judge-provider openai \
  --judge-base-url http://localhost:11434/v1 \
  --judge-model llama3.1:8b \
  --judge-rubric examples/support_triage_rubric.md \
  --judge-pass-threshold 0.75
```

For other OpenAI-compatible hosts (vLLM, LiteLLM, OpenRouter, Gemini), set `--judge-base-url` and `--judge-api-key-env` (for example, `--judge-api-key-env GEMINI_API_KEY`).

### 4. Custom Python Scorer

Implement the two-member `Scorer` `Protocol` (`name` and `score(case) -> CaseScore`):

```python
from pathlib import Path

from trace2regression.report import run_eval, write_report_artifacts
from trace2regression.schema import CaseScore, DatasetCase
from trace2regression.scorers import ExactScorer


class RequiredToolScorer:
    """Check that the agent called a required tool."""

    name = "required_tool"

    def score(self, case: DatasetCase) -> CaseScore:
        required = case.metadata.get("required_tool")
        if not required:
            return CaseScore(case_id=case.id, scorer=self.name, status="unscored")
        called = {tc.name for tc in case.tool_calls}
        passed = required in called
        return CaseScore(
            case_id=case.id,
            scorer=self.name,
            status="pass" if passed else "fail",
            score=1.0 if passed else 0.0,
            reason=f"Tool '{required}' {'called' if passed else 'missing'}",
        )


report = run_eval(
    Path("dataset"),
    scorers=[ExactScorer(), RequiredToolScorer()],
    min_pass_rate=0.9,
)
write_report_artifacts(report, Path("dataset"))
```

### 5. GitHub Actions CI Gate

```yaml
- name: Run trace regression gate
  run: |
    uv run t2r build examples/support_triage_traces.jsonl -o dataset/
    uv run t2r run dataset/ --scorers exact,contains,regex --min-pass-rate 0.9
```

---

## Exit Codes

| Code | Meaning |
|---|---|
| `0` | Command succeeded. If a gate was set, all scorers passed it. |
| `1` | Release gate failed (`pass_rate < min_pass_rate`, or a scorer had `0` scored cases). |
| `2` | Invalid arguments, missing file, malformed JSONL, schema error, duplicate `id`, unknown scorer, or missing judge model / cloud API key. |

---

## Artifact Schemas (`schema_version = "1.0"`)

All persisted artifacts use Pydantic v2 models with `extra="forbid"`.

### Input Trace (`traces.jsonl` → `TraceRecord`)

| Field | Type | Required | Description |
|---|---|---|---|
| `id` | `str` | Yes | Unique primary key. Non-empty, no leading or trailing spaces. |
| `input` | `str` | Yes | Non-blank user prompt or ticket text. Normalized (`NFKC`, single spaces, `casefold`) for deduplication, stored verbatim. |
| `output` | `str` | Yes | Agent response text. Empty string `""` is valid. |
| `expected` | `str \| null` | No | Target answer or regex pattern. Omit or set `null` for unlabeled runs. |
| `label` | `str \| null` | No | Optional human tag (for example, `"good"`, `"verbose"`, `"regression"`). Preserved verbatim. |
| `tool_calls` | `list[ToolCall]` | No | Optional list of `{name, args, result, error}` tool calls. Passed to `llm_judge`. |
| `metadata` | `dict[str, Any]` | No | Arbitrary key-value context (`agent_version`, `channel`, `latency_ms`). |

### Curated Case (`dataset/cases.jsonl` → `DatasetCase`)

Contains all fields of `TraceRecord` verbatim (sorted ascending by `id`, compact JSON) plus:

| Field | Type | Description |
|---|---|---|
| `split` | `"train" \| "dev"` | Deterministic split from the top 53 bits of `SHA-256(f"{seed}:{id}")`. |

### Dataset Manifest (`dataset/manifest.json` → `Manifest`)

| Field | Type | In `manifest_hash` | Description |
|---|---|---|---|
| `schema_version` | `"1.0"` | Yes | Artifact contract version. |
| `source_file` | `str` | No | Input filename only (no local directory paths). |
| `source_sha256` | `str` | Yes | SHA-256 hex digest of raw input bytes. |
| `cases_sha256` | `str` | Yes | SHA-256 hex digest of `cases.jsonl` bytes. |
| `total_input_records` | `int` | Yes | Count of validated input lines. |
| `case_count` | `int` | Yes | Count of unique cases written to `cases.jsonl`. |
| `duplicates_removed` | `int` | Yes | Count of normalized-input duplicates dropped (first occurrence kept). |
| `dropped_duplicate_ids` | `list[str]` | Yes | Sorted IDs of dropped duplicates. |
| `split_seed` | `int` | Yes | Seed from `--seed` (default `42`). |
| `train_ratio` | `float` | Yes | Ratio from `--train-ratio` (default `0.8`). |
| `split_counts` | `{"train": int, "dev": int}` | Yes | Case count per split. |
| `created_at` | `str` | No | ISO-8601 UTC timestamp (`--created-at` > `SOURCE_DATE_EPOCH` > system clock). |
| `manifest_hash` | `str` | No | SHA-256 hex digest of the canonical deterministic fields marked `Yes` above. |

---

## Engineering Decisions

- **Deterministic checks by default, optional LLM judge without extra dependencies:** `exact`, `contains`, and `regex` run offline with zero API keys. `llm_judge` uses Python stdlib `urllib.request`, keeping runtime dependencies limited to `typer` and `pydantic`.
- **Numeric threshold over prose verdicts:** `llm_judge` computes `pass`/`fail` from `score >= --judge-pass-threshold` rather than relying on free-form model wording.
- **Secret isolation:** API keys are never accepted on the command line (avoiding shell history and process-list exposure). `base_url` is reduced to `host[:port]` in `report.json`, and secrets are scrubbed from every error string.
- **`unscored` is not `fail`, and `0` scored cases fails an active gate:** Production trace exports often contain unlabeled runs. Excluding `unscored` rows prevents false failures; failing an active gate on `0` scored cases prevents an empty suite from passing CI.
- **Content-addressed `manifest_hash`:** Excluding `created_at` and `source_file` from `manifest_hash` guarantees the same input traces always yield the same dataset hash. Pass `--created-at` or set `SOURCE_DATE_EPOCH` for byte-identical `manifest.json` files too.
- **Scope relative to Trace2Eval ([arXiv:2611.06506](https://arxiv.org/abs/2611.06506)):** Trace2Eval focuses on rebuilding coding-agent sandboxes from traces. Enterprise agents usually call APIs and return text or routing decisions rather than code patches, so `trace2regression` uses a generic JSONL trace contract, deterministic gates, and Markdown rubrics.

---

## Development

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest -v
```

---

## Roadmap

- [x] **v0.1** — Dataset curation (`build`), deterministic scorers (`exact`, `contains`, `regex`), per-case Markdown reports (`report`), `t2r` alias, CI gate exit codes.
- [x] **v0.2** — Stdlib LLM-as-a-judge (`llm_judge`) for OpenAI-compatible, Anthropic, and local Ollama endpoints with Markdown rubrics.
- [ ] **Trace ingest adapters** — Converters from LangGraph, OpenTelemetry spans, and common trace stores into `traces.jsonl`.
- [ ] **Run-to-run regression diff** — Compare two `report.json` files to list newly broken and newly fixed cases.
- [ ] **Concurrent LLM judging** — Opt-in `--max-workers` flag for large suites.
- [ ] **PyPI release** — Tagged publishing workflow for `pip install trace2regression` and `uvx trace2regression`.
