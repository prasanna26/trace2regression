"""Tests for schema validation, trace curation, determinism, and `trace2regression build`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from trace2regression.cli import app
from trace2regression.curate import (
    BuildValidationError,
    CurateError,
    assign_split,
    build_dataset,
    compute_manifest_hash,
    normalize_input,
    resolve_created_at,
)
from trace2regression.schema import DatasetCase, Manifest

runner = CliRunner()


def _write_jsonl(path: Path, lines: list[str | dict]) -> Path:
    rendered = [line if isinstance(line, str) else json.dumps(line) for line in lines]
    path.write_text("\n".join(rendered) + "\n", encoding="utf-8")
    return path


def test_normalize_input_unicode_whitespace_and_case() -> None:
    assert normalize_input("  Hello\t\n  WORLD!  ") == "hello world!"
    # Full-width ASCII characters normalize via NFKC
    assert normalize_input("Ｈｅｌｌｏ   World") == "hello world"
    assert normalize_input("Straße") == "strasse"


def test_assign_split_deterministic_and_boundaries() -> None:
    assert assign_split("case-001", seed=42, train_ratio=0.0) == "dev"
    assert assign_split("case-001", seed=42, train_ratio=1.0) == "train"

    first = [assign_split(f"case-{i:03d}", seed=42, train_ratio=0.8) for i in range(50)]
    second = [assign_split(f"case-{i:03d}", seed=42, train_ratio=0.8) for i in range(50)]
    assert first == second

    # Changing seed changes assignments on a non-trivial batch
    different_seed = [assign_split(f"case-{i:03d}", seed=99, train_ratio=0.8) for i in range(50)]
    assert different_seed != first

    # Roughly 80/20 split on 100 items (loose sanity bounds to avoid flakiness)
    batch = [assign_split(f"item-{i}", seed=42, train_ratio=0.8) for i in range(100)]
    train_count = batch.count("train")
    assert 65 <= train_count <= 95


def test_resolve_created_at_precedence_and_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1700000000")
    # Explicit --created-at beats SOURCE_DATE_EPOCH and converts offset to UTC
    assert resolve_created_at("2026-12-28T05:30:00+05:30") == "2026-12-28T00:00:00Z"
    assert resolve_created_at("2026-12-28T12:00:00Z") == "2026-12-28T12:00:00Z"

    # SOURCE_DATE_EPOCH used when created_at is None
    assert resolve_created_at(None) == "2023-11-14T22:13:20Z"

    # Naive timestamp rejected
    with pytest.raises(CurateError, match="timezone offset"):
        resolve_created_at("2026-12-28T12:00:00")

    # Garbage timestamp rejected
    with pytest.raises(CurateError, match="Invalid --created-at"):
        resolve_created_at("not-a-timestamp")

    # Non-integer SOURCE_DATE_EPOCH rejected
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "abc")
    with pytest.raises(CurateError, match="Invalid SOURCE_DATE_EPOCH"):
        resolve_created_at(None)


def test_malformed_jsonl_collects_all_1based_errors_and_leaves_output_untouched(
    tmp_path: Path,
) -> None:
    raw = _write_jsonl(
        tmp_path / "bad.jsonl",
        [
            {"id": "ok-1", "input": "hello", "output": "hi"},  # line 1: valid
            "{not valid json",  # line 2: invalid JSON
            "[1, 2, 3]",  # line 3: not a JSON object
            {"id": "bad-typo", "input": "q", "outputs": "a"},  # line 4: extra + missing output
            {"id": " ok-space", "input": "   ", "output": ""},  # line 5: bad id + blank input
            {"id": "ok-1", "input": "another", "output": "res"},  # line 6: duplicate id
            {
                "id": "bad-tool",
                "input": "check status",
                "output": "ok",
                "tool_calls": [{"name": "   "}],
            },  # line 7: blank tool_call.name
        ],
    )
    out_dir = tmp_path / "should_not_exist"

    with pytest.raises(BuildValidationError) as exc_info:
        build_dataset(raw, out_dir)

    errors = exc_info.value.errors
    joined = "\n".join(errors)
    assert "Line 2: invalid JSON" in joined
    assert "Line 3: expected JSON object" in joined
    assert "Line 4:" in joined
    assert "Line 5:" in joined
    assert "Line 6: duplicate trace id 'ok-1' (first seen on line 1)" in joined
    assert "Line 7:" in joined
    assert not out_dir.exists()


def test_atomic_failure_preserves_existing_dataset_directory(tmp_path: Path) -> None:
    good = _write_jsonl(
        tmp_path / "good.jsonl",
        [{"id": "t-1", "input": "Reset password", "output": "PASSWORD_RESET"}],
    )
    out_dir = tmp_path / "ds"
    build_dataset(good, out_dir, created_at="2026-12-28T00:00:00Z")
    original_cases = (out_dir / "cases.jsonl").read_bytes()
    original_manifest = (out_dir / "manifest.json").read_bytes()

    bad = _write_jsonl(
        tmp_path / "bad.jsonl",
        [
            {"id": "t-1", "input": "Valid line", "output": "OK"},
            "{broken line 2",
        ],
    )
    with pytest.raises(BuildValidationError):
        build_dataset(bad, out_dir)

    assert (out_dir / "cases.jsonl").read_bytes() == original_cases
    assert (out_dir / "manifest.json").read_bytes() == original_manifest


def test_dedup_normalization_preserves_first_and_sorts_cases_by_id(tmp_path: Path) -> None:
    raw = _write_jsonl(
        tmp_path / "traces.jsonl",
        [
            {
                "id": "t-003",
                "input": "  Can I get a REFUND?\t",
                "output": "BILLING_REFUND",
                "expected": "BILLING_REFUND",
                "label": "good",
                "tool_calls": [{"name": "lookup_account", "args": {"tier": "pro"}, "result": "ok"}],
                "metadata": {"channel": "email"},
            },
            {
                "id": "t-001",
                "input": "can i get a refund?",  # duplicate of t-003 on normalized input
                "output": "SHOULD_BE_DROPPED",
                "expected": "BILLING_REFUND",
            },
            {
                "id": "t-002",
                "input": "API returning 503 errors",
                "output": "INCIDENT_ESCALATION",
                "expected": "INCIDENT_ESCALATION",
            },
            {
                "id": "t-004",
                "input": "CAN   I\nGET A REFUND?",  # second duplicate of t-003
                "output": "ALSO_DROPPED",
            },
        ],
    )
    out_dir = tmp_path / "ds"
    manifest = build_dataset(raw, out_dir, seed=42, train_ratio=0.8)

    assert manifest.total_input_records == 4
    assert manifest.case_count == 2
    assert manifest.duplicates_removed == 2
    assert manifest.dropped_duplicate_ids == ["t-001", "t-004"]
    assert set(manifest.split_counts.keys()) == {"train", "dev"}
    assert sum(manifest.split_counts.values()) == 2

    lines = (out_dir / "cases.jsonl").read_text(encoding="utf-8").splitlines()
    cases = [DatasetCase.model_validate_json(line) for line in lines]
    # Sorted ascending by id
    assert [c.id for c in cases] == ["t-002", "t-003"]
    # Verbatim input preserved on kept first occurrence (t-003), plus optional label preserved
    assert cases[0].label is None
    assert cases[1].input == "  Can I get a REFUND?\t"
    assert cases[1].label == "good"
    assert cases[1].tool_calls[0].name == "lookup_account"
    assert cases[1].metadata == {"channel": "email"}


def test_rerun_produces_byte_identical_cases_and_identical_manifest_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = [
        {"id": f"trace-{i:02d}", "input": f"Ticket number {i}", "output": f"QUEUE_{i % 3}"}
        for i in range(1, 11)
    ]
    raw_a = _write_jsonl(tmp_path / "first_name.jsonl", records)
    raw_b = _write_jsonl(tmp_path / "renamed_copy.jsonl", records)

    ds1 = tmp_path / "ds1"
    ds2 = tmp_path / "ds2"

    m1 = build_dataset(raw_a, ds1, seed=42, train_ratio=0.8, created_at="2026-01-01T00:00:00Z")
    m2 = build_dataset(raw_b, ds2, seed=42, train_ratio=0.8, created_at="2026-12-28T23:59:59Z")

    assert (ds1 / "cases.jsonl").read_bytes() == (ds2 / "cases.jsonl").read_bytes()
    assert m1.cases_sha256 == m2.cases_sha256
    assert m1.source_sha256 == m2.source_sha256
    # manifest_hash excludes created_at and source_file
    assert m1.manifest_hash == m2.manifest_hash
    assert m1.created_at != m2.created_at
    assert m1.source_file == "first_name.jsonl"
    assert m2.source_file == "renamed_copy.jsonl"
    assert m1.manifest_hash == compute_manifest_hash(m1.model_dump(mode="json"))

    # With SOURCE_DATE_EPOCH set and identical filename, manifest.json is also byte-identical
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1766966400")
    ds3 = tmp_path / "ds3"
    ds4 = tmp_path / "ds4"
    build_dataset(raw_a, ds3)
    build_dataset(raw_a, ds4)
    assert (ds3 / "manifest.json").read_bytes() == (ds4 / "manifest.json").read_bytes()


def test_empty_file_and_invalid_utf8_and_bad_ratio(tmp_path: Path) -> None:
    empty = tmp_path / "empty.jsonl"
    empty.write_text("\n   \n", encoding="utf-8")
    with pytest.raises(BuildValidationError, match="no trace records"):
        build_dataset(empty, tmp_path / "out1")

    non_utf8 = tmp_path / "binary.jsonl"
    non_utf8.write_bytes(b"\xff\xfe\x00\x01")
    with pytest.raises(CurateError, match="valid UTF-8"):
        build_dataset(non_utf8, tmp_path / "out2")

    valid = _write_jsonl(tmp_path / "v.jsonl", [{"id": "a", "input": "x", "output": "y"}])
    with pytest.raises(CurateError, match="--train-ratio"):
        build_dataset(valid, tmp_path / "out3", train_ratio=1.5)
    with pytest.raises(CurateError, match="--train-ratio"):
        build_dataset(valid, tmp_path / "out4", train_ratio=-0.1)


def test_cli_build_success_and_error_exit_codes(tmp_path: Path) -> None:
    raw = _write_jsonl(
        tmp_path / "traces.jsonl",
        [
            {"id": "c-1", "input": "Reset MFA token", "output": "ACCESS_MFA"},
            {"id": "c-2", "input": "reset   mfa token", "output": "ACCESS_MFA"},
            {"id": "c-3", "input": "Invoice copy needed", "output": "BILLING_INVOICE"},
        ],
    )
    out_dir = tmp_path / "dataset"

    res = runner.invoke(
        app,
        ["build", str(raw), "-o", str(out_dir), "--created-at", "2026-12-28T00:00:00Z"],
    )
    assert res.exit_code == 0
    assert f"Built dataset: {out_dir}" in res.stdout
    assert "Records read:       3" in res.stdout
    assert "Duplicates removed: 1" in res.stdout
    assert "Cases written:      2" in res.stdout
    manifest = Manifest.model_validate_json((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert f"Manifest hash:      {manifest.manifest_hash}" in res.stdout

    # Missing file -> exit 2
    missing = runner.invoke(app, ["build", str(tmp_path / "missing.jsonl"), "-o", str(out_dir)])
    assert missing.exit_code == 2

    # Validation error -> exit 2 with line number on stderr
    bad = _write_jsonl(tmp_path / "bad.jsonl", ['{"id": "x", "input": "hi"}'])
    bad_res = runner.invoke(app, ["build", str(bad), "-o", str(tmp_path / "bad_out")])
    assert bad_res.exit_code == 2
    assert "Line 1:" in bad_res.output
    assert not (tmp_path / "bad_out").exists()


def test_optional_label_preserved_and_validated(tmp_path: Path) -> None:
    raw = _write_jsonl(
        tmp_path / "labels.jsonl",
        [
            {"id": "l-1", "input": "First ticket", "output": "OK", "label": "good"},
            {"id": "l-2", "input": "Second ticket", "output": "BAD", "label": None},
            {"id": "l-3", "input": "Third ticket", "output": "OK"},
        ],
    )
    out_dir = tmp_path / "ds_labels"
    build_dataset(raw, out_dir, created_at="2026-12-28T00:00:00Z")

    cases = [
        DatasetCase.model_validate_json(line)
        for line in (out_dir / "cases.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    by_id = {c.id: c for c in cases}
    assert by_id["l-1"].label == "good"
    assert by_id["l-2"].label is None
    assert by_id["l-3"].label is None
