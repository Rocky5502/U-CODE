"""Validation helpers for prospective formal-verification benchmark manifests."""
from __future__ import annotations

import json
from collections import Counter
from hashlib import sha256
from pathlib import Path
from typing import Any

REQUIRED_FIELDS = {
    "benchmark_id",
    "role",
    "language",
    "oracle_type",
    "status",
    "adapter",
    "version",
    "source_revision",
    "task_count",
    "grouping_key",
    "rights_review",
    "license_review",
    "oracle_status",
    "verifier",
    "paper_use",
}
ALLOWED_STATUS = {"bundled_smoke", "catalog_only", "planned", "admitted"}
ADMISSION_RECEIPT_FIELDS = {
    "source_sha256",
    "rights_review_receipt_sha256",
    "oracle_review_receipt_sha256",
    "toolchain_sha256",
    "split_manifest_sha256",
    "independent_admission_receipt_sha256",
}
CONTRACT_PAIRS_BENCHMARK_ID = "contract_pairs_v1"
CONTRACT_PAIRS_TASK_FILE = Path("contract_pairs") / "tasks.jsonl"
CONTRACT_PAIRS_EXPECTED_VARIANT_COUNTS = {"exact": 48, "sparse": 48}
CONTRACT_PAIRS_EXPECTED_SPLIT_COUNTS = {"train": 48, "calibration": 24, "test": 24}


def _is_sha256(value: Any) -> bool:
    return (
        isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)
    )


def validate_benchmark_manifest(payload: Any) -> tuple[dict[str, Any], ...]:
    if not isinstance(payload, dict):
        raise ValueError("manifest must be an object")
    if payload.get("schema_version") != "1.0":
        raise ValueError("unsupported manifest schema_version")
    benchmarks = payload.get("benchmarks")
    if not isinstance(benchmarks, list) or not benchmarks:
        raise ValueError("manifest must contain a nonempty benchmarks list")
    ids: set[str] = set()
    clean: list[dict[str, Any]] = []
    for index, benchmark in enumerate(benchmarks):
        if not isinstance(benchmark, dict):
            raise ValueError(f"benchmark {index} must be an object")
        missing = REQUIRED_FIELDS - set(benchmark)
        if missing:
            raise ValueError(f"benchmark {index} missing fields: {sorted(missing)}")
        benchmark_id = benchmark["benchmark_id"]
        if not isinstance(benchmark_id, str) or not benchmark_id.strip() or benchmark_id in ids:
            raise ValueError(f"benchmark {index} has an invalid or duplicate benchmark_id")
        status = benchmark["status"]
        if status not in ALLOWED_STATUS:
            raise ValueError(f"unknown benchmark status: {status}")
        for field in REQUIRED_FIELDS - {"benchmark_id", "status", "task_count"}:
            if not isinstance(benchmark[field], str) or not benchmark[field].strip():
                raise ValueError(f"benchmark {benchmark_id} has invalid {field}")
        count = benchmark["task_count"]
        if count is not None and (type(count) is not int or count < 0):
            raise ValueError(
                f"benchmark {benchmark_id} task_count must be a nonnegative integer or None"
            )
        if status == "bundled_smoke":
            if benchmark["paper_use"] != "engineering_validation_only":
                raise ValueError("bundled smoke data cannot be assigned empirical paper use")
            if "first_party" not in benchmark["rights_review"]:
                raise ValueError("bundled smoke data must be identified as first-party")
        if status == "admitted":
            missing_receipts = {
                field for field in ADMISSION_RECEIPT_FIELDS if not _is_sha256(benchmark.get(field))
            }
            if missing_receipts:
                raise ValueError(
                    f"admitted benchmark {benchmark_id} lacks valid independent receipt digests: "
                    f"{sorted(missing_receipts)}"
                )
            if count is None or count == 0:
                raise ValueError("admitted benchmark needs a positive task_count")
        ids.add(benchmark_id)
        clean.append(dict(benchmark))
    return tuple(clean)


def _sha256_file(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_contract_pairs_tasks(path: Path) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    try:
        handle = path.open("r", encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"ContractPairs task file is not readable: {path}") from exc
    with handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                raise ValueError(f"ContractPairs task file has an empty line: {path}:{line_number}")
            try:
                task = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"ContractPairs task file has invalid JSON: {path}:{line_number}"
                ) from exc
            if not isinstance(task, dict):
                raise ValueError(
                    f"ContractPairs task file record is not an object: {path}:{line_number}"
                )
            tasks.append(task)
    return tasks


def bind_bundled_task_files(
    manifest_path: str | Path, records: tuple[dict[str, Any], ...]
) -> tuple[dict[str, Any], ...]:
    """Check task files that are bundled beside a manifest and return their bindings."""
    manifest_directory = Path(manifest_path).parent
    bindings: list[dict[str, Any]] = []
    for record in records:
        if record["benchmark_id"] != CONTRACT_PAIRS_BENCHMARK_ID:
            continue
        if record["status"] != "bundled_smoke":
            continue

        task_path = manifest_directory / CONTRACT_PAIRS_TASK_FILE
        if not task_path.is_file():
            raise ValueError(f"ContractPairs task file is missing: {task_path}")
        expected_digest = record.get("source_sha256")
        if not _is_sha256(expected_digest):
            raise ValueError("ContractPairs source_sha256 must be a lowercase SHA-256 digest")
        actual_digest = _sha256_file(task_path)
        if actual_digest != expected_digest:
            raise ValueError(
                "ContractPairs source_sha256 mismatch for "
                f"{task_path}: expected {expected_digest}, got {actual_digest}"
            )

        tasks = _read_contract_pairs_tasks(task_path)
        task_count = len(tasks)
        if task_count != record["task_count"]:
            raise ValueError(
                "ContractPairs task_count mismatch: "
                f"manifest has {record['task_count']}, file has {task_count}"
            )
        variant_counts = dict(Counter(task.get("variant") for task in tasks))
        split_counts = dict(Counter(task.get("split") for task in tasks))
        if variant_counts != CONTRACT_PAIRS_EXPECTED_VARIANT_COUNTS:
            raise ValueError(
                "ContractPairs variant counts mismatch: "
                f"expected {CONTRACT_PAIRS_EXPECTED_VARIANT_COUNTS}, got {variant_counts}"
            )
        if split_counts != CONTRACT_PAIRS_EXPECTED_SPLIT_COUNTS:
            raise ValueError(
                "ContractPairs split counts mismatch: "
                f"expected {CONTRACT_PAIRS_EXPECTED_SPLIT_COUNTS}, got {split_counts}"
            )
        bindings.append(
            {
                "benchmark_id": CONTRACT_PAIRS_BENCHMARK_ID,
                "task_file": CONTRACT_PAIRS_TASK_FILE.as_posix(),
                "source_sha256": actual_digest,
                "task_count": task_count,
                "variant_counts": variant_counts,
                "split_counts": split_counts,
            }
        )
    return tuple(bindings)


def load_benchmark_manifest_with_bindings(
    path: str | Path,
) -> tuple[tuple[dict[str, Any], ...], tuple[dict[str, Any], ...]]:
    manifest_path = Path(path)
    with manifest_path.open("r", encoding="utf-8") as handle:
        records = validate_benchmark_manifest(json.load(handle))
    return records, bind_bundled_task_files(manifest_path, records)


def load_benchmark_manifest(path: str | Path) -> tuple[dict[str, Any], ...]:
    records, _ = load_benchmark_manifest_with_bindings(path)
    return records
