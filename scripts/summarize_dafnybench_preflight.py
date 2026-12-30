#!/usr/bin/env python3
"""Validate a schema-2 DafnyBench preflight and emit source-free aggregates.

No verifier, source program, model, or network connection is used. Input sizes
and panel membership are bounded. Both recorded source hashes must match the
manifest, so a run containing SOURCE_CHANGED cannot produce a public summary.
Numeric diagnostics constrain statuses, although schema 2 does not retain the
parse-error and CLI-error flags needed to reconstruct every classification.
Pair identity follows unique filenames after removing the hints suffix.
The two upstream CSV ID namespaces are independent.
Sample summaries cover their selected panel. An explicitly declared census
must contain all 574 eligible tasks from the pinned source release.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Iterable


MANIFEST_DEFAULT = Path("data/formal_verification/dafnybench_panel_manifest.json")
RESULT_DEFAULT = Path("runs/dafnybench/dafny-preflight-result.json")
OUTPUT_DEFAULT = Path("data/formal_verification/dafnybench_preflight_summary.json")
SOURCE_REPOSITORY = "sun-wendy/DafnyBench"
SOURCE_COMMIT = "0cd28feed9cd0179b07fdb9d002f8c39063658e4"
SOURCE_ARCHIVE_SHA256 = "17116d35946f518df05a3b531448a9eaf8275f4a80db829143f67b0e1974cf90"
BUNDLED_SOURCE_RECORDS_SHA256 = "a6b7a48465a4ba814a60b84f23a07f228c949ac510a4914004b96cb9ebe47261"
PAIRING_METHOD = "unique normalized filenames, cross-checked against bundled source records"
SOURCE_COMPARISON = "Unicode text with CRLF and CR normalized to LF"
PANEL_SEED = "ucode-dafnybench-pilot-v1"
BENCHMARK_ID = "dafnybench_hint_completion_preflight"
MAX_SAMPLE_TASKS = 60
EXPECTED_ELIGIBLE_TASKS = 574
MAX_TASKS = EXPECTED_ELIGIBLE_TASKS
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_RESULT_BYTES = 4 * 1024 * 1024
SAMPLE_METHOD = "hash-ranked sample, one task per filename-derived group before repeats"
CENSUS_METHOD = "all upstream-labeled no-hints nonverifying tasks, ordered by task ID"
ELIGIBLE_POPULATION = "upstream metadata says verifies_without_hints=False"
VARIANTS = ("ground_truth", "hints_removed")
STATUSES = (
    "VERIFIED", "VERIFICATION_FAILED", "SOURCE_ERROR", "NO_OBLIGATIONS",
    "TIMEOUT", "INCONCLUSIVE", "WARNING_AS_ERROR", "SOURCE_CHANGED",
    "TOOL_ERROR", "UNCLASSIFIED",
)
DIAGNOSTIC_FLAGS = (
    "external_timeout", "verifier_timeout_reported", "inconclusive_reported",
    "warnings_as_errors_reported", "unrecognized_summary_suffix",
)
DIAGNOSTIC_KEYS = {
    "summary_count", "verified_obligations", "verification_errors",
    "warning_messages", *DIAGNOSTIC_FLAGS,
}
INVOCATION = (
    "dafny verify --solver-path <z3-executable> --cores 1 "
    "--show-snippets false <manifest-bound-source-file>"
)
TIMING_INTERPRETATION = "local setup diagnostics, not controlled performance measurements"


class PreflightSummaryError(ValueError):
    """A bounded input failed integrity, schema, or consistency validation."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise PreflightSummaryError(message)


def _object(value: object, label: str) -> dict:
    _require(isinstance(value, dict), f"{label} must be an object")
    return value


def _integer(value: object, label: str, *, minimum: int = 0) -> int:
    _require(type(value) is int and value >= minimum, f"{label} must be an integer >= {minimum}")
    return value


def _number(value: object, label: str, *, positive: bool = False) -> int | float:
    _require(type(value) in (int, float), f"{label} must be a finite number")
    try:
        valid = math.isfinite(value) and (value > 0 if positive else value >= 0)
    except OverflowError:
        valid = False
    _require(valid, f"{label} must be a finite {'positive' if positive else 'nonnegative'} number")
    return value


def _hash(value: object, label: str) -> str:
    _require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None,
             f"{label} must be a lowercase SHA-256 digest")
    return value


def _token(value: object, label: str, pattern: str, *, maximum: int = 128) -> str:
    _require(isinstance(value, str) and len(value) <= maximum
             and re.fullmatch(pattern, value) is not None, f"invalid {label}")
    return value


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        _require(key not in result, "duplicate JSON object key")
        result[key] = value
    return result


def _invalid_constant(_: str) -> None:
    raise PreflightSummaryError("non-finite JSON constant")


def _load_bytes(data: bytes, label: str, maximum: int) -> dict:
    _require(isinstance(data, bytes) and 0 < len(data) <= maximum,
             f"{label} is empty or exceeds its size limit")
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object,
                           parse_constant=_invalid_constant)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise PreflightSummaryError(f"invalid {label} JSON") from exc
    return _object(value, label)


def _read_bounded(file_path: str | Path, maximum: int, label: str) -> bytes:
    try:
        with Path(file_path).open("rb") as handle:
            data = handle.read(maximum + 1)
    except OSError as exc:
        raise PreflightSummaryError(f"unable to read {label}") from exc
    _require(0 < len(data) <= maximum, f"{label} is empty or exceeds its size limit")
    return data


def _validate_manifest(manifest: dict) -> tuple[dict[str, dict], dict]:
    _require(type(manifest.get("manifest_version")) is int
             and manifest["manifest_version"] == 2, "only panel manifest version 2 is supported")
    source = _object(manifest.get("source"), "manifest source")
    _require(source.get("repository") == SOURCE_REPOSITORY
             and source.get("commit") == SOURCE_COMMIT
             and source.get("archive_sha256") == SOURCE_ARCHIVE_SHA256,
             "manifest does not identify the pinned source archive")
    selection = _object(manifest.get("selection"), "manifest selection")
    panel_count = _integer(selection.get("panel_count"), "manifest panel count", minimum=1)
    panel_limit = _integer(selection.get("panel_limit"), "manifest panel limit", minimum=1)
    eligible_count = _integer(selection.get("eligible_count"), "manifest eligible count", minimum=1)
    _require(panel_count <= panel_limit <= MAX_TASKS and panel_count <= eligible_count <= 782,
             "invalid manifest panel bounds")
    census = selection.get("scope") == "eligible_census"
    _require("scope" not in selection or census, "unknown manifest selection scope")
    _require(selection.get("method") == (CENSUS_METHOD if census else SAMPLE_METHOD),
             "manifest selection method and scope do not agree")
    _require(selection.get("eligible_population") == ELIGIBLE_POPULATION,
             "manifest eligibility declaration does not match the pinned study")
    if "mode" in selection:
        _require(selection["mode"] == ("all-eligible" if census else "sample"),
                 "manifest selection mode and scope do not agree")
    if census:
        _require(panel_count == panel_limit == eligible_count == EXPECTED_ELIGIBLE_TASKS,
                 "eligible census must declare all 574 eligible tasks without a smaller limit")
    else:
        _require(panel_limit <= MAX_SAMPLE_TASKS, "sample panel limit exceeds 60 tasks")
    _require(selection.get("seed") == PANEL_SEED, "unexpected panel selection seed")
    tasks = manifest.get("tasks")
    _require(isinstance(tasks, list) and len(tasks) == panel_count,
             "manifest panel count does not match task records")
    indexed: dict[str, dict] = {}
    seen_paths: set[str] = set()
    ground_truth_ids: set[str] = set()
    for item in tasks:
        item = _object(item, "manifest task")
        task_id = _token(item.get("task_id"), "manifest task ID", r"[0-9]{3}")
        _require(task_id not in indexed, "duplicate manifest task ID")
        ground_truth_id = _token(item.get("ground_truth_task_id"), "ground-truth task ID", r"[0-9]{3}")
        _require(ground_truth_id not in ground_truth_ids, "duplicate manifest ground-truth task ID")
        ground_truth_ids.add(ground_truth_id)
        _require(item.get("upstream_verifies_without_hints") is False,
                 "manifest task lacks the upstream nonverifying label")
        group = item.get("provisional_group")
        _require(isinstance(group, str) and 0 < len(group) <= 256
                 and all(ord(character) >= 32 for character in group),
                 "invalid manifest provisional group")
        for variant in VARIANTS:
            relative = item.get(f"{variant}_path")
            _require(isinstance(relative, str) and 0 < len(relative) <= 4096
                     and "\\" not in relative, "invalid manifest source path")
            parts = relative.split("/")
            _require(len(parts) == 4 and parts[:3] == ["DafnyBench", "dataset", variant]
                     and parts[-1].endswith(".dfy")
                     and all(part not in {"", ".", ".."} for part in parts)
                     and not PurePosixPath(relative).is_absolute(), "unsafe manifest source path")
            _require(relative not in seen_paths, "duplicate manifest source path")
            seen_paths.add(relative)
            _hash(item.get(f"{variant}_sha256"), "manifest source hash")
        ground_truth_name = PurePosixPath(item["ground_truth_path"]).name
        hints_name = PurePosixPath(item["hints_removed_path"]).name
        _require(hints_name.endswith("_no_hints.dfy")
                 and hints_name.removesuffix("_no_hints.dfy") + ".dfy" == ground_truth_name,
                 "manifest pair filenames do not match after removing the hints suffix")
        indexed[task_id] = item
    audit = _object(source.get("pairing_audit"), "manifest pairing audit")
    _require(audit.get("method") == PAIRING_METHOD
             and audit.get("bundled_source_records_path") == "DafnyBench/test.json"
             and audit.get("bundled_source_records_sha256") == BUNDLED_SOURCE_RECORDS_SHA256
             and audit.get("source_comparison") == SOURCE_COMPARISON,
             "manifest pairing audit does not match the pinned source cross-check")
    _require(_integer(audit.get("bundled_source_pairs_checked"), "source pairs checked") == 782,
             "manifest pairing audit must cover all 782 source pairs")
    global_mismatches = _integer(audit.get("same_id_join_filename_mismatches"), "source same-ID mismatches")
    eligible_mismatches = _integer(audit.get("eligible_same_id_join_filename_mismatches"), "eligible same-ID mismatches")
    selected_mismatches = _integer(audit.get("selected_same_id_join_filename_mismatches"), "selected same-ID mismatches")
    _require(global_mismatches <= 782 and eligible_mismatches <= min(global_mismatches, eligible_count)
             and selected_mismatches <= eligible_mismatches
             and selected_mismatches == sum(item["ground_truth_task_id"] != item["task_id"] for item in tasks),
             "manifest pairing audit mismatch counts are inconsistent")
    if census:
        _require(list(indexed) == sorted(indexed), "eligible census task records must be ordered by task ID")
        _require(selected_mismatches == eligible_mismatches,
                 "eligible census pairing audit does not cover every eligible mismatch")
    return indexed, selection


def _validate_ground_truth_metadata(record: dict, original: dict, *, required: bool = False) -> None:
    """Bind ground-truth metadata within its independent CSV ID namespace."""
    if required or "ground_truth_task_id" in record:
        ground_truth_id = _token(record.get("ground_truth_task_id"), "recorded ground-truth task ID", r"[0-9]{3}")
        _require(ground_truth_id == original["ground_truth_task_id"],
                 "ground-truth task metadata does not match the manifest")


def _validate_diagnostics(value: object) -> dict:
    diagnostics = _object(value, "file diagnostics")
    _require(set(diagnostics) == DIAGNOSTIC_KEYS, "unexpected or missing diagnostic fields")
    count = _integer(diagnostics["summary_count"], "summary count")
    _integer(diagnostics["warning_messages"], "warning message count")
    for flag in DIAGNOSTIC_FLAGS:
        _require(type(diagnostics[flag]) is bool, "diagnostic flags must be booleans")
    for field in ("verified_obligations", "verification_errors"):
        if count == 1:
            _integer(diagnostics[field], "reported verified count" if field == "verified_obligations"
                     else "reported verification error count")
        else:
            _require(diagnostics[field] is None, "reported counts require exactly one summary")
    if count != 1 or diagnostics["verifier_timeout_reported"] or diagnostics["inconclusive_reported"]:
        _require(not diagnostics["unrecognized_summary_suffix"], "inconsistent summary suffix diagnostic")
    return diagnostics


def _validate_status(status: str, exit_code: int | None, diagnostics: dict) -> None:
    # Parse-error and CLI-error flags are absent from schema 2. Permit those
    # precedence branches without pretending to reconstruct the missing text.
    if diagnostics["external_timeout"]:
        allowed = {"TIMEOUT"}
    elif exit_code not in {0, 1, 2, 3, 4}:
        allowed = {"TOOL_ERROR"}
    elif diagnostics["verifier_timeout_reported"]:
        allowed = {"TIMEOUT"}
    elif diagnostics["inconclusive_reported"]:
        allowed = {"INCONCLUSIVE"}
    else:
        allowed = {"SOURCE_ERROR", "TOOL_ERROR"}
        if diagnostics["summary_count"] == 1:
            if diagnostics["unrecognized_summary_suffix"]:
                allowed.add("UNCLASSIFIED")
            elif diagnostics["verification_errors"]:
                if exit_code == 4:
                    allowed.add("VERIFICATION_FAILED")
            elif exit_code == 2 and diagnostics["warnings_as_errors_reported"]:
                allowed.add("WARNING_AS_ERROR")
            elif exit_code == 0:
                allowed.add("VERIFIED" if diagnostics["verified_obligations"] else "NO_OBLIGATIONS")
        elif diagnostics["summary_count"] == 0 and exit_code == 0:
            allowed.add("UNCLASSIFIED")
    _require(status in allowed, "file status contradicts its exit code or diagnostics")


def _validate_files(result: dict, manifest_tasks: dict[str, dict]) -> dict[tuple[str, str], dict]:
    records = result.get("file_records")
    _require(isinstance(records, list) and len(records) == 2 * len(manifest_tasks),
             "file records must contain a complete paired panel")
    indexed: dict[tuple[str, str], dict] = {}
    for row in records:
        row = _object(row, "file record")
        task_id, variant = row.get("task_id"), row.get("variant")
        _require(isinstance(task_id, str) and task_id in manifest_tasks,
                 "file record has an unknown task ID")
        _require(isinstance(variant, str) and variant in VARIANTS, "invalid file variant")
        _validate_ground_truth_metadata(row, manifest_tasks[task_id])
        source_metadata_id = _token(row.get("source_metadata_task_id"), "source metadata task ID", r"[0-9]{3}")
        expected_metadata_id = manifest_tasks[task_id]["ground_truth_task_id"] if variant == "ground_truth" else task_id
        _require(source_metadata_id == expected_metadata_id,
                 "file source metadata ID does not match its variant and manifest")
        key = (task_id, variant)
        _require(key not in indexed, "duplicate task/variant file record")
        expected = manifest_tasks[task_id][f"{variant}_sha256"]
        for field in ("source_sha256_before", "source_sha256_after"):
            _require(_hash(row.get(field), "recorded source hash") == expected,
                     "recorded source hash does not match the manifest")
        _hash(row.get("output_sha256"), "output hash")
        status = row.get("status")
        _require(isinstance(status, str) and status in STATUSES, "invalid file status")
        _require(status != "SOURCE_CHANGED", "source-changed runs cannot be summarized")
        code = row.get("exit_code")
        _require("exit_code" in row and (code is None or type(code) is int), "invalid file exit code")
        _number(row.get("elapsed_seconds"), "file elapsed seconds")
        diagnostics = _validate_diagnostics(row.get("diagnostics"))
        _validate_status(status, code, diagnostics)
        indexed[key] = row
    _require(set(indexed) == {(task_id, variant) for task_id in manifest_tasks for variant in VARIANTS},
             "incomplete task/variant file records")
    return indexed


def _exact_counts(actual: object, expected: dict, label: str) -> None:
    actual = _object(actual, label)
    _require(set(actual) == set(expected), f"{label} fields do not match the schema")
    for key, value in expected.items():
        _require(type(actual[key]) is int and actual[key] == value,
                 f"{label} does not match recomputed counts")


def _validate_tasks(result: dict, manifest_tasks: dict[str, dict], files: dict) -> tuple[dict, dict, list]:
    tasks = result.get("tasks")
    _require(isinstance(tasks, list) and len(tasks) == len(manifest_tasks),
             "task results must contain the complete panel")
    seen: set[str] = set()
    comparisons = concordant = 0
    transitions: Counter = Counter()
    counts = {variant: dict.fromkeys(STATUSES, 0) for variant in VARIANTS}
    for row in tasks:
        row = _object(row, "task result")
        task_id = row.get("task_id")
        _require(isinstance(task_id, str) and task_id in manifest_tasks, "unknown task result ID")
        _require(task_id not in seen, "duplicate task result ID")
        seen.add(task_id)
        original = manifest_tasks[task_id]
        _validate_ground_truth_metadata(row, original, required=True)
        _require(row.get("provisional_group") == original["provisional_group"]
                 and row.get("upstream_verifies_without_hints") is False,
                 "task metadata does not match the manifest")
        statuses = []
        for variant in VARIANTS:
            file_record = files[(task_id, variant)]
            status = file_record["status"]
            _require(row.get(f"observed_{variant}_status") == status,
                     "task status does not match its file record")
            elapsed = _number(row.get(f"{variant}_elapsed_seconds"), "task elapsed seconds")
            _require(elapsed == file_record["elapsed_seconds"], "task/file elapsed seconds differ")
            counts[variant][status] += 1
            statuses.append(status)
        expected_match = statuses[1] == "VERIFICATION_FAILED" if statuses[1] in {
            "VERIFIED", "VERIFICATION_FAILED"
        } else None
        _require("upstream_label_matches_observed" in row
                 and row["upstream_label_matches_observed"] is expected_match,
                 "invalid upstream-label comparison")
        comparisons += expected_match is not None
        concordant += expected_match is True
        transitions[tuple(statuses)] += 1
    expected_denominators = {
        "panel_tasks": len(manifest_tasks), "paired_files": len(files),
        "eligible_upstream_labeled_nonverifying": len(manifest_tasks),
        "upstream_label_comparison_tasks": comparisons,
    }
    _exact_counts(result.get("denominators"), expected_denominators, "denominators")
    outcomes = _object(result.get("outcome_counts"), "outcome counts")
    _require(set(outcomes) == {*VARIANTS, "upstream_label_concordant", "upstream_label_comparison_denominator"},
             "outcome count fields do not match the schema")
    for variant in VARIANTS:
        _exact_counts(outcomes[variant], counts[variant], "variant status counts")
    label_counts = {"upstream_label_concordant": concordant,
                    "upstream_label_comparison_denominator": comparisons}
    _exact_counts({key: outcomes[key] for key in label_counts}, label_counts, "upstream-label counts")
    counts.update(label_counts)
    table = [
        {"ground_truth_status": gt, "hints_removed_status": hints, "tasks": transitions[(gt, hints)]}
        for gt in STATUSES for hints in STATUSES if transitions[(gt, hints)]
    ]
    return expected_denominators, counts, table


def _validate_context(result: dict) -> tuple[dict, dict, dict]:
    toolchain = _object(result.get("toolchain"), "toolchain")
    version_suffix = r"(?:[+.-][0-9A-Za-z.-]+)?"
    tools = {
        "dafny": _token(toolchain.get("dafny"), "Dafny version",
                        r"(?:Dafny(?: version)? )?[0-9]+\.[0-9]+\.[0-9]+" + version_suffix),
        "z3": _token(toolchain.get("z3"), "Z3 version",
                     r"(?:Z3 version )?[0-9]+\.[0-9]+\.[0-9]+" + version_suffix + r"(?: - (?:32|64) bit)?"),
    }
    execution = _object(result.get("execution"), "execution")
    _require(type(execution.get("model_api_calls")) is int and execution["model_api_calls"] == 0
             and execution.get("source_text_or_output_stored") is False
             and execution.get("shell") is False, "invalid source-free, model-free execution boundary")
    limits = {
        "model_api_calls": 0, "source_text_or_output_stored": False, "shell": False,
        "timeout_seconds_per_file": _number(execution.get("timeout_seconds_per_file"), "file timeout", positive=True),
        "workers": _integer(execution.get("workers"), "worker count", minimum=1),
        "cores_per_verifier": _integer(execution.get("cores_per_verifier"), "cores per verifier", minimum=1),
        "invocation": INVOCATION, "timing_interpretation": TIMING_INTERPRETATION,
    }
    _require(limits["cores_per_verifier"] == 1 and execution.get("invocation") == INVOCATION
             and execution.get("timing_interpretation") == TIMING_INTERPRETATION,
             "execution does not match the schema-2 invocation")
    context = _object(result.get("reproducibility"), "reproducibility")
    provenance = {
        name: _hash(context.get(name), "toolchain/runner hash")
        for name in ("runner_sha256", "dafny_executable_sha256", "z3_executable_sha256")
    }
    for name, pattern in (
        ("python_version", r"[0-9]+\.[0-9]+\.[0-9]+(?:[a-z0-9.+-]+)?"),
        ("operating_system", r"[A-Za-z][A-Za-z0-9_-]*"),
        ("operating_system_release", r"[A-Za-z0-9][A-Za-z0-9._+-]*"),
        ("architecture", r"[A-Za-z0-9][A-Za-z0-9_-]*"),
    ):
        provenance[name] = _token(context.get(name), name, pattern)
    cpu_count = context.get("logical_cpu_count")
    _require("logical_cpu_count" in context and (cpu_count is None or type(cpu_count) is int and cpu_count > 0),
             "invalid logical CPU count")
    provenance["logical_cpu_count"] = cpu_count
    times = []
    for name in ("started_utc", "completed_utc"):
        stamp = context.get(name)
        _require(isinstance(stamp, str) and len(stamp) <= 40, "invalid UTC timestamp")
        try:
            parsed = datetime.fromisoformat(stamp)
        except ValueError as exc:
            raise PreflightSummaryError("invalid UTC timestamp") from exc
        _require(parsed.tzinfo is not None and parsed.utcoffset() == timedelta(0), "timestamp must use UTC")
        times.append(parsed)
        provenance[name] = stamp
    _require(times[1] >= times[0], "run completion precedes its start")
    provenance["elapsed_wall_seconds"] = _number(context.get("elapsed_wall_seconds"), "run elapsed seconds")
    return tools, limits, provenance


def _diagnostic_totals(records: list[dict]) -> dict:
    diagnostics = [row["diagnostics"] for row in records]
    single = [item for item in diagnostics if item["summary_count"] == 1]
    return {
        "files": len(records),
        "files_with_single_summary": len(single),
        "files_without_summary": sum(item["summary_count"] == 0 for item in diagnostics),
        "files_with_multiple_summaries": sum(item["summary_count"] > 1 for item in diagnostics),
        "files_with_unknown_reported_verified_count": len(records) - len(single),
        "reported_verified_count": sum(item["verified_obligations"] for item in single),
        "reported_verification_error_count": sum(item["verification_errors"] for item in single),
        "files_with_zero_reported_verified_count": sum(item["verified_obligations"] == 0 for item in single),
        "warning_messages": sum(item["warning_messages"] for item in diagnostics),
        "files_with_warning_messages": sum(item["warning_messages"] > 0 for item in diagnostics),
        "files_with_warnings_as_errors_reported": sum(item["warnings_as_errors_reported"] for item in diagnostics),
        "files_with_external_timeout": sum(item["external_timeout"] for item in diagnostics),
        "files_with_verifier_timeout_reported": sum(item["verifier_timeout_reported"] for item in diagnostics),
        "files_with_any_timeout_reported": sum(item["external_timeout"] or item["verifier_timeout_reported"] for item in diagnostics),
        "files_with_inconclusive_reported": sum(item["inconclusive_reported"] for item in diagnostics),
        "files_with_unrecognized_summary_suffix": sum(item["unrecognized_summary_suffix"] for item in diagnostics),
    }


def build_summary(result_bytes: bytes, manifest_bytes: bytes) -> dict:
    """Validate bounded JSON bytes and construct an explicit aggregate allowlist."""
    result = _load_bytes(result_bytes, "result", MAX_RESULT_BYTES)
    manifest = _load_bytes(manifest_bytes, "manifest", MAX_MANIFEST_BYTES)
    _require(type(result.get("result_schema_version")) is int
             and result["result_schema_version"] == 2, "only result schema 2 is supported")
    _require(type(result.get("panel_manifest_version")) is int
             and result["panel_manifest_version"] == 2,
             "result must bind panel manifest version 2")
    _require(isinstance(result.get("interpretation_limit"), str)
             and 0 < len(result["interpretation_limit"]) <= 4096,
             "missing or invalid schema-2 interpretation field")
    _require(result.get("benchmark_id") == BENCHMARK_ID and result.get("source_commit") == SOURCE_COMMIT,
             "result does not identify the pinned benchmark")
    manifest_hash = hashlib.sha256(manifest_bytes).hexdigest()
    _require(_hash(result.get("panel_manifest_sha256"), "result manifest hash") == manifest_hash,
             "result manifest digest mismatch")
    manifest_tasks, selection = _validate_manifest(manifest)
    tools, execution, provenance = _validate_context(result)
    files = _validate_files(result, manifest_tasks)
    denominators, counts, transitions = _validate_tasks(result, manifest_tasks, files)
    diagnostics = {
        variant: _diagnostic_totals([row for (_, kind), row in files.items() if kind == variant])
        for variant in VARIANTS
    }
    diagnostics["all_files"] = _diagnostic_totals(list(files.values()))
    census = selection.get("scope") == "eligible_census"
    scope = "eligible_census" if census else "selected_panel_only"
    population_limit = (
        "Counts describe all 574 tasks labeled nonverifying without hints in the pinned upstream metadata, under the recorded toolchain and execution limits. The 208 other source tasks are outside this eligibility definition. No generalization to other releases or independent lineages is established."
        if census else
        "Unweighted panel counts do not estimate rates over all eligible benchmark tasks or independent lineages."
    )
    return {
        "summary_schema_version": 1,
        "input_result_schema_version": 2,
        "benchmark_id": BENCHMARK_ID,
        "source": {
            "repository": SOURCE_REPOSITORY, "commit": SOURCE_COMMIT,
            "archive_sha256": SOURCE_ARCHIVE_SHA256, "panel_manifest_sha256": manifest_hash,
            "panel_manifest_version": 2,
        },
        "preflight_result_sha256": hashlib.sha256(result_bytes).hexdigest(),
        "toolchain": tools,
        "reproducibility": provenance,
        "execution": execution,
        "panel": {
            "selection_seed": PANEL_SEED,
            "selection_scope": scope,
            "selection_method": CENSUS_METHOD if census else SAMPLE_METHOD,
            "eligible_source_tasks": selection["eligible_count"],
            "selected_tasks": len(manifest_tasks),
            "provisional_groups": len({item["provisional_group"] for item in manifest_tasks.values()}),
        },
        "population_coverage": {
            "eligible_source_tasks": selection["eligible_count"],
            "included_tasks": len(manifest_tasks),
            "excluded_eligible_tasks": selection["eligible_count"] - len(manifest_tasks),
            "all_eligible_tasks_included": len(manifest_tasks) == selection["eligible_count"],
        },
        "pairing_validation": {
            "basis": "unique filenames with the terminal _no_hints suffix removed",
            "normalized_filenames_match": True,
            "tasks_with_ground_truth_task_id": sum("ground_truth_task_id" in item for item in manifest_tasks.values()),
            "tasks_with_distinct_ground_truth_task_id": sum(
                "ground_truth_task_id" in item and item["ground_truth_task_id"] != item["task_id"]
                for item in manifest_tasks.values()
            ),
            "bundled_source_records_sha256": BUNDLED_SOURCE_RECORDS_SHA256,
            "bundled_source_pairs_checked": 782,
            "source_comparison": SOURCE_COMPARISON,
            **{
                key: manifest["source"]["pairing_audit"][key]
                for key in ("same_id_join_filename_mismatches", "eligible_same_id_join_filename_mismatches",
                            "selected_same_id_join_filename_mismatches")
            },
        },
        "denominators": denominators,
        "outcome_counts": counts,
        "status_terminology": {"NO_OBLIGATIONS": "zero reported verified count"},
        "pair_transition_counts": transitions,
        "diagnostic_counts": diagnostics,
        "interpretation": {
            "scope": scope,
            "claim": (
                "Paired verifier/toolchain compatibility census of all 574 tasks labeled nonverifying without hints in the pinned upstream metadata."
                if census else "Paired verifier/toolchain preflight on this fixed selected panel only."
            ),
            "pairing_limit": "Pair identity is checked using normalized filenames, ground-truth task IDs, and variant-specific source metadata IDs bound to manifest version 2. The upstream CSV ID namespaces are independent. Authentication against bundled test.json belongs to source preflight and is not independently repeated by this summarizer.",
            ("population_limit" if census else "sampling_limit"): population_limit,
            "verification_limit": "Verifier outcomes concern supplied specifications and toolchain assumptions. They do not establish specification intent or intent-correctness.",
            "model_limit": "No model calls or model outcomes are included. This summary does not measure an LLM method's effectiveness.",
            "label_comparison_limit": "Upstream-label concordance is conditional on files classified VERIFIED or VERIFICATION_FAILED. Other statuses remain in overall counts and are excluded from that comparison denominator.",
            "diagnostic_limit": "Reported verified count is a Dafny-defined summary count. It does not measure individual logical obligations or assertions. Totals cover files with exactly one summary, including partial summaries from unsuccessful runs.",
            "audit_limit": "Numeric diagnostics constrain status consistency. Schema 2 omits parse-error and CLI-error flags, so their classifications cannot be independently reconstructed from these records.",
            "timing_limit": TIMING_INTERPRETATION,
        },
    }


def summarize_preflight(result_path: str | Path, manifest_path: str | Path = MANIFEST_DEFAULT) -> dict:
    """Read only the two named JSON inputs and return validated aggregates."""
    return build_summary(
        _read_bounded(result_path, MAX_RESULT_BYTES, "result"),
        _read_bounded(manifest_path, MAX_MANIFEST_BYTES, "manifest"),
    )


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", type=Path, default=RESULT_DEFAULT)
    parser.add_argument("--manifest", type=Path, default=MANIFEST_DEFAULT)
    parser.add_argument("--output", type=Path, default=OUTPUT_DEFAULT)
    args = parser.parse_args(argv)
    try:
        output = args.output.resolve()
        inputs = (args.result, args.manifest)
        _require(output not in {file_path.resolve() for file_path in inputs}
                 and not any(output.exists() and file_path.exists() and output.samefile(file_path)
                             for file_path in inputs),
                 "summary output must not overwrite an input")
        summary = summarize_preflight(args.result, args.manifest)
        encoded = json.dumps(summary, indent=2, sort_keys=True, allow_nan=False) + "\n"
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded, encoding="utf-8")
    except (PreflightSummaryError, OSError) as exc:
        print(f"DafnyBench summary failed because {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"panel_tasks": summary["denominators"]["panel_tasks"],
                      "paired_files": summary["denominators"]["paired_files"]}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
