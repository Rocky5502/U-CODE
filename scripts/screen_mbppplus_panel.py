#!/usr/bin/env python3
"""Freeze a deterministic, metadata-only MBPP+ source screen.

This module treats all benchmark strings as inert UTF-8 data. It never imports
or executes a canonical solution, contract, assertion, or model response.
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import keyword
import math
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import zlib


REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE_REPOSITORY = "evalplus/mbppplus_release"
SOURCE_COMMIT = "dadf43da556a00f7bacd71cb154f2932757d9144"
SOURCE_TREE_SHA = "741655c40ad2c1c5228998a71397ab7bde315833"
SOURCE_DATA_GIT_BLOB_SHA1 = "71b97f247e1778b33b133bf6426696f731f1cc7f"
SOURCE_LICENSE_GIT_BLOB_SHA1 = "261eeb9e9f8b2b4b0d119366dda99c6fd7d35c64"
SOURCE_DATA_URL = (
    "https://api.github.com/repos/evalplus/mbppplus_release/git/blobs/"
    + SOURCE_DATA_GIT_BLOB_SHA1
)
SOURCE_LICENSE_URL = (
    "https://api.github.com/repos/evalplus/mbppplus_release/git/blobs/"
    + SOURCE_LICENSE_GIT_BLOB_SHA1
)
COMMIT_URL = (
    "https://api.github.com/repos/evalplus/mbppplus_release/commits/"
    + SOURCE_COMMIT
)
SOURCE_CACHE_RELATIVE = Path("runs/mbppplus_source") / SOURCE_COMMIT
SOURCE_DATA_NAME = "MbppPlus.jsonl.gz"
SOURCE_LICENSE_NAME = "LICENSE"
OUTPUT_RELATIVE = Path("data/external_control/mbppplus_screen_manifest.json")

EXPECTED_GZIP_SHA256 = "af43697e8791c4c149bdfd6b489d8b5412507551ac20e28a439f650b8225db63"
EXPECTED_JSONL_SHA256 = "b54e762755248ca411b523c917fa9f93c07b5ff2966bf60b3917b853926a3dad"
EXPECTED_LICENSE_SHA256 = "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4"
EXPECTED_GZIP_BYTES = 336_032
EXPECTED_JSONL_BYTES = 2_592_369
EXPECTED_LICENSE_BYTES = 11_357
EXPECTED_RECORDS = 378
SELECTION_SEED = 20261228
PANEL_SIZE = 60
EMPTY_PLUS_INPUT_TASK = "Mbpp/793"
NONFINITE_INPUT_TASK = "Mbpp/404"
EXPECTED_NONFINITE_INPUTS = (
    ("plus_input[9][0]", "-Infinity"),
    ("plus_input[9][1]", "Infinity"),
    ("plus_input[23][0]", "-Infinity"),
    ("plus_input[38][0]", "-Infinity"),
    ("plus_input[43][0]", "-Infinity"),
    ("plus_input[43][1]", "-Infinity"),
    ("plus_input[48][1]", "-Infinity"),
    ("plus_input[50][0]", "-Infinity"),
    ("plus_input[60][0]", "-Infinity"),
    ("plus_input[65][1]", "Infinity"),
    ("plus_input[69][0]", "Infinity"),
    ("plus_input[77][1]", "-Infinity"),
    ("plus_input[92][0]", "Infinity"),
    ("plus_input[92][1]", "Infinity"),
    ("plus_input[93][1]", "-Infinity"),
)

MAX_COMPRESSED_BYTES = 1_000_000
MAX_DECOMPRESSED_BYTES = 8_000_000
MAX_LINE_BYTES = 256_000
MAX_TEXT_FIELD_BYTES = 128_000
MAX_JSON_DEPTH = 64

REQUIRED_FIELDS = frozenset(
    {
        "task_id",
        "prompt",
        "entry_point",
        "canonical_solution",
        "base_input",
        "plus_input",
        "contract",
        "assertion",
        "atol",
    }
)
TEXT_FIELDS = ("prompt", "canonical_solution", "contract", "assertion")
TASK_ID_RE = re.compile(r"Mbpp/(0|[1-9][0-9]{0,3})\Z")
ENTRY_POINT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


class ScreenError(ValueError):
    """A source, schema, path, or output failed strict validation."""


class SourceNonFinite:
    """A JSON extension token retained only for the exact pinned source anomaly."""

    __slots__ = ("token",)

    def __init__(self, token: str):
        if token not in ("NaN", "Infinity", "-Infinity"):
            raise ScreenError("unknown nonfinite JSON token")
        self.token = token


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git_blob_sha1(data: bytes) -> str:
    header = b"blob " + str(len(data)).encode("ascii") + b"\0"
    return hashlib.sha1(header + data).hexdigest()


def canonical_json_bytes(value: object) -> bytes:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise ScreenError("value is not canonicalizable finite JSON") from exc


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ScreenError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ScreenError("nonfinite JSON constant")


def _json_value_is_bounded(
    value: object, depth: int = 0, allow_source_nonfinite: bool = False
) -> bool:
    if depth > MAX_JSON_DEPTH:
        return False
    if type(value) is SourceNonFinite:
        return allow_source_nonfinite
    if value is None or type(value) in (str, bool, int):
        return True
    if type(value) is float:
        return math.isfinite(value)
    if type(value) is list:
        return all(
            _json_value_is_bounded(item, depth + 1, allow_source_nonfinite)
            for item in value
        )
    if type(value) is dict:
        return all(
            type(key) is str
            and _json_value_is_bounded(item, depth + 1, allow_source_nonfinite)
            for key, item in value.items()
        )
    return False


def _nonfinite_paths(value: object, path: str = "") -> list[tuple[str, str]]:
    if type(value) is SourceNonFinite:
        return [(path, value.token)]
    if type(value) is dict:
        found = []
        for key, item in value.items():
            child = f"{path}.{key}" if path else key
            found.extend(_nonfinite_paths(item, child))
        return found
    if type(value) is list:
        found = []
        for index, item in enumerate(value):
            found.extend(_nonfinite_paths(item, f"{path}[{index}]"))
        return found
    return []


def _source_safe_json(value: object) -> object:
    if type(value) is SourceNonFinite:
        return {"$pinned_source_numeric_token": value.token}
    if type(value) is list:
        return [_source_safe_json(item) for item in value]
    if type(value) is dict:
        return {key: _source_safe_json(item) for key, item in value.items()}
    return value


def _text_bytes(value: object, label: str) -> bytes:
    if type(value) is not str or not value or "\x00" in value:
        raise ScreenError(f"{label} must be a nonempty NUL-free string")
    try:
        encoded = value.encode("utf-8")
    except UnicodeError as exc:
        raise ScreenError(f"{label} must be valid UTF-8 text") from exc
    if len(encoded) > MAX_TEXT_FIELD_BYTES:
        raise ScreenError(f"{label} exceeds the text-field size limit")
    return encoded


def _argument_vector_summary(
    value: object,
    task_id: str,
    field: str,
    allow_source_nonfinite: bool = False,
) -> dict:
    if type(value) is not list:
        raise ScreenError(f"{task_id} {field} must be a list of argument vectors")
    if not all(type(case) is list for case in value):
        raise ScreenError(f"{task_id} {field} contains a non-list argument vector")
    if not _json_value_is_bounded(value, allow_source_nonfinite=allow_source_nonfinite):
        raise ScreenError(f"{task_id} {field} contains a non-JSON or over-deep value")
    arities = Counter(len(case) for case in value)
    encoded = canonical_json_bytes(_source_safe_json(value))
    return {
        "shape": "list_of_positional_argument_vectors",
        "case_count": len(value),
        "argument_arity_counts": {str(key): arities[key] for key in sorted(arities)},
        "sha256": sha256(encoded),
        "canonical_json_utf8_bytes": len(encoded),
    }


def _input_summary(
    value: object,
    task_id: str,
    field: str,
    allow_source_nonfinite: bool = False,
) -> dict:
    if field == "plus_input" and task_id == EMPTY_PLUS_INPUT_TASK and value == {} and type(value) is dict:
        encoded = canonical_json_bytes(value)
        return {
            "shape": "empty_object_source_exception",
            "case_count": 0,
            "argument_arity_counts": {},
            "sha256": sha256(encoded),
            "canonical_json_utf8_bytes": len(encoded),
        }
    if type(value) is dict:
        raise ScreenError(f"{task_id} {field} has an unapproved object shape")
    return _argument_vector_summary(
        value, task_id, field, allow_source_nonfinite=allow_source_nonfinite
    )


def validate_record(record: object, allow_pinned_source_exception: bool = False) -> dict:
    """Validate one record as inert JSON and return it unchanged."""
    if type(record) is not dict or set(record) != REQUIRED_FIELDS:
        raise ScreenError("record must have exactly the nine pinned MBPP+ fields")
    task_id = record["task_id"]
    if type(task_id) is not str or TASK_ID_RE.fullmatch(task_id) is None:
        raise ScreenError("task_id is outside the pinned MBPP ID grammar")
    nonfinite = _nonfinite_paths(record)
    if nonfinite:
        if (
            not allow_pinned_source_exception
            or task_id != NONFINITE_INPUT_TASK
            or tuple(nonfinite) != EXPECTED_NONFINITE_INPUTS
        ):
            raise ScreenError("nonfinite JSON token appears outside the exact pinned input anomaly")
    elif allow_pinned_source_exception and task_id == NONFINITE_INPUT_TASK:
        raise ScreenError("pinned MBPP/404 input anomaly is missing or changed")
    for field in TEXT_FIELDS:
        _text_bytes(record[field], field)
    entry_point = record["entry_point"]
    if (
        type(entry_point) is not str
        or ENTRY_POINT_RE.fullmatch(entry_point) is None
        or keyword.iskeyword(entry_point)
    ):
        raise ScreenError(f"{task_id} entry_point is not a Python identifier")
    _argument_vector_summary(record["base_input"], task_id, "base_input")
    _input_summary(
        record["plus_input"],
        task_id,
        "plus_input",
        allow_source_nonfinite=bool(nonfinite),
    )
    tolerance = record["atol"]
    if (
        type(tolerance) not in (int, float)
        or not math.isfinite(tolerance)
        or tolerance < 0
    ):
        raise ScreenError(f"{task_id} atol must be a finite nonnegative number")
    return record


def decompress_jsonl(compressed: bytes) -> bytes:
    """Decode exactly one bounded gzip member and verify its trailer."""
    if type(compressed) is not bytes or not compressed:
        raise ScreenError("source must be nonempty gzip bytes")
    if len(compressed) > MAX_COMPRESSED_BYTES:
        raise ScreenError("compressed source exceeds the size limit")
    try:
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        raw = decoder.decompress(compressed, MAX_DECOMPRESSED_BYTES + 1)
    except zlib.error as exc:
        raise ScreenError("invalid gzip stream or checksum") from exc
    if len(raw) > MAX_DECOMPRESSED_BYTES or decoder.unconsumed_tail:
        raise ScreenError("decompressed source exceeds the size limit")
    if not decoder.eof:
        raise ScreenError("truncated gzip stream")
    if decoder.unused_data:
        raise ScreenError("trailing bytes or multiple gzip members are forbidden")
    return raw


def parse_jsonl(
    raw: bytes,
    expected_records: int = EXPECTED_RECORDS,
    allow_pinned_source_exception: bool = False,
) -> dict[str, dict]:
    if type(raw) is not bytes or not raw or not raw.endswith(b"\n"):
        raise ScreenError("JSONL must be nonempty bytes ending in one newline")
    if b"\r" in raw:
        raise ScreenError("JSONL must use LF line endings")
    lines = raw.splitlines()
    if len(lines) != expected_records:
        raise ScreenError("JSONL record count differs from the pinned source")
    by_id = {}
    for line in lines:
        if not line or len(line) > MAX_LINE_BYTES:
            raise ScreenError("JSONL contains an empty or oversized line")
        try:
            record = json.loads(
                line.decode("utf-8"),
                object_pairs_hook=_unique_object,
                parse_constant=(
                    (lambda token: SourceNonFinite(token))
                    if allow_pinned_source_exception
                    else _reject_constant
                ),
            )
        except ScreenError:
            raise
        except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
            raise ScreenError("JSONL contains malformed UTF-8 or JSON") from exc
        record = validate_record(record, allow_pinned_source_exception)
        task_id = record["task_id"]
        if task_id in by_id:
            raise ScreenError("duplicate task_id in JSONL source")
        by_id[task_id] = record
    return by_id


def parse_records(compressed: bytes) -> tuple[dict[str, dict], bytes]:
    if type(compressed) is not bytes:
        raise ScreenError("source must be bytes")
    if len(compressed) != EXPECTED_GZIP_BYTES:
        raise ScreenError("compressed source byte count differs from the pin")
    if git_blob_sha1(compressed) != SOURCE_DATA_GIT_BLOB_SHA1:
        raise ScreenError("compressed source Git blob identity differs from the pin")
    if sha256(compressed) != EXPECTED_GZIP_SHA256:
        raise ScreenError("compressed source SHA-256 differs from the pinned revision")
    raw = decompress_jsonl(compressed)
    if len(raw) != EXPECTED_JSONL_BYTES:
        raise ScreenError("decompressed JSONL byte count differs from the pin")
    if sha256(raw) != EXPECTED_JSONL_SHA256:
        raise ScreenError("decompressed JSONL SHA-256 differs from the pinned revision")
    return parse_jsonl(raw, EXPECTED_RECORDS, allow_pinned_source_exception=True), raw


def _task_number(task_id: str) -> int:
    match = TASK_ID_RE.fullmatch(task_id)
    if match is None:
        raise ScreenError("invalid task ID in selection input")
    return int(match.group(1))


def select_task_ids(task_ids, seed: int = SELECTION_SEED, count: int = PANEL_SIZE) -> list[str]:
    if type(seed) is not int or seed < 0:
        raise ScreenError("selection seed must be a nonnegative integer")
    ids = list(task_ids)
    if not ids or len(ids) != len(set(ids)):
        raise ScreenError("selection requires a nonempty list of unique task IDs")
    if type(count) is not int or count < 1 or count > len(ids):
        raise ScreenError("panel size must fit the unique source task IDs")
    for task_id in ids:
        _task_number(task_id)
    ranked = sorted(
        ids,
        key=lambda task_id: (
            hashlib.sha256(f"{seed}\0{task_id}".encode("utf-8")).digest(),
            _task_number(task_id),
        ),
    )
    selected = ranked[:count]
    return sorted(selected, key=_task_number)


def _text_summary(value: str) -> dict:
    encoded = _text_bytes(value, "text field")
    return {
        "sha256": sha256(encoded),
        "utf8_bytes": len(encoded),
        "characters": len(value),
        "line_count": len(value.splitlines()),
    }


def _input_rollup(records: dict[str, dict], field: str) -> dict:
    total_cases = 0
    arities = Counter()
    list_records = 0
    empty_object_ids = []
    for task_id, record in records.items():
        value = record[field]
        if type(value) is dict:
            empty_object_ids.append(task_id)
            continue
        list_records += 1
        total_cases += len(value)
        arities.update(len(case) for case in value)
    return {
        "list_records": list_records,
        "empty_object_record_ids": sorted(empty_object_ids, key=_task_number),
        "argument_vector_count": total_cases,
        "argument_arity_counts": {str(key): arities[key] for key in sorted(arities)},
    }


def _field_type_counts(records: dict[str, dict], field: str) -> dict[str, int]:
    counts = Counter(type(record[field]).__name__ for record in records.values())
    return {key: counts[key] for key in sorted(counts)}


def _source_audit(records: dict[str, dict]) -> dict:
    plus_types = Counter(type(record["plus_input"]).__name__ for record in records.values())
    prompt_example_count = sum(
        bool(re.search(r"\bassert\s+", record["prompt"], flags=re.IGNORECASE))
        for record in records.values()
    )
    nonfinite_tokens = [
        (task_id, path, token)
        for task_id, record in records.items()
        for path, token in _nonfinite_paths(record)
    ]
    return {
        "field_type_counts": {
            field: _field_type_counts(records, field)
            for field in sorted(REQUIRED_FIELDS)
        },
        "prompt_records_with_assertion_example_syntax": prompt_example_count,
        "base_input": _input_rollup(records, "base_input"),
        "plus_input": {
            "top_level_type_counts": {key: plus_types[key] for key in sorted(plus_types)},
            **_input_rollup(records, "plus_input"),
        },
        "nonstandard_json_numeric_tokens": {
            "record_ids": sorted({task_id for task_id, _, _ in nonfinite_tokens}, key=_task_number),
            "count": len(nonfinite_tokens),
            "token_counts": {
                token: sum(item_token == token for _, _, item_token in nonfinite_tokens)
                for token in sorted({item_token for _, _, item_token in nonfinite_tokens})
            },
            "locations_are_pinned_and_path_checked": True,
            "canonical_hash_representation": "tagged object with $pinned_source_numeric_token field",
        },
        "contract_field": {
            "all_values_are_opaque_strings": all(type(row["contract"]) is str for row in records.values()),
            "structured_pre_postcondition_objects": sum(type(row["contract"]) is dict for row in records.values()),
            "nonempty_records": sum(bool(row["contract"].strip()) for row in records.values()),
        },
        "assertion_field": {
            "all_values_are_opaque_strings": all(type(row["assertion"]) is str for row in records.values()),
            "structured_expected_output_objects": sum(type(row["assertion"]) is dict for row in records.values()),
            "nonempty_records": sum(bool(row["assertion"].strip()) for row in records.values()),
        },
    }


def build_manifest(
    compressed: bytes,
    license_bytes: bytes,
    seed: int = SELECTION_SEED,
    panel_size: int = PANEL_SIZE,
) -> dict:
    if type(license_bytes) is not bytes or len(license_bytes) != EXPECTED_LICENSE_BYTES:
        raise ScreenError("LICENSE byte count differs from the pinned source")
    if git_blob_sha1(license_bytes) != SOURCE_LICENSE_GIT_BLOB_SHA1:
        raise ScreenError("LICENSE Git blob identity differs from the pinned source")
    if sha256(license_bytes) != EXPECTED_LICENSE_SHA256:
        raise ScreenError("LICENSE SHA-256 differs from the pinned source")
    records, raw = parse_records(compressed)
    selected_ids = select_task_ids(records.keys(), seed=seed, count=panel_size)
    tasks = []
    for task_id in selected_ids:
        record = records[task_id]
        tasks.append(
            {
                "task_id": task_id,
                "entry_point": record["entry_point"],
                "prompt": _text_summary(record["prompt"]),
                "inputs": {
                    "base_input": _input_summary(record["base_input"], task_id, "base_input"),
                    "plus_input": _input_summary(record["plus_input"], task_id, "plus_input"),
                },
                "canonical_solution": _text_summary(record["canonical_solution"]),
                "contract": _text_summary(record["contract"]),
                "assertion": _text_summary(record["assertion"]),
                "atol": record["atol"],
                "requirements_review": {
                    "status": "human_adjudication_required",
                    "reason_codes": [
                        "natural_language_prompt_not_independently_adjudicated",
                        "contract_field_is_opaque_text",
                        "assertion_oracle_is_opaque_text",
                    ],
                },
            }
        )
    source_audit = _source_audit(records)
    anomaly_ids = [task_id for task_id in (NONFINITE_INPUT_TASK, EMPTY_PLUS_INPUT_TASK) if task_id in records]
    selected_anomaly_ids = [task_id for task_id in anomaly_ids if task_id in selected_ids]
    source_audit["sampling_frame_anomalies"] = {
        "records_retained_in_full_census": anomaly_ids,
        "nonfinite_infinity_token_count_at_Mbpp_404": (
            len(_nonfinite_paths(records[NONFINITE_INPUT_TASK]))
            if NONFINITE_INPUT_TASK in records
            else 0
        ),
        "empty_object_plus_input_task_ids": [
            task_id for task_id in anomaly_ids
            if type(records[task_id]["plus_input"]) is dict and not records[task_id]["plus_input"]
        ],
        "selected_panel_anomaly_ids": selected_anomaly_ids,
        "retained_but_unselected_ids": [task_id for task_id in anomaly_ids if task_id not in selected_ids],
        "membership_was_not_filtered_by_anomaly_status": True,
    }
    selected_all_vectors = all(
        type(records[task_id]["base_input"]) is list
        and type(records[task_id]["plus_input"]) is list
        and all(type(case) is list for case in records[task_id]["base_input"])
        and all(type(case) is list for case in records[task_id]["plus_input"])
        and not _nonfinite_paths(records[task_id]["base_input"])
        and not _nonfinite_paths(records[task_id]["plus_input"])
        for task_id in selected_ids
    )
    return {
        "schema_version": 1,
        "dataset": "MBPP+",
        "generator": "scripts/screen_mbppplus_panel.py",
        "screen_status": "exploratory source-relative metadata screen",
        "source": {
            "repository": SOURCE_REPOSITORY,
            "revision": SOURCE_COMMIT,
            "tree_sha1": SOURCE_TREE_SHA,
            "commit_url": COMMIT_URL,
            "data_blob_url": SOURCE_DATA_URL,
            "data_git_blob_sha1": SOURCE_DATA_GIT_BLOB_SHA1,
            "compressed_sha256": sha256(compressed),
            "compressed_bytes": len(compressed),
            "jsonl_sha256": sha256(raw),
            "jsonl_bytes": len(raw),
            "record_count": len(records),
            "fetch_integrity": {
                "transport": "HTTPS with certificate and hostname verification",
                "git_blob_identity_checked": True,
                "commit_signature_verified_by_github": False,
            },
        },
        "license": {
            "spdx_id": "Apache-2.0",
            "license_url": SOURCE_LICENSE_URL,
            "git_blob_sha1": SOURCE_LICENSE_GIT_BLOB_SHA1,
            "sha256": sha256(license_bytes),
            "bytes": len(license_bytes),
            "preserved_at": str(SOURCE_CACHE_RELATIVE / SOURCE_LICENSE_NAME),
        },
        "selection": {
            "seed": seed,
            "method": "rank IDs by SHA-256(UTF-8(seed + NUL + task_id)), take the first panel_size, then emit numeric task-ID order",
            "panel_count": len(tasks),
            "membership_inputs": ["fixed_seed", "task_id"],
            "depends_on_model_outputs": False,
            "depends_on_test_outcomes": False,
        },
        "source_audit": source_audit,
        "candidate_vector_api": {
            "selected_tasks_have_list_argument_vectors": selected_all_vectors,
            "input_vector_adapter": "structurally feasible from base_input and plus_input arrays",
            "structured_expected_outputs_available": False,
            "oracle_adapter": "requires a separately reviewed parser for opaque assertion strings or an authorized isolated execution protocol",
            "status": "input_vectors_feasible_oracle_adapter_required",
        },
        "content_policy": {
            "prompt_text_in_manifest": False,
            "canonical_solution_text_in_manifest": False,
            "contract_text_in_manifest": False,
            "assertion_or_test_text_in_manifest": False,
            "input_values_in_manifest": False,
            "text_fields_represented_by_sha256_and_utf8_lengths": True,
            "input_fields_represented_by_canonical_json_sha256_lengths_and_shapes": True,
        },
        "validation": {
            "dataset_code_executed": False,
            "dataset_code_imported": False,
            "dataset_tests_executed": False,
            "model_api_requests": 0,
            "candidate_code_executed": False,
            "formal_proof": False,
            "independent_requirement_adjudication": False,
            "benchmark_admission_claim": False,
        },
        "limitations": [
            "The prompt and assertion fields are source strings and do not establish independently reviewed requirements.",
            "The field named contract is opaque text rather than a structured precondition/postcondition object.",
            "Finite argument vectors do not by themselves supply a typed expected-output vector.",
            "Mbpp/404 has 15 nonstandard infinity input tokens. Mbpp/793 has an empty-object plus_input. Both remain in the census and neither is in this seed's selected panel.",
            "This screen makes no model-effectiveness, formal-verification, or population-risk claim.",
            "Training-data contamination is possible and MBPP+ must be reported as a separate benchmark family from HumanEval.",
        ],
        "tasks": tasks,
    }


def manifest_bytes(manifest: dict) -> bytes:
    return canonical_json_bytes(manifest) + b"\n"


def _check_path_components(path: Path, root: Path, allow_missing_final: bool) -> None:
    try:
        relative = path.relative_to(root)
    except ValueError as exc:
        raise ScreenError("path escapes the repository root") from exc
    current = root
    for index, part in enumerate(relative.parts):
        current = current / part
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError:
            if allow_missing_final and index == len(relative.parts) - 1:
                return
            raise ScreenError("required path component does not exist")
        if stat.S_ISLNK(mode):
            raise ScreenError("symlink path components are forbidden")
        if index < len(relative.parts) - 1 and not stat.S_ISDIR(mode):
            raise ScreenError("a parent path component is not a directory")
        if index == len(relative.parts) - 1 and not allow_missing_final and not stat.S_ISREG(mode):
            raise ScreenError("source path must be a regular file")
        if index == len(relative.parts) - 1 and allow_missing_final and not (
            stat.S_ISREG(mode) or stat.S_ISDIR(mode)
        ):
            raise ScreenError("output path has an unsupported file type")


def validate_paths(repo_root, gzip_path, license_path, output_path) -> tuple[Path, Path, Path, Path]:
    root = Path(repo_root).resolve(strict=True)
    expected_gzip = root / SOURCE_CACHE_RELATIVE / SOURCE_DATA_NAME
    expected_license = root / SOURCE_CACHE_RELATIVE / SOURCE_LICENSE_NAME
    expected_output = root / OUTPUT_RELATIVE
    paths = [Path(value).absolute() for value in (gzip_path, license_path, output_path)]
    if paths != [expected_gzip, expected_license, expected_output]:
        raise ScreenError("source and output paths must match the pinned repository layout")
    _check_path_components(paths[0], root, allow_missing_final=False)
    _check_path_components(paths[1], root, allow_missing_final=False)
    _check_path_components(paths[2], root, allow_missing_final=True)
    if not paths[2].parent.is_dir():
        raise ScreenError("manifest output directory must already exist")
    return root, paths[0], paths[1], paths[2]


def _read_bounded(path: Path, maximum: int) -> bytes:
    try:
        size = path.stat().st_size
        if size < 1 or size > maximum:
            raise ScreenError("source file size is outside its allowed range")
        with path.open("rb") as handle:
            data = handle.read(maximum + 1)
    except OSError as exc:
        raise ScreenError("source file could not be read") from exc
    if len(data) != size or len(data) > maximum:
        raise ScreenError("source file changed or exceeded its byte limit while reading")
    return data


def _publish_new_file(path: Path, data: bytes) -> None:
    if path.exists():
        try:
            existing = path.read_bytes()
            if existing == data:
                return
            existing_manifest = json.loads(existing.decode("utf-8"))
        except OSError as exc:
            raise ScreenError("existing output could not be checked") from exc
        except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
            raise ScreenError("existing output is not a valid generated manifest") from exc
        if (
            type(existing_manifest) is not dict
            or existing_manifest.get("dataset") != "MBPP+"
            or existing_manifest.get("schema_version") != 1
            or existing_manifest.get("source", {}).get("revision") != SOURCE_COMMIT
        ):
            raise ScreenError("refusing to overwrite an unrelated existing file")
        replace_existing = True
    else:
        replace_existing = False
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=path.parent, prefix=path.name + ".", suffix=".tmp", delete=False
        ) as handle:
            temporary_path = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if replace_existing:
            os.replace(temporary_path, path)
            temporary_path = None
        else:
            os.link(temporary_path, path)
            temporary_path.unlink()
            temporary_path = None
    except OSError as exc:
        if temporary_path is not None:
            try:
                temporary_path.unlink()
            except OSError:
                pass
        raise ScreenError("manifest publication failed") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    root = REPO_ROOT.resolve(strict=True)
    gzip_path = root / SOURCE_CACHE_RELATIVE / SOURCE_DATA_NAME
    license_path = root / SOURCE_CACHE_RELATIVE / SOURCE_LICENSE_NAME
    output_path = root / OUTPUT_RELATIVE
    try:
        _, gzip_path, license_path, output_path = validate_paths(
            root, gzip_path, license_path, output_path
        )
        compressed = _read_bounded(gzip_path, MAX_COMPRESSED_BYTES)
        license_bytes = _read_bounded(license_path, MAX_TEXT_FIELD_BYTES)
        manifest = build_manifest(compressed, license_bytes)
        encoded = manifest_bytes(manifest)
        _publish_new_file(output_path, encoded)
    except (ScreenError, OSError) as exc:
        print(f"MBPP+ screen failed: {exc}", file=sys.stderr)
        return 2
    print(f"Selected tasks: {manifest['selection']['panel_count']}")
    print(f"Source SHA-256: {manifest['source']['compressed_sha256']}")
    print(f"Manifest SHA-256: {sha256(encoded)}")
    print(f"Manifest: {output_path.relative_to(root)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
