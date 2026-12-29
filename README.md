# trace2regression

Turn production enterprise agent JSONL traces into versioned, content-hashed eval datasets and CI release gates — with deterministic scorers **and** pluggable rubric-driven LLM-as-a-judge evaluation, zero eval SaaS, and zero extra runtime dependencies.

![trace2regression architecture — from raw agent traces to CI release gates](docs/assets/architecture.png)

## Product Walkthrough

![trace2regression graphical product presentation](docs/assets/demo.gif)

> **Full HD Video (1280×720 · 30fps):** [Watch or download `docs/assets/trace2regression-demo.mp4`](docs/assets/trace2regression-demo.mp4) · Reproduce media assets locally with `uv run --no-project --with pillow --with imageio --with imageio-ffmpeg scripts/render_media.py`.

---

## Why

Teams shipping everyday enterprise agents (support triage, IT helpdesk, ops routing, document QA) already log JSONL traces — yet those traces rot in storage while prompt edits or tool changes silently regress production behavior. Inspired by **Trace2Eval** ([arXiv:2611.06506](https://arxiv.org/abs/2611.06506)), `trace2regression` (CLI alias `t2r`) closes the **trace → dataset → release gate** loop locally and in CI using boring, deterministic Python:

1. **`build`** — Validates every JSONL line (collecting all 1-based line errors atomically), deduplicates on normalized `input`, assigns a seeded deterministic `train`/`dev` split, and writes `cases.jsonl` + content-hashed `manifest.json`.
2. **`run`** — Evaluates deterministic scorers (`exact`, `contains`, `regex`) and/or a rubric-guided **`llm_judge`** scorer (OpenAI-compatible, Anthropic, or local Ollama via Python stdlib HTTP) through a single `Scorer` `Protocol`, treats missing `expected` as **unscored** (never failed), writes `report.json` + PR-comment-ready `report.md`, and exits `1` when `--min-pass-rate` fails.
3. **`report`** — Re-renders `report.md` or enforces a different `--min-pass-rate` directly from a saved `report.json` without re-running scorers.

---

## How It Works (Flow Diagram)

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

## Quickstart (3 Commands)

Requires Python `>=3.11` and [`uv`](https://docs.astral.sh/uv/). `t2r` is installed as a shorthand alias for `trace2regression`.

```bash
uv sync
```

The bundled [`examples/support_triage_traces.jsonl`](examples/support_triage_traces.jsonl) contains 20 synthetic support-triage traces (including 2 normalized-input duplicates, 2 unlabeled traces without `expected`, 2 verbose outputs that fail `exact` only, and 3 misrouted tickets that fail all scorers).

### 1. Build a deterministic dataset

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

Re-running `build` on the same file always produces byte-identical `cases.jsonl` and the exact same `manifest_hash`.

### 2. Run deterministic scorers with a release gate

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

Exit code: **`1`** (gate failed; `report.json` and `report.md` are still written so CI can upload or comment them on the PR).

### 3. Render the PR-ready Markdown report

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

Exit code: **`0`** (pass `--min-pass-rate 0.9` to `report` to enforce the gate in a separate CI promotion step and exit `1` on failure).

---

## Examples

### 1. LLM-as-a-Judge with OpenAI (Deterministic + Semantic Gate)

Combine fast deterministic checks with semantic rubric judging in one pass. API keys are **never** accepted as CLI flags — they are read exclusively from environment variables and redacted from all error messages and reports.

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
- Verbose but accurate responses like `triage-004` (`"Routed to BILLING_REFUND after verifying duplicate renewal charge."`) fail `exact` yet **pass** `llm_judge` (`score >= 0.85`).
- Dangerous misroutings like `triage-008` (`SECURITY_AUDIT` → `GENERAL_HOWTO`) fail both deterministic checks and `llm_judge`.
- Unlabeled production traces without `expected` (`triage-019`, `triage-020`) stay `unscored` when no rubric is passed, or are evaluated against the rubric when `--judge-rubric` is provided.

### 2. LLM-as-a-Judge with Anthropic Claude

```bash
export ANTHROPIC_API_KEY="sk-ant-..."

uv run t2r run dataset/ \
  --scorers llm_judge \
  --judge-provider anthropic \
  --judge-model claude-3-5-haiku-latest \
  --judge-rubric examples/support_triage_rubric.md \
  --min-pass-rate 0.85
```

### 3. Local LLM-as-a-Judge via Ollama (Zero Cloud Keys, Zero Cost)

Any OpenAI-compatible local server (`localhost`, `127.0.0.1`, or `::1`) runs **keyless** out of the box:

```bash
uv run t2r run dataset/ \
  --scorers exact,llm_judge \
  --judge-provider openai \
  --judge-base-url http://localhost:11434/v1 \
  --judge-model llama3.1:8b \
  --judge-rubric examples/support_triage_rubric.md \
  --judge-pass-threshold 0.75
```

> Works identically with **vLLM**, **LiteLLM**, **OpenRouter**, or **Gemini's OpenAI-compatible endpoint** by setting `--judge-base-url` and `--judge-api-key-env` (e.g., `--judge-api-key-env GEMINI_API_KEY`).

### 4. Custom Python `Scorer` Plugin

Every scorer implements a tiny 2-member `Protocol` (`name: str` and `score(case: DatasetCase) -> CaseScore`):

```python
from pathlib import Path

from trace2regression.report import run_eval, write_report_artifacts
from trace2regression.schema import CaseScore, DatasetCase
from trace2regression.scorers import ExactScorer


class RequiredToolScorer:
    """Verify the agent invoked a required tool before answering."""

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
            reason=f"Tool '{required}' {'invoked' if passed else 'missing'}",
        )


report = run_eval(
    Path("dataset"),
    scorers=[ExactScorer(), RequiredToolScorer()],
    min_pass_rate=0.9,
)
write_report_artifacts(report, Path("dataset"))
```

### 5. GitHub Actions CI Release Gate

```yaml
- name: Gate release on regression dataset
  run: |
    uv run t2r build examples/support_triage_traces.jsonl -o dataset/
    uv run t2r run dataset/ --scorers exact,contains,regex --min-pass-rate 0.9
```

---

## Exit Codes

| Code | Meaning |
|---|---|
| `0` | Command succeeded (and quality gate passed or was not configured) |
| `1` | Quality gate failed (`pass_rate < min_pass_rate` or `0` scored cases for an active gate) |
| `2` | Usage error, missing/corrupt file, schema validation error, duplicate trace `id`, unknown scorer, or missing judge model / cloud API key |

---

## Schemas (`schema_version = "1.0"`)

All persisted contracts use strict Pydantic v2 models (`extra="forbid"`) so typos in top-level keys (e.g., `outputs` or `expect`) fail fast with 1-based line numbers instead of silently dropping data.

### Input Trace (`traces.jsonl` → `TraceRecord`)

| Field | Type | Required | Notes |
|---|---|---|---|
| `id` | `str` | Yes | Primary key; non-empty, no leading/trailing whitespace; duplicate IDs fail `build` with exit `2` |
| `input` | `str` | Yes | Non-blank prompt/ticket text; normalized (`NFKC`, collapsed whitespace, `casefold`) for dedup while preserved verbatim |
| `output` | `str` | Yes | Agent response text (empty string `""` allowed) |
| `expected` | `str \| null` | No | Ground-truth target (or Python regex pattern for `regex` scorer); `null`/omitted → `unscored` (unless `--judge-rubric` is given to `llm_judge`) |
| `label` | `str \| null` | No | Optional human review or triage tag (e.g., `"good"`, `"verbose"`, `"regression"`); preserved verbatim in `cases.jsonl` |
| `tool_calls` | `list[ToolCall]` | No | Optional list of `{name, args, result, error}` tool invocations (included in `llm_judge` prompts) |
| `metadata` | `dict[str, Any]` | No | Arbitrary key-value context (`agent_version`, `channel`, `latency_ms`, etc.) |

### Curated Case (`dataset/cases.jsonl` → `DatasetCase`)

Preserves every field of `TraceRecord` verbatim (sorted ascending by `id`, compact canonical JSON) plus:

| Field | Type | Notes |
|---|---|---|
| `split` | `"train" \| "dev"` | Deterministic assignment from top 53 bits of `SHA-256(f"{seed}:{id}")` |

### Dataset Manifest (`dataset/manifest.json` → `Manifest`)

| Field | Type | Included in `manifest_hash` | Notes |
|---|---|---|---|
| `schema_version` | `"1.0"` | Yes | Artifact contract version |
| `source_file` | `str` | No | Input basename only (no host path leakage) |
| `source_sha256` | `str` | Yes | SHA-256 hex digest of raw input JSONL bytes |
| `cases_sha256` | `str` | Yes | SHA-256 hex digest of written `cases.jsonl` bytes |
| `total_input_records` | `int` | Yes | Total validated records read from input |
| `case_count` | `int` | Yes | Unique cases written to `cases.jsonl` |
| `duplicates_removed` | `int` | Yes | Count of normalized-input duplicates dropped (first occurrence kept) |
| `dropped_duplicate_ids` | `list[str]` | Yes | Sorted IDs of dropped duplicate traces |
| `split_seed` | `int` | Yes | Seed passed to `--seed` (default `42`) |
| `train_ratio` | `float` | Yes | Ratio passed to `--train-ratio` (default `0.8`) |
| `split_counts` | `{"train": int, "dev": int}` | Yes | Case counts per split |
| `created_at` | `str` | No | ISO-8601 UTC (`--created-at` > `SOURCE_DATE_EPOCH` > wall clock) |
| `manifest_hash` | `str` | No | SHA-256 hex digest over the canonical deterministic fields above |

---

## Design Choices

- **Deterministic scorers first, zero-dependency LLM-as-a-judge second:** Deterministic checks (`exact`, `contains`, `regex`) stay 100% offline, instant, and free on every PR. When semantic or rubric evaluation is needed, `llm_judge` uses only Python stdlib `urllib.request` (supporting OpenAI-compatible servers, Anthropic, and keyless local Ollama) so runtime dependencies stay strictly `typer` + `pydantic`.
- **Deterministic thresholding & secret safety for `llm_judge`:** Pass/fail is always computed deterministically from `score >= --judge-pass-threshold` (default `0.7`) rather than trusting inconsistent LLM prose verdicts. API keys are env-var-only (never CLI flags), `base_url` is sanitized to host-only in `report.json`, and secrets are scrubbed from every error reason and report artifact.
- **Why `unscored` ≠ failed (and why `0/0` still fails an active gate):** Real trace exports mix labeled golden examples with unlabeled production traffic. Missing `expected` marks a case `unscored` and removes it from the denominator (`passed / scored_cases`) so unlabeled logs never inflate failure counts (while `--judge-rubric` lets `llm_judge` evaluate unlabeled cases intentionally). If `--min-pass-rate` is configured and a scorer has `0` scored cases, the gate explicitly **fails** so an empty suite can never green-light a release.
- **Content-addressed manifest hashing (excluding `created_at`):** `manifest.json` records `created_at` for auditability, while `manifest_hash` hashes an explicit allowlist of deterministic fields (`MANIFEST_HASH_FIELDS`), excluding `created_at` and `source_file`. Re-running `build` on unchanged traces always yields byte-identical `cases.jsonl` and an identical `manifest_hash` (and setting `--created-at` or `SOURCE_DATE_EPOCH` yields byte-identical `manifest.json` too).
- **Adapting Trace2Eval ([arXiv:2611.06506](https://arxiv.org/abs/2611.06506)) to enterprise agents:** Trace2Eval demonstrated turning real coding-agent traces into continually updated, rubric-calibrated benchmarks. Enterprise agents (support triage, helpdesk, ops routing, doc QA) rarely produce unit-testable code diffs, so `trace2regression` brings the same trace-to-regression-gate discipline to generic JSONL traces with deterministic checks, custom Markdown rubrics, and per-case PR summaries.

---

## Development

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest -v
```

---

## Roadmap

- [x] **v0.1** — Deterministic curation (`build`), `exact`/`contains`/`regex` scorers (`run`), per-case PR Markdown reports (`report`), `t2r` alias, CI gate exit codes.
- [x] **v0.2** — Pluggable stdlib **LLM-as-a-judge** (`llm_judge`) for OpenAI-compatible, Anthropic, and keyless local Ollama with custom Markdown rubrics.
- [ ] **Trace ingest adapters** — mappers from LangGraph, OpenTelemetry spans, and common observability exports into `TraceRecord`.
- [ ] **Run-to-run regression diffs** — comparing two `report.json` artifacts to highlight newly broken or fixed cases.
- [ ] **Parallel LLM judge execution** — opt-in `--max-workers` concurrency for large trace suites.
- [ ] **PyPI publishing** — tagged release workflow for `pip install trace2regression` / `uvx trace2regression`.
