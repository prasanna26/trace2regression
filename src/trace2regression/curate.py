"""Trace ingestion, validation, deduplication, deterministic splitting, and atomic build."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from trace2regression.schema import (
    MANIFEST_HASH_FIELDS,
    SCHEMA_VERSION,
    DatasetCase,
    Manifest,
    SplitName,
    TraceRecord,
)

_WHITESPACE_RE = re.compile(r"\s+")


class CurateError(Exception):
    """Raised when curation fails due to invalid inputs or arguments."""


class BuildValidationError(CurateError):
    """Raised when one or more input JSONL lines fail validation."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("\n".join(errors))


def normalize_input(text: str) -> str:
    """Normalize input text for exact-duplicate detection."""
    normalized = unicodedata.normalize("NFKC", text)
    normalized = normalized.strip()
    normalized = _WHITESPACE_RE.sub(" ", normalized)
    normalized = normalized.casefold()
    return normalized


def assign_split(case_id: str, seed: int = 42, train_ratio: float = 0.8) -> SplitName:
    """Deterministically assign 'train' or 'dev' from SHA-256(f'{seed}:{case_id}')."""
    if train_ratio <= 0.0:
        return "dev"
    if train_ratio >= 1.0:
        return "train"
    digest = hashlib.sha256(f"{seed}:{case_id}".encode()).digest()
    unit_value = (int.from_bytes(digest[:8], byteorder="big", signed=False) >> 11) / (1 << 53)
    return "train" if unit_value < train_ratio else "dev"


def compute_manifest_hash(manifest_data: dict[str, Any]) -> str:
    """Compute canonical SHA-256 over MANIFEST_HASH_FIELDS (excluding created_at & source_file)."""
    payload = {field: manifest_data[field] for field in MANIFEST_HASH_FIELDS}
    canonical = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def resolve_created_at(created_at: str | None = None) -> str:
    """Resolve ISO-8601 UTC timestamp via --created-at > SOURCE_DATE_EPOCH > current UTC."""
    if created_at is not None:
        try:
            dt = datetime.fromisoformat(created_at)
        except ValueError as exc:
            raise CurateError(
                f"Invalid --created-at timestamp '{created_at}': expected timezone-aware ISO-8601 "
                "(e.g. 2026-12-28T00:00:00Z)"
            ) from exc
        if dt.tzinfo is None or dt.utcoffset() is None:
            raise CurateError(
                f"Invalid --created-at timestamp '{created_at}': timezone offset is required "
                "(e.g. 2026-12-28T00:00:00Z)"
            )
        return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    env_epoch = os.environ.get("SOURCE_DATE_EPOCH")
    if env_epoch is not None and env_epoch != "":
        try:
            epoch_seconds = int(env_epoch)
        except ValueError as exc:
            raise CurateError(
                f"Invalid SOURCE_DATE_EPOCH value '{env_epoch}': expected integer Unix seconds"
            ) from exc
        try:
            dt = datetime.fromtimestamp(epoch_seconds, tz=UTC)
        except (OSError, OverflowError, ValueError) as exc:
            raise CurateError(f"Invalid SOURCE_DATE_EPOCH value '{env_epoch}': {exc}") from exc
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _format_validation_error(line_no: int, exc: ValidationError) -> list[str]:
    messages: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", ()))
        msg = err.get("msg", "validation error")
        if loc:
            messages.append(f"Line {line_no}: {loc}: {msg}")
        else:
            messages.append(f"Line {line_no}: {msg}")
    return messages


def load_and_validate_traces(input_path: Path) -> tuple[list[TraceRecord], str]:
    """Read and validate all lines in a raw JSONL trace file in a single pass."""
    if not input_path.exists():
        raise CurateError(f"Input file not found: {input_path}")
    if not input_path.is_file():
        raise CurateError(f"Input path is not a file: {input_path}")

    try:
        raw_bytes = input_path.read_bytes()
    except OSError as exc:
        raise CurateError(f"Failed to read input file '{input_path}': {exc}") from exc

    source_sha256 = hashlib.sha256(raw_bytes).hexdigest()

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CurateError(f"Input file is not valid UTF-8: {exc}") from exc

    records: list[TraceRecord] = []
    errors: list[str] = []
    seen_ids: dict[str, int] = {}

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        if not raw_line.strip():
            continue

        try:
            obj = json.loads(raw_line)
        except json.JSONDecodeError as exc:
            errors.append(f"Line {line_no}: invalid JSON ({exc.msg})")
            continue

        if not isinstance(obj, dict):
            errors.append(f"Line {line_no}: expected JSON object")
            continue

        try:
            record = TraceRecord.model_validate(obj)
        except ValidationError as exc:
            errors.extend(_format_validation_error(line_no, exc))
            continue

        if record.id in seen_ids:
            errors.append(
                f"Line {line_no}: duplicate trace id '{record.id}' "
                f"(first seen on line {seen_ids[record.id]})"
            )
            continue

        seen_ids[record.id] = line_no
        records.append(record)

    if errors:
        raise BuildValidationError(errors)

    if not records:
        raise BuildValidationError(["Input file contains no trace records."])

    return records, source_sha256


def _write_files_atomically(output_dir: Path, files: dict[str, bytes]) -> None:
    """Write multiple files into output_dir via temp files + os.replace."""
    output_dir.mkdir(parents=True, exist_ok=True)
    staged: list[tuple[Path, Path]] = []
    try:
        for filename, content in files.items():
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=output_dir,
                prefix=f".tmp-{filename}-",
                delete=False,
            ) as tmp:
                tmp.write(content)
                tmp.flush()
                staged.append((Path(tmp.name), output_dir / filename))

        for tmp_path, dest_path in staged:
            os.replace(tmp_path, dest_path)
    except Exception:
        for tmp_path, _ in staged:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
        raise


def build_dataset(
    input_path: Path,
    output_dir: Path,
    *,
    seed: int = 42,
    train_ratio: float = 0.8,
    created_at: str | None = None,
) -> Manifest:
    """Validate traces, deduplicate on normalized input, split deterministically, write dataset."""
    if not math.isfinite(train_ratio) or not (0.0 <= train_ratio <= 1.0):
        raise CurateError(f"--train-ratio must be between 0.0 and 1.0 (got {train_ratio})")

    resolved_created_at = resolve_created_at(created_at)
    records, source_sha256 = load_and_validate_traces(input_path)

    seen_inputs: set[str] = set()
    kept_records: list[TraceRecord] = []
    dropped_duplicate_ids: list[str] = []

    for record in records:
        norm_key = normalize_input(record.input)
        if norm_key in seen_inputs:
            dropped_duplicate_ids.append(record.id)
        else:
            seen_inputs.add(norm_key)
            kept_records.append(record)

    dropped_duplicate_ids.sort()

    cases: list[DatasetCase] = [
        DatasetCase(
            id=record.id,
            input=record.input,
            output=record.output,
            expected=record.expected,
            label=record.label,
            tool_calls=record.tool_calls,
            metadata=record.metadata,
            split=assign_split(record.id, seed=seed, train_ratio=train_ratio),
        )
        for record in kept_records
    ]
    cases.sort(key=lambda c: c.id)

    train_count = sum(1 for c in cases if c.split == "train")
    dev_count = len(cases) - train_count
    split_counts: dict[SplitName, int] = {"train": train_count, "dev": dev_count}

    cases_lines = [
        json.dumps(
            case.model_dump(mode="json"),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        for case in cases
    ]
    cases_bytes = ("\n".join(cases_lines) + "\n").encode("utf-8")
    cases_sha256 = hashlib.sha256(cases_bytes).hexdigest()

    manifest_fields: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "source_file": input_path.name,
        "source_sha256": source_sha256,
        "cases_sha256": cases_sha256,
        "total_input_records": len(records),
        "case_count": len(cases),
        "duplicates_removed": len(dropped_duplicate_ids),
        "dropped_duplicate_ids": dropped_duplicate_ids,
        "split_seed": seed,
        "train_ratio": train_ratio,
        "split_counts": split_counts,
        "created_at": resolved_created_at,
    }
    manifest_fields["manifest_hash"] = compute_manifest_hash(manifest_fields)
    manifest = Manifest.model_validate(manifest_fields)

    manifest_bytes = (
        json.dumps(
            manifest.model_dump(mode="json"),
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
        )
        + "\n"
    ).encode("utf-8")

    _write_files_atomically(
        output_dir,
        {
            "cases.jsonl": cases_bytes,
            "manifest.json": manifest_bytes,
        },
    )

    return manifest
