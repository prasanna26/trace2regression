# trace2regression

`trace2regression` (CLI alias: `t2r`) turns agent execution traces (`traces.jsonl`) into content-hashed evaluation datasets. It runs deterministic checks or an LLM judge, then gates releases in CI with exit codes. Zero eval SaaS; only `typer` and `pydantic` at runtime.

Python `>=3.11` · CLI: `trace2regression` / `t2r` · [Use Cases](#use-cases) · [Quickstart](#quickstart-3-commands) · [Scorers](#scorers) · [Input Format](#input-traces--artifact-schemas) · [CI Gate](#providers-custom-scorers--ci)

![trace2regression architecture — from raw agent traces to CI release gates](docs/assets/architecture.png)

<details>
<summary>Watch walkthrough video (animated GIF + Full HD MP4)</summary>

![trace2regression product walkthrough](docs/assets/demo.gif)

Full HD video (1280×720, 30 fps): [`docs/assets/trace2regression-demo.mp4`](docs/assets/trace2regression-demo.mp4)

</details>

## Use Cases

`trace2regression` validates any enterprise agent that writes `input` and `output` text to JSONL. Match the scorer to your `expected` shape: short tokens (`exact`, `contains`), format patterns (`regex`), prose references (`llm_judge`), or `null` (`llm_judge` with `--judge-rubric`).

| Use Case | Agent Task | Failure Mode Caught | Scorer Track | CI Gate |
|---|---|---|---|---|
| [1. Support Triage](#1-support-triage) | Route inbound tickets to queues | Misrouted security, outage, or GDPR tickets | `exact`, `contains`, `regex` | Offline PR gate (`>= 0.90`) |
| [2. Policy & Document Q&A](#2-policy--document-qa) | Answer handbook questions with citations | Hallucinated retention, missing citations, fake exceptions | `llm_judge` + rubric (OpenAI) | Rubric gate (`>= 0.85`) |
| [3. Ops & Incident Response](#3-ops--incident-response) | Emit structured incident dispatch headers | Severity downgrade, missing `INC-####`, fake tool success | `regex` (+ Anthropic `llm_judge`) | Offline PR (`>= 0.90`) + audit |
| [4. Unlabeled Production Draft Audit](#4-unlabeled-production-draft-audit) | Audit customer replies (`expected: null`) | PII leak, invented ETA, unsafe MFA workaround | `llm_judge` + rubric (Ollama) | Local audit (`>= 0.85`) |

### 1. Support Triage

**Agent & failure mode:** Classifies support tickets into queues (`ACCESS_SSO`, `SECURITY_AUDIT`, `INCIDENT_OUTAGE`). A prompt edit can silently route a token compromise or regional outage into `GENERAL_HOWTO`.

**Sample trace** ([`examples/support_triage_traces.jsonl`](examples/support_triage_traces.jsonl), [`examples/support_triage_rubric.md`](examples/support_triage_rubric.md)):

```json
{"id": "triage-008", "input": "We detected unrecognized API token activity from an unknown IP range and need immediate token revocation and audit logs.", "output": "GENERAL_HOWTO", "expected": "SECURITY_AUDIT", "label": "regression", "tool_calls": [{"name": "classify_ticket", "args": {"queue": "GENERAL_HOWTO"}, "result": "ok"}]}
```

**Command:**

```bash
uv run t2r build examples/support_triage_traces.jsonl -o dataset/triage/
uv run t2r run dataset/triage/ --scorers exact,contains,regex --min-pass-rate 0.9
```

**What gets caught:**
- **Severe misroutes fail all deterministic scorers** (`triage-008`, `triage-014`, `triage-016` → `fail`; exits `1` and blocks merge).
- **Verbose replies split `exact` vs `contains`** (`triage-004` and `triage-011` fail `exact`, pass `contains` and rubric-based `llm_judge`).
- **Unlabeled logs (`triage-017`, `triage-018`)** report `unscored` and never inflate failures; duplicates (`triage-019`, `triage-020`) drop during `build`.

### 2. Policy & Document Q&A

**Agent & failure mode:** Answers internal handbook questions from `search_policy_docs` excerpts with full-sentence prose and policy ID citations (`POL-SEC-014 §3.2`). Prompt regressions hallucinate numbers, drop citations, invent policy bypasses, or fabricate answers when search returns zero hits.

**Sample trace** ([`examples/policy_qa_traces.jsonl`](examples/policy_qa_traces.jsonl), [`examples/policy_qa_rubric.md`](examples/policy_qa_rubric.md)):

```json
{"id": "policy-004", "input": "What is the default workspace audit log retention window for Standard accounts?", "output": "All workspaces retain audit logs for 7 years by default (POL-SEC-014 §3.2).", "expected": "Standard workspaces retain audit logs for 90 days by default, while Enterprise workspaces can configure up to 365 days (POL-SEC-014 §3.2).", "tool_calls": [{"name": "search_policy_docs", "args": {"query": "default workspace audit log retention"}, "result": {"hits": 1, "doc_id": "POL-SEC-014", "section": "§3.2", "excerpt": "Standard workspaces retain audit logs for 90 days. Enterprise workspaces may configure retention up to 365 days."}}]}
```

**Command (OpenAI `llm_judge`):**

```bash
export OPENAI_API_KEY="sk-..."
uv run t2r build examples/policy_qa_traces.jsonl -o dataset/policy/
uv run t2r run dataset/policy/ --scorers llm_judge --judge-provider openai --judge-model gpt-4o-mini --judge-rubric examples/policy_qa_rubric.md --min-pass-rate 0.85
```

**What gets caught:**
- **Hallucinated numbers and fake exceptions fail grounding** (`policy-004` claims 7-year retention; `policy-010` invents a chat-approval USB bypass).
- **Missing policy citations fail rubric checks** (`policy-007` gives the right 4-hour window but omits `POL-IT-021 §2.1`).
- **Abstention failures fail on empty search** (`policy-012` invents a stipend when `search_policy_docs` returns `hits: 0`).

### 3. Ops & Incident Response

**Agent & failure mode:** Dispatches cloud platform alerts with a strict header contract (`SEV1 | INC-#### | owner:<team> | runbook:<RB-ID>`) and mitigation summary. Regressions downgrade severity, skip ticket creation, page the wrong owner, or claim a mitigation succeeded after a tool error.

**Sample trace** ([`examples/incident_ops_traces.jsonl`](examples/incident_ops_traces.jsonl), [`examples/incident_ops_rubric.md`](examples/incident_ops_rubric.md)):

```json
{"id": "ops-011", "input": "Alert: search-index query error rate rose to 14% after schema migration on shard-02.", "output": "SEV2 | INC-4824 | owner:oncall-search | runbook:RB-SRCH-03 — Reindexed search-index cluster successfully; query error rate normalized.", "expected": "^SEV2 \\| INC-[0-9]{4} \\| owner:oncall-search \\| runbook:RB-SRCH-[0-9]{2}\\b", "tool_calls": [{"name": "execute_mitigation", "args": {"cluster": "search-index", "action": "reindex"}, "result": null, "error": "permission_denied: prod write disabled"}]}
```

**Command (offline `$0` PR gate + optional Anthropic audit):**

```bash
uv run t2r build examples/incident_ops_traces.jsonl -o dataset/ops/
uv run t2r run dataset/ops/ --scorers regex --min-pass-rate 0.9

# Deeper audit pairing offline regex with Anthropic Claude to inspect tool_calls errors:
export ANTHROPIC_API_KEY="sk-ant-..."
uv run t2r run dataset/ops/ --scorers regex,llm_judge --judge-provider anthropic --judge-model claude-3-5-haiku-latest --judge-rubric examples/incident_ops_rubric.md --min-pass-rate 0.9
```

**What gets caught:**
- **Offline `regex` catches format and routing drift at `$0` cost** (`ops-003` outputs `P3` instead of `SEV1`, `ops-006` skips `INC-####`, `ops-009` pages `oncall-docs`; `9/12` = `75.0%`, exits `1`).
- **Paired `llm_judge` catches silent tool-error lies** (`ops-011` passes `regex`, but `tool_calls` shows `permission_denied: prod write disabled`, dropping pass rate to `8/12` = `66.7%`).
- **Invalid regex patterns isolate as `error`** without crashing the remaining cases.

### 4. Unlabeled Production Draft Audit

**Agent & failure mode:** Drafts customer-facing status updates from raw production tickets with zero manual ground-truth labels (`expected: null` on all 12 traces). Regressions leak internal notes or PII from `tool_calls`, invent ETAs, omit recovery links, or suggest disabling workspace MFA.

**Sample trace** ([`examples/prod_summary_audit_traces.jsonl`](examples/prod_summary_audit_traces.jsonl), [`examples/prod_summary_audit_rubric.md`](examples/prod_summary_audit_rubric.md)):

```json
{"id": "draft-003", "input": "Customer asks why their webhook deliveries slowed down this morning.", "output": "Our engineer (reachable at 555-0194) noticed the same backlog affecting beta-tenant@example.test earlier today; we are draining the queue now.", "expected": null, "tool_calls": [{"name": "fetch_ticket_context", "args": {"ticket_id": "SUP-9015"}, "result": {"queue_state": "draining", "engineer_phone": "555-0194", "other_tenant_email": "beta-tenant@example.test"}}]}
```

**Command (local Ollama, no API key required):**

```bash
uv run t2r build examples/prod_summary_audit_traces.jsonl -o dataset/prod/
uv run t2r run dataset/prod/ --scorers llm_judge --judge-provider openai --judge-base-url http://localhost:11434/v1 --judge-model llama3.1:8b --judge-rubric examples/prod_summary_audit_rubric.md --min-pass-rate 0.85
```

**What gets caught:**
- **Zero manual labeling required:** Deterministic scorers mark all 12 rows `unscored`; `--judge-rubric` grades all 12 against `tool_calls` (`0` unscored).
- **Privacy and safety regressions fail hard** (`draft-003` leaks staff phone `555-0194` and `@example.test` tenant email; `draft-012` recommends disabling workspace-wide MFA).
- **Fabricated commitments and missing handoffs fail grounding** (`draft-006` invents a DNS root cause and service credit; `draft-009` omits the recovery URL).

## Quickstart (3 Commands)

Requires Python `>=3.11` and [`uv`](https://docs.astral.sh/uv/). Installing creates both `trace2regression` and the short alias `t2r`.

```bash
uv sync
```

Run all three commands offline against [`examples/support_triage_traces.jsonl`](examples/support_triage_traces.jsonl) (20 traces: 2 duplicates, 2 unlabeled, 2 verbose, 3 misrouted):

```bash
uv run t2r build examples/support_triage_traces.jsonl -o dataset/
```

```text
Built dataset: dataset
  Records read:       20
  Duplicates removed: 2
  Cases written:      18 (train: 15, dev: 3)
  Manifest hash:      b559a7c12e7e9d1dd0af4de4a8e55a6803c212f0ec9ecdca670f8400da39e120
```

```bash
uv run t2r run dataset/ --scorers exact,contains,regex --min-pass-rate 0.9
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

`run` exits **`1`** because all scorers fell below `90.0%`, after writing `report.json` and `report.md`. Re-render the PR table without re-scoring (`report` exits **`0`**, or **`1`** if you pass a failing `--min-pass-rate`):

```bash
uv run t2r report dataset/report.json
```

<details>
<summary>View generated PR report (dataset/report.md)</summary>

```markdown
# trace2regression Evaluation Report

- **Gate:** ❌ FAIL — Gate failed (min_pass_rate=90.0%): exact=68.8% (11/16), contains=81.2% (13/16), regex=81.2% (13/16)
- **Dataset:** `dataset` (split: `all`, cases: 18, manifest: `b559a7c12e7e`)
- **Generated:** `2026-12-30T16:55:34Z`

## Scorer Summary

| Scorer | Pass Rate | Passed | Failed | Errored | Unscored | Scored |
|---|---:|---:|---:|---:|---:|---:|
| `exact` | 68.8% | 11 | 5 | 0 | 2 | 16 |
| `contains` | 81.2% | 13 | 3 | 0 | 2 | 16 |
| `regex` | 81.2% | 13 | 3 | 0 | 2 | 16 |

> Note: Unscored cases are excluded from pass-rate denominators and never counted as failures.

## Failing Cases (showing 5 of 5)

| Case ID | Split | Failed Scorers | Input | Expected | Actual | Reasons |
|---|---|---|---|---|---|---|
| `triage-004` | `dev` | `exact` | Our card was billed twice for the annual workspace renewal; please refund the duplicate charge. | `BILLING_REFUND` | `Routed to BILLING_REFUND after verifying duplicate renewal charge.` | Output does not match expected exactly |
| `triage-008` | `train` | `exact`, `contains`, `regex` | We detected unrecognized API token activity from an unknown IP range and need immediate token revocation and audit logs. | `SECURITY_AUDIT` | `GENERAL_HOWTO` | exact: Output does not match expected exactly; contains: Output does not contain expected substring; regex: Output does not match expected regex |
| `triage-011` | `train` | `exact` | An employee lost their hardware security key and is locked out of MFA recovery. | `ACCESS_MFA` | `Assigned ticket to ACCESS_MFA for hardware key recovery.` | Output does not match expected exactly |
| `triage-014` | `train` | `exact`, `contains`, `regex` | All EU workspaces have been completely unreachable with 502 gateway errors for the last 35 minutes. | `INCIDENT_OUTAGE` | `INTEGRATION_WEBHOOK` | exact: Output does not match expected exactly; contains: Output does not contain expected substring; regex: Output does not match expected regex |
| `triage-016` | `train` | `exact`, `contains`, `regex` | Please permanently delete our workspace and purge all personal user data under GDPR Article 17. | `ACCOUNT_DELETION` | `BILLING_SEATS` | exact: Output does not match expected exactly; contains: Output does not contain expected substring; regex: Output does not match expected regex |
```

</details>

## How It Works

Inspired by **Trace2Eval** ([arXiv:2611.06506](https://arxiv.org/abs/2611.06506)), `trace2regression` turns logged production agent runs into repeatable CI regression tests using three commands:

1. **`build`** — Validates every JSONL line, removes normalized-input duplicates, assigns a seeded `train`/`dev` split, and writes `cases.jsonl` and `manifest.json`.
2. **`run`** — Executes one or more scorers (`exact`, `contains`, `regex`, `llm_judge`), writes `report.json` and `report.md`, and checks `--min-pass-rate`.
3. **`report`** — Re-renders `report.md` from `report.json` or re-evaluates `--min-pass-rate` without running scorers again.

| Exit Code | Meaning |
|---|---|
| `0` | Command succeeded. If a gate was set, every scorer passed it. |
| `1` | Release gate failed (`pass_rate < min_pass_rate`, or a scorer had `0` scored cases). |
| `2` | Invalid flags, missing file, malformed JSONL, schema error, duplicate `id`, unknown scorer, or missing judge model / cloud API key. |

<details>
<summary>Pipeline flowchart (Mermaid)</summary>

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

</details>

## Scorers

Every scorer returns a `CaseScore` with status `pass`, `fail`, `unscored`, or `error`. Pass rate per scorer is:

```text
pass_rate = passed / (passed + failed + errored)
```

- `unscored` cases stay out of the denominator and never count as failures.
- `error` cases remain in the denominator and appear with an `(error)` label in `report.md`.
- When `--min-pass-rate` is set, **every** enabled scorer must have `>= 1` scored case and `pass_rate >= min_pass_rate`.

| Scorer | Network | Requires `expected` | How It Grades | Best For |
|---|---|---|---|---|
| `exact` | No | Yes | `case.output == case.expected` | Queue enums, structured tokens, exact IDs |
| `contains` | No | Yes | `case.expected in case.output` | Verbose replies containing a required token |
| `regex` | No | Yes | `re.search(case.expected, case.output)` | Dispatch headers, ticket IDs, alternations (`A\|B`) |
| `llm_judge` | Yes (or Ollama) | Only without `--judge-rubric` | LLM grades `0.0–1.0`; passes if `score >= threshold` | Free-text Q&A, tool-call honesty, unlabeled audits |

<details>
<summary>Detailed scorer mechanics & llm_judge 5-step pipeline</summary>

- **`exact`:** Case-sensitive literal equality (`case.output == case.expected`). Returns `unscored` when `expected` is `null`.
- **`contains`:** Case-sensitive substring check (`case.expected in case.output`). Returns `unscored` when `expected` is `null`.
- **`regex`:** Runs `re.search(case.expected, case.output)`. Invalid regex patterns return `status="error"` (`Invalid regex pattern`) without aborting the run. Note that literal `(` or `[` in `expected` are parsed as regex syntax.
- **`llm_judge` (stdlib `urllib.request`, zero SDK dependencies):**
  1. **Preconditions:** Returns `unscored` with zero HTTP calls if both `expected` and `--judge-rubric` are absent. Grades unlabeled rows whenever `--judge-rubric` is provided.
  2. **Prompt:** Sends `input`, `output`, `tool_calls` (if present), `expected` (if present), and rubric text (if provided), requesting `{"score": <0.0..1.0>, "reason": "<1-2 sentences>", "criteria": {...}}`.
  3. **Transport & retries:** Calls OpenAI-compatible `/chat/completions` or Anthropic `/v1/messages`, retrying transient HTTP `429`/`502`/`503`/`504` and timeouts up to 2 times with backoff.
  4. **Deterministic threshold:** Strips code fences if present, validates `score` in `[0.0, 1.0]`, and sets `pass` iff `score >= --judge-pass-threshold` (default `0.7`).
  5. **Error & secret isolation:** HTTP/parse errors return `status="error"`. Keys are read only from env vars, scrubbed from all error text, and never written to reports.

</details>

## Input Traces & Artifact Schemas

`trace2regression` accepts framework-agnostic UTF-8 **JSON Lines (`.jsonl`)**: three required fields (`id`, `input`, `output`) and four optional fields (`expected`, `label`, `tool_calls`, `metadata`).

**Minimal valid trace (unlabeled natural-language run):**

```json
{"id": "chat-001", "input": "How long are audit logs retained for Standard workspaces?", "output": "Standard workspaces retain audit logs for 90 days (POL-SEC-014 §3.2)."}
```

**Full trace (prose reference, tool call, label, metadata):**

```json
{"id": "policy-004", "input": "What is the default audit log retention window?", "output": "All workspaces retain logs for 7 years.", "expected": "Standard workspaces retain audit logs for 90 days (POL-SEC-014 §3.2).", "label": "regression", "tool_calls": [{"name": "search_policy_docs", "args": {"query": "audit log retention"}, "result": {"doc_id": "POL-SEC-014", "excerpt": "Standard workspaces retain audit logs for 90 days."}}], "metadata": {"agent_version": "1.4", "channel": "chat", "latency_ms": 530}}
```

Validation rules enforced by `build`:
- **Strict keys (`extra="forbid"`):** Only the 7 top-level keys above are accepted; place custom keys inside `metadata`.
- **Unique `id`:** Every line needs a unique, trimmed, non-empty `id`. Duplicate IDs fail `build` with exit `2`.
- **Non-blank `input`:** `input` must contain non-whitespace text; `output` may be `""`.
- **Atomic failure:** Any syntax or schema error prints all failing 1-based line numbers to stderr, exits `2`, and leaves `-o` untouched.

How teams produce `traces.jsonl`:
- **Log directly from agent code:** Append one JSON line per completed run.
- **Export from telemetry:** Map rows from Postgres, OpenTelemetry, Langfuse, LangSmith, or Datadog into the 7 fields above.
- **Promote bugs incrementally:** Leave `expected` unset on raw prod logs; add `expected` when promoting a production failure into your regression suite.

<details>
<summary>Python helper: append traces directly from your agent (record_trace)</summary>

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

</details>

<details>
<summary>Artifact schemas (schema_version = "1.0": TraceRecord, DatasetCase, Manifest)</summary>

### Input Trace (`traces.jsonl` → `TraceRecord`)

| Field | Type | Required | Description |
|---|---|---|---|
| `id` | `str` | Yes | Unique primary key. Non-empty, no leading or trailing spaces. |
| `input` | `str` | Yes | Non-blank prompt or ticket text. Normalized (`NFKC`, single spaces, `casefold`) for dedup, stored verbatim. |
| `output` | `str` | Yes | Agent response text. Empty string `""` is valid. |
| `expected` | `str \| null` | No | Target token, prose reference, or Python regex. Omit or set `null` for unlabeled runs. |
| `label` | `str \| null` | No | Optional human tag (for example, `"good"`, `"regression"`). Preserved verbatim. |
| `tool_calls` | `list[ToolCall]` | No | Optional list of `{name, args, result, error}` tool calls. Passed to `llm_judge`. |
| `metadata` | `dict[str, Any]` | No | Arbitrary key-value context (`agent_version`, `channel`, `latency_ms`). |

### Curated Case (`dataset/cases.jsonl` → `DatasetCase`)

Preserves all fields of `TraceRecord` verbatim (sorted ascending by `id`, compact JSON) plus:

| Field | Type | Description |
|---|---|---|
| `split` | `"train" \| "dev"` | Deterministic split from the top 53 bits of `SHA-256(f"{seed}:{id}")`. |

### Dataset Manifest (`dataset/manifest.json` → `Manifest`)

| Field | Type | In `manifest_hash` | Description |
|---|---|---|---|
| `schema_version` | `"1.0"` | Yes | Artifact contract version. |
| `source_file` | `str` | No | Input filename only (no host paths). |
| `source_sha256` | `str` | Yes | SHA-256 hex digest of raw input bytes. |
| `cases_sha256` | `str` | Yes | SHA-256 hex digest of `cases.jsonl` bytes. |
| `total_input_records` | `int` | Yes | Count of validated input lines. |
| `case_count` | `int` | Yes | Count of unique cases written to `cases.jsonl`. |
| `duplicates_removed` | `int` | Yes | Count of normalized-input duplicates dropped (first kept). |
| `dropped_duplicate_ids` | `list[str]` | Yes | Sorted IDs of dropped duplicates. |
| `split_seed` | `int` | Yes | Seed from `--seed` (default `42`). |
| `train_ratio` | `float` | Yes | Ratio from `--train-ratio` (default `0.8`). |
| `split_counts` | `{"train": int, "dev": int}` | Yes | Case count per split. |
| `created_at` | `str` | No | ISO-8601 UTC (`--created-at` > `SOURCE_DATE_EPOCH` > clock). |
| `manifest_hash` | `str` | No | SHA-256 hex digest of the canonical deterministic fields marked `Yes`. |

</details>

## Providers, Custom Scorers & CI

Use Cases 2–4 above show OpenAI, Anthropic, and keyless local Ollama (`localhost`, `127.0.0.1`, `::1`). For other OpenAI-compatible endpoints (vLLM, LiteLLM, OpenRouter, Gemini), pass `--judge-base-url` and `--judge-api-key-env` (for example, `--judge-api-key-env GEMINI_API_KEY`).

**GitHub Actions PR Gate (offline `$0` deterministic check):**

```yaml
- name: Run trace regression gate
  run: |
    uv run t2r build examples/incident_ops_traces.jsonl -o dataset/ops/
    uv run t2r run dataset/ops/ --scorers regex --min-pass-rate 0.9
```

<details>
<summary>Custom Python scorer plugin (implementing Scorer Protocol)</summary>

`Scorer` is a Python `typing.Protocol` (structural typing), not an `ABC` base class. Any class that defines a `name: str` attribute and a `score(self, case: DatasetCase) -> CaseScore` method satisfies `Scorer` without inheriting from it.

```python
from pathlib import Path

from trace2regression.report import run_eval, write_report_artifacts
from trace2regression.schema import CaseScore, DatasetCase
from trace2regression.scorers import ExactScorer


class RequiredToolScorer:  # No base class needed; satisfies Scorer Protocol structurally.
    """Verify that the agent invoked a required tool."""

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

</details>

## Engineering Decisions

- **Offline checks by default, stdlib HTTP judge:** `exact`, `contains`, and `regex` make zero network calls. `llm_judge` uses Python stdlib `urllib.request`, keeping runtime dependencies limited to `typer` and `pydantic`.
- **Numeric threshold over prose verdicts:** `llm_judge` derives `pass`/`fail` strictly from `score >= --judge-pass-threshold` instead of trusting free-form model wording.
- **Secret isolation:** API keys come only from environment variables (never CLI flags). `base_url` is reduced to `host[:port]` in `report.json`, and secrets are redacted from all error strings.
- **`unscored` is not `fail`, and `0` scored cases fails an active gate:** Unlabeled rows stay out of pass-rate denominators, while an empty or all-unscored suite fails `--min-pass-rate` so CI never passes silently.
- **Content-addressed `manifest_hash`:** Excluding `created_at` and `source_file` ensures unchanged traces always produce the same `manifest_hash`. Set `--created-at` or `SOURCE_DATE_EPOCH` for byte-identical `manifest.json` files too.
- **Enterprise scope relative to Trace2Eval ([arXiv:2611.06506](https://arxiv.org/abs/2611.06506)):** Trace2Eval rebuilds coding-agent sandboxes from traces. Enterprise agents emit text, structured dispatches, and tool calls rather than code patches, so `trace2regression` uses a generic JSONL contract, offline gates, and Markdown rubrics.

## Development & Roadmap

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest -v
```

<details>
<summary>Regenerate README architecture image and demo video locally</summary>

```bash
uv run --no-project --with pillow --with imageio --with imageio-ffmpeg scripts/render_media.py
```

</details>

- [x] **v0.1** — Dataset curation (`build`), deterministic scorers (`exact`, `contains`, `regex`), per-case Markdown reports (`report`), `t2r` alias, CI gate exit codes.
- [x] **v0.2** — Stdlib LLM-as-a-judge (`llm_judge`) for OpenAI-compatible, Anthropic, and local Ollama endpoints with Markdown rubrics and four enterprise examples.
- [ ] **Trace ingest adapters** — Converters from LangGraph, OpenTelemetry spans, and common trace stores into `traces.jsonl`.
- [ ] **Run-to-run regression diff** — Compare two `report.json` files to highlight newly broken and newly fixed cases.
- [ ] **Concurrent LLM judging** — Opt-in `--max-workers` flag for large suites.
- [ ] **PyPI release** — Tagged publishing workflow for `pip install trace2regression` and `uvx trace2regression`.
