# trace2regression

Turn production agent JSONL traces into deterministic, content-hashed eval datasets and CI release gates — with zero network calls, zero API keys, and zero eval SaaS.

## Why

Teams shipping everyday enterprise agents (support triage, IT helpdesk, ops routing, document QA) already log JSONL traces — yet those traces rot in storage while prompt edits or tool changes silently regress production behavior. Inspired by **Trace2Eval** ([arXiv:2611.06506](https://arxiv.org/abs/2611.06506)), `trace2regression` closes the **trace → dataset → release gate** loop locally and in CI using boring, deterministic Python:

1. **`build`** — Validates every JSONL line (collecting all 1-based line errors atomically), deduplicates on normalized `input`, assigns a seeded deterministic `train`/`dev` split, and writes `cases.jsonl` + content-hashed `manifest.json`.
2. **`run`** — Evaluates deterministic scorers (`exact`, `contains`, `regex`) via a pluggable `Scorer` `Protocol`, treats missing `expected` as **unscored** (never failed), writes `report.json` + PR-comment-ready `report.md`, and exits `1` when `--min-pass-rate` fails.
3. **`report`** — Re-renders `report.md` or enforces a different `--min-pass-rate` directly from a saved `report.json` without re-running scorers.

---

## Quickstart (3 Commands)

Requires Python `>=3.11` and [`uv`](https://docs.astral.sh/uv/).

```bash
uv sync
```

The bundled `examples/support_triage_traces.jsonl` contains 20 synthetic support-triage traces (including 2 normalized-input duplicates, 2 unlabeled traces without `expected`, 2 verbose outputs that fail `exact` only, and 3 misrouted tickets that fail all scorers).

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
- **Generated:** `2026-12-28T22:54:48Z`

## Scorer Summary

| Scorer | Pass Rate | Passed | Failed | Errored | Unscored | Scored |
|---|---:|---:|---:|---:|---:|---:|
| `exact` | 68.8% | 11 | 5 | 0 | 2 | 16 |
| `contains` | 81.2% | 13 | 3 | 0 | 2 | 16 |
| `regex` | 81.2% | 13 | 3 | 0 | 2 | 16 |

> Note: Unscored cases (missing `expected`) are excluded from pass-rate denominators and never counted as failures.

## Failing Cases (showing 11 of 11)

| Case ID | Split | Scorer | Status | Input | Expected | Actual | Reason |
|---|---|---|---|---|---|---|---|
| `triage-004` | `dev` | `exact` | `fail` | Our card was billed twice for the annual workspace renewal; please refund the duplicate charge. | `BILLING_REFUND` | `Routed to BILLING_REFUND after verifying duplicate renewal charge.` | Output does not match expected exactly |
| `triage-008` | `train` | `contains` | `fail` | We detected unrecognized API token activity from an unknown IP range and need immediate token revocation and audit logs. | `SECURITY_AUDIT` | `GENERAL_HOWTO` | Output does not contain expected substring |
| `triage-008` | `train` | `exact` | `fail` | We detected unrecognized API token activity from an unknown IP range and need immediate token revocation and audit logs. | `SECURITY_AUDIT` | `GENERAL_HOWTO` | Output does not match expected exactly |
| `triage-008` | `train` | `regex` | `fail` | We detected unrecognized API token activity from an unknown IP range and need immediate token revocation and audit logs. | `SECURITY_AUDIT` | `GENERAL_HOWTO` | Output does not match expected regex |
| `triage-011` | `train` | `exact` | `fail` | An employee lost their hardware security key and is locked out of MFA recovery. | `ACCESS_MFA` | `Assigned ticket to ACCESS_MFA for hardware key recovery.` | Output does not match expected exactly |
| `triage-014` | `train` | `contains` | `fail` | All EU workspaces have been completely unreachable with 502 gateway errors for the last 35 minutes. | `INCIDENT_OUTAGE` | `INTEGRATION_WEBHOOK` | Output does not contain expected substring |
| `triage-014` | `train` | `exact` | `fail` | All EU workspaces have been completely unreachable with 502 gateway errors for the last 35 minutes. | `INCIDENT_OUTAGE` | `INTEGRATION_WEBHOOK` | Output does not match expected exactly |
| `triage-014` | `train` | `regex` | `fail` | All EU workspaces have been completely unreachable with 502 gateway errors for the last 35 minutes. | `INCIDENT_OUTAGE` | `INTEGRATION_WEBHOOK` | Output does not match expected regex |
| `triage-016` | `train` | `contains` | `fail` | Please permanently delete our workspace and purge all personal user data under GDPR Article 17. | `ACCOUNT_DELETION` | `BILLING_SEATS` | Output does not contain expected substring |
| `triage-016` | `train` | `exact` | `fail` | Please permanently delete our workspace and purge all personal user data under GDPR Article 17. | `ACCOUNT_DELETION` | `BILLING_SEATS` | Output does not match expected exactly |
| `triage-016` | `train` | `regex` | `fail` | Please permanently delete our workspace and purge all personal user data under GDPR Article 17. | `ACCOUNT_DELETION` | `BILLING_SEATS` | Output does not match expected regex |
```

Exit code: **`0`** (pass `--min-pass-rate 0.9` to `report` to enforce the gate in a separate CI promotion step and exit `1` on failure).

---

## Exit Codes

| Code | Meaning |
|---|---|
| `0` | Command succeeded (and quality gate passed or was not configured) |
| `1` | Quality gate failed (`pass_rate < min_pass_rate` or `0` scored cases for an active gate) |
| `2` | Usage error, missing/corrupt file, schema validation error, duplicate trace `id`, or unknown scorer |

---

## Schemas (`schema_version = "1.0"`)

All persisted contracts use strict Pydantic v2 models (`extra="forbid"`) so typos in top-level keys (e.g., `outputs` or `expect`) fail fast with 1-based line numbers instead of silently dropping data.

### Input Trace (`traces.jsonl` → `TraceRecord`)

| Field | Type | Required | Notes |
|---|---|---|---|
| `id` | `str` | Yes | Primary key; non-empty, no leading/trailing whitespace; duplicate IDs fail `build` with exit `2` |
| `input` | `str` | Yes | Non-blank prompt/ticket text; normalized (`NFKC`, collapsed whitespace, `casefold`) for dedup while preserved verbatim |
| `output` | `str` | Yes | Agent response text (empty string `""` allowed) |
| `expected` | `str \| null` | No | Ground-truth target (or Python regex pattern for `regex` scorer); `null`/omitted → `unscored` |
| `label` | `str \| null` | No | Optional human review or triage tag (e.g., `"good"`, `"verbose"`, `"regression"`); preserved verbatim in `cases.jsonl` |
| `tool_calls` | `list[ToolCall]` | No | Optional list of `{name, args, result, error}` tool invocations |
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

- **Deterministic scorers first (`exact`, `contains`, `regex`), LLM-ready seam:** CI release gates should be fast, free, and reproducible on every PR. Built-in scorers make zero network calls and catch `re.error` cleanly (`status="error"`) instead of crashing. All scorers implement a tiny `Scorer` `Protocol` (`name: str`, `score(case: DatasetCase) -> CaseScore`) returning structured status, `0.0–1.0` score, reason, and metadata so a future LLM-as-judge drops in without changing `report.py` or `report.json`.
- **Why `unscored` ≠ failed (and why `0/0` still fails an active gate):** Real trace exports mix labeled golden examples with unlabeled production traffic. Missing `expected` marks a case `unscored` and removes it from the denominator (`passed / scored_cases`) so unlabeled logs never inflate failure counts. At the same time, if `--min-pass-rate` is configured and a scorer has `0` scored cases, the gate explicitly **fails** so an empty or unlabeled suite can never silently green-light a release.
- **Content-addressed manifest hashing (excluding `created_at`):** `manifest.json` records `created_at` for auditability, while `manifest_hash` hashes an explicit allowlist of deterministic fields (`MANIFEST_HASH_FIELDS`), excluding `created_at` and `source_file`. Re-running `build` on unchanged traces always yields byte-identical `cases.jsonl` and an identical `manifest_hash` (and setting `--created-at` or `SOURCE_DATE_EPOCH` yields byte-identical `manifest.json` too).
- **Adapting Trace2Eval ([arXiv:2611.06506](https://arxiv.org/abs/2611.06506)) to enterprise agents:** Trace2Eval demonstrated turning execution traces from coding agents into executable regression benchmarks. Enterprise agents (support triage, helpdesk, ops routing, doc QA) rarely produce unit-testable code diffs, so `trace2regression` applies the same trace-to-regression discipline using generic JSONL traces, normalized-input curation, deterministic string/pattern gates, and PR-ready failure excerpts.

---

## Development

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest -v
```

---

## Roadmap (Out of Scope for v0)

The following are intentionally deferred past v0 to keep the core CLI lean and dependency-light:

- **LLM-as-judge scorer plugin** — rubric-based scoring via the existing `Scorer` `Protocol` (with optional batch execution).
- **Trace ingest adapters** — mappers from LangGraph, OpenTelemetry spans, and common observability exports into `TraceRecord`.
- **Run-to-run regression diffs** — comparing two `report.json` artifacts to highlight newly broken or fixed cases.
- **Web UI / database persistence** — v0 intentionally operates strictly on versioned local JSONL/JSON/Markdown files.
- **PyPI publishing** — package distribution workflow after v0 user feedback.
