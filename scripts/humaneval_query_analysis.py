#!/usr/bin/env python3
"""Freeze and score HumanEval query policies from separated inert JSON files.

This tool never executes candidate, reference, test, or dataset code. Its
``freeze`` stage reads only candidate outcomes and visible-example statuses.
The separate ``score`` stage also reads reference outcomes, recomputes the
frozen choices, and rejects a freeze artifact that does not match the
candidate file. It is an analysis adapter, not a Python-code sandbox.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import run_humaneval_panel
from ucode.functional_query_study import freeze_study, frozen_snapshot, score_study
from ucode.query_baselines import Candidate, CandidatePanel


POOL_PATH = ROOT / "data/external_control/humaneval_query_pool_v2_1.json"
POOL_SHA256 = "2316c6765f9c1fb8ca2a6405633e4156e4b877cc139cc28c2f069a6e3e93c516"
SOURCE_COMMIT = "b9453e8f1865df0a0057a1383767caa400acfbcf"
SEED = 20271227
MAX_CANDIDATE_FILE_BYTES = 128 * 1024 * 1024
MAX_TRUTH_FILE_BYTES = 64 * 1024 * 1024
MAX_OUTCOME_BYTES = 64 * 1024
MAX_CANDIDATES_PER_TASK = 1_000
MAX_CANDIDATES_TOTAL = 5_000
ELIGIBLE_STATUSES = {
    "candidate_status": "completed",
    "parse_status": "valid",
    "visible_examples_status": "pass",
}
CANDIDATE_STATUSES = {"completed", "provider_failed", "not_generated", "interrupted"}
PARSE_STATUSES = {"valid", "invalid", "not_applicable"}
VISIBLE_STATUSES = {"pass", "fail", "not_run"}


class AnalysisError(ValueError):
    """A bounded input, binding, or stage-separation error."""


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise AnalysisError("duplicate JSON object key")
        result[key] = value
    return result


def _read_json(path: Path, maximum: int) -> tuple[Any, bytes]:
    descriptor = None
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags)
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise AnalysisError("analysis input must be a regular file")
        if metadata.st_size <= 0 or metadata.st_size > maximum:
            raise AnalysisError("analysis input is empty or exceeds its size limit")
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = None
            raw = stream.read(maximum + 1)
    except OSError as exc:
        raise AnalysisError("analysis input could not be read") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
    if not raw or len(raw) > maximum:
        raise AnalysisError("analysis input is empty or exceeds its size limit")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                           parse_constant=lambda _: (_ for _ in ()).throw(AnalysisError("nonfinite JSON is forbidden")))
    except AnalysisError:
        raise
    except (UnicodeError, json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise AnalysisError("analysis input is malformed UTF-8 or JSON") from exc
    return value, raw


def _canonical_bytes(value: Any) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise AnalysisError("analysis value cannot be canonically serialized") from exc


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _outcome(value: object, label: str) -> str:
    if type(value) is not str or not value:
        raise AnalysisError(f"{label} must be a nonempty canonical JSON string")
    encoded = value.encode("utf-8")
    if len(encoded) > MAX_OUTCOME_BYTES:
        raise AnalysisError(f"{label} exceeds the outcome byte limit")
    try:
        parsed = json.loads(value, object_pairs_hook=_unique_object,
                            parse_constant=lambda _: (_ for _ in ()).throw(AnalysisError("nonfinite outcome JSON is forbidden")))
    except AnalysisError:
        raise
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise AnalysisError(f"{label} must contain one JSON outcome") from exc
    canonical = _canonical_bytes(parsed).decode("utf-8")
    if canonical != value:
        raise AnalysisError(f"{label} must use canonical JSON encoding")
    return value


def load_pool() -> dict[str, dict]:
    """Validate the frozen v2.1 frame against the pinned local source."""
    panel = run_humaneval_panel.load_panel("v2.1")
    if panel.pool_sha256 != POOL_SHA256 or panel.source["commit"] != SOURCE_COMMIT:
        raise AnalysisError("HumanEval source or pool binding differs from the pin")
    pool, raw = _read_json(POOL_PATH, 8 * 1024 * 1024)
    if _digest(raw) != POOL_SHA256 or type(pool) is not dict or pool.get("frame_version") != "2.1":
        raise AnalysisError("HumanEval v2.1 pool failed its content pin")
    tasks = pool.get("tasks")
    if type(tasks) is not list or len(tasks) != 18:
        raise AnalysisError("HumanEval v2.1 task frame has an invalid shape")
    result = {}
    for task in tasks:
        if type(task) is not dict or type(task.get("task_id")) is not str:
            raise AnalysisError("HumanEval pool contains an invalid task record")
        inputs = task.get("query_inputs")
        if type(inputs) is not list or not inputs or len(inputs) > 128:
            raise AnalysisError("HumanEval pool task has an invalid query frame")
        ids = []
        for item in inputs:
            if type(item) is not dict or type(item.get("input_id")) is not int or type(item.get("args")) is not list:
                raise AnalysisError("HumanEval pool input has an invalid schema")
            ids.append(item["input_id"])
        if ids != list(range(len(ids))) or task["task_id"] in result:
            raise AnalysisError("HumanEval pool input IDs or task IDs are not canonical")
        result[task["task_id"]] = tuple(ids)
    if tuple(result) != tuple(f"HumanEval/{number}" for number in run_humaneval_panel.TASK_NUMBERS):
        raise AnalysisError("HumanEval pool task order differs from the frozen panel")
    return result


def _validate_candidates(value: object, pool: dict[str, tuple[int, ...]]) -> tuple[dict, dict[str, CandidatePanel], dict[str, dict[str, int]]]:
    if type(value) is not dict or set(value) != {"schema_version", "dataset", "source_commit", "pool_sha256", "execution_manifest_sha256", "tasks"}:
        raise AnalysisError("candidate file must contain exactly the registered top-level fields")
    if type(value["schema_version"]) is not int or value["schema_version"] != 1 or value["dataset"] != "HumanEval" or value["source_commit"] != SOURCE_COMMIT or value["pool_sha256"] != POOL_SHA256:
        raise AnalysisError("candidate file is bound to a different dataset or input frame")
    execution_digest = value["execution_manifest_sha256"]
    if type(execution_digest) is not str or re.fullmatch(r"[0-9a-f]{64}", execution_digest) is None:
        raise AnalysisError("execution_manifest_sha256 must be a lowercase SHA-256 digest")
    rows = value["tasks"]
    if type(rows) is not list or [row.get("task_id") if type(row) is dict else None for row in rows] != list(pool):
        raise AnalysisError("candidate task rows must match the exact frozen task order")
    panels: dict[str, CandidatePanel] = {}
    counts = {}
    total_candidates = 0
    for task_row in rows:
        task_id = task_row["task_id"]
        if set(task_row) != {"task_id", "candidates"} or type(task_row["candidates"]) is not list:
            raise AnalysisError("candidate task record has unexpected fields")
        if len(task_row["candidates"]) > MAX_CANDIDATES_PER_TASK:
            raise AnalysisError("candidate task exceeds the per-task candidate limit")
        total_candidates += len(task_row["candidates"])
        if total_candidates > MAX_CANDIDATES_TOTAL:
            raise AnalysisError("candidate panel exceeds the total candidate limit")
        candidates = []
        task_counts = {"assigned": len(task_row["candidates"]), "eligible": 0}
        seen_ids = set()
        for candidate in task_row["candidates"]:
            required = {"candidate_id", "candidate_status", "parse_status", "visible_examples_status", "query_outcomes"}
            if type(candidate) is not dict or set(candidate) != required:
                raise AnalysisError("candidate record has an invalid or unexpected schema")
            candidate_id = candidate["candidate_id"]
            if type(candidate_id) is not str or not candidate_id or len(candidate_id.encode("utf-8")) > 256 or candidate_id in seen_ids:
                raise AnalysisError("candidate IDs must be unique, nonempty, and bounded per task")
            seen_ids.add(candidate_id)
            if (type(candidate["candidate_status"]) is not str
                    or type(candidate["parse_status"]) is not str
                    or type(candidate["visible_examples_status"]) is not str
                    or candidate["candidate_status"] not in CANDIDATE_STATUSES
                    or candidate["parse_status"] not in PARSE_STATUSES
                    or candidate["visible_examples_status"] not in VISIBLE_STATUSES):
                raise AnalysisError("candidate has an unknown fixed status value")
            eligible = all(candidate[key] == status for key, status in ELIGIBLE_STATUSES.items())
            outputs = candidate["query_outcomes"]
            if eligible:
                if type(outputs) is not list or len(outputs) != len(pool[task_id]):
                    raise AnalysisError("eligible candidate must have one outcome for every query input")
                values = []
                for expected_id, row in enumerate(outputs):
                    if (type(row) is not dict or set(row) != {"input_id", "outcome"}
                            or type(row["input_id"]) is not int or row["input_id"] != expected_id):
                        raise AnalysisError("candidate outcomes must follow exact input-ID order")
                    values.append(_outcome(row["outcome"], "candidate outcome"))
                candidates.append(Candidate(candidate_id, tuple(values)))
                task_counts["eligible"] += 1
            elif outputs != []:
                raise AnalysisError("ineligible candidate must have an empty query_outcomes list")
        panels[task_id] = CandidatePanel(pool[task_id], tuple(candidates))
        counts[task_id] = task_counts
    return value, panels, counts


def freeze_file(candidate_path: Path, output_path: Path) -> dict:
    pool = load_pool()
    candidate_value, candidate_raw = _read_json(candidate_path, MAX_CANDIDATE_FILE_BYTES)
    candidate_value, panels, counts = _validate_candidates(candidate_value, pool)
    frozen = freeze_study(panels, seed=SEED)
    snapshot = frozen_snapshot(frozen)
    artifact = {
        "schema": "ucode.humaneval-query-freeze.v1",
        "dataset": "HumanEval",
        "source_commit": SOURCE_COMMIT,
        "pool_sha256": POOL_SHA256,
        "candidate_file_sha256": _digest(candidate_raw),
        "execution_manifest_sha256": candidate_value["execution_manifest_sha256"],
        "selection_seed": SEED,
        "eligibility_rule": ELIGIBLE_STATUSES,
        "failure_accounting": counts,
        "snapshot": snapshot,
        "candidate_code_executed_by_this_tool": False,
        "oracle_labels_read_by_this_stage": False,
    }
    _publish_new(output_path, _canonical_bytes(artifact) + b"\n")
    return {"status": "frozen", "freeze_sha256": _digest(_canonical_bytes(artifact) + b"\n"),
            "snapshot_digest": snapshot["digest"], "tasks": len(pool),
            "eligible_candidates": sum(item["eligible"] for item in counts.values()),
            "oracle_labels_read": False}


def _validate_truth(value: object, pool: dict[str, tuple[int, ...]]) -> dict[str, dict[int, str]]:
    if type(value) is not dict or set(value) != {"schema_version", "dataset", "source_commit", "pool_sha256", "tasks"}:
        raise AnalysisError("truth file must contain exactly the registered top-level fields")
    if type(value["schema_version"]) is not int or value["schema_version"] != 1 or value["dataset"] != "HumanEval" or value["source_commit"] != SOURCE_COMMIT or value["pool_sha256"] != POOL_SHA256:
        raise AnalysisError("truth file is bound to a different dataset or input frame")
    rows = value["tasks"]
    if type(rows) is not list or [row.get("task_id") if type(row) is dict else None for row in rows] != list(pool):
        raise AnalysisError("truth task rows must match the exact frozen task order")
    truth = {}
    for task_row in rows:
        if set(task_row) != {"task_id", "query_outcomes"} or type(task_row["query_outcomes"]) is not list:
            raise AnalysisError("truth task record has an invalid schema")
        outcomes = {}
        if len(task_row["query_outcomes"]) != len(pool[task_row["task_id"]]):
            raise AnalysisError("truth must cover each query input exactly once per task")
        for expected_id, row in enumerate(task_row["query_outcomes"]):
            if type(row) is not dict or set(row) != {"input_id", "outcome"} or type(row["input_id"]) is not int or row["input_id"] != expected_id:
                raise AnalysisError("truth outcomes must follow exact input-ID order")
            outcomes[expected_id] = _outcome(row["outcome"], "reference outcome")
        truth[task_row["task_id"]] = outcomes
    return truth


def score_files(candidate_path: Path, freeze_path: Path, truth_path: Path, output_path: Path) -> dict:
    pool = load_pool()
    candidate_value, candidate_raw = _read_json(candidate_path, MAX_CANDIDATE_FILE_BYTES)
    candidate_value, panels, counts = _validate_candidates(candidate_value, pool)
    freeze_value, freeze_raw = _read_json(freeze_path, 128 * 1024 * 1024)
    expected_freeze_fields = {
        "schema", "dataset", "source_commit", "pool_sha256", "candidate_file_sha256",
        "execution_manifest_sha256", "selection_seed", "eligibility_rule",
        "failure_accounting", "snapshot", "candidate_code_executed_by_this_tool",
        "oracle_labels_read_by_this_stage",
    }
    if (type(freeze_value) is not dict or set(freeze_value) != expected_freeze_fields
            or freeze_value.get("schema") != "ucode.humaneval-query-freeze.v1"):
        raise AnalysisError("freeze artifact schema is invalid")
    if freeze_raw != _canonical_bytes(freeze_value) + b"\n":
        raise AnalysisError("freeze artifact must use the canonical serialized form")
    if (freeze_value.get("dataset") != "HumanEval"
            or freeze_value.get("source_commit") != SOURCE_COMMIT
            or freeze_value.get("candidate_code_executed_by_this_tool") is not False
            or freeze_value.get("oracle_labels_read_by_this_stage") is not False
            or freeze_value.get("eligibility_rule") != ELIGIBLE_STATUSES):
        raise AnalysisError("freeze artifact metadata or stage-separation claims are invalid")
    if freeze_value.get("candidate_file_sha256") != _digest(candidate_raw):
        raise AnalysisError("candidate file differs from the one used to freeze queries")
    if freeze_value.get("execution_manifest_sha256") != candidate_value["execution_manifest_sha256"]:
        raise AnalysisError("freeze artifact execution-manifest binding differs from candidates")
    if freeze_value.get("pool_sha256") != POOL_SHA256 or freeze_value.get("selection_seed") != SEED:
        raise AnalysisError("freeze artifact uses a different pool or selection seed")
    frozen = freeze_study(panels, seed=SEED)
    snapshot = frozen_snapshot(frozen)
    if freeze_value.get("snapshot") != snapshot or freeze_value.get("failure_accounting") != counts:
        raise AnalysisError("frozen query choices do not match the candidate outcomes")
    truth_value, truth_raw = _read_json(truth_path, MAX_TRUTH_FILE_BYTES)
    truth = _validate_truth(truth_value, pool)
    result = score_study(frozen, truth)
    artifact = {
        "schema": "ucode.humaneval-query-score.v1",
        "dataset": "HumanEval",
        "source_commit": SOURCE_COMMIT,
        "pool_sha256": POOL_SHA256,
        "candidate_file_sha256": _digest(candidate_raw),
        "freeze_file_sha256": _digest(freeze_raw),
        "freeze_snapshot_digest": snapshot["digest"],
        "truth_file_sha256": _digest(truth_raw),
        "execution_manifest_sha256": candidate_value["execution_manifest_sha256"],
        "selection_seed": SEED,
        "failure_accounting": counts,
        "result": result,
        "interpretation": "exact finite expectations on this frozen, source-relative panel; no population estimate or formal-proof claim",
        "candidate_code_executed_by_this_tool": False,
        "oracle_labels_read_by_this_stage": True,
    }
    _publish_new(output_path, _canonical_bytes(artifact) + b"\n")
    return {"status": "scored", "score_sha256": _digest(_canonical_bytes(artifact) + b"\n"),
            "freeze_snapshot_digest": snapshot["digest"], "truth_file_sha256": _digest(truth_raw),
            "tasks": len(pool), "candidate_code_executed": False}


def _publish_new(path: Path, data: bytes) -> None:
    if path.exists() or path.is_symlink():
        if path.is_file() and not path.is_symlink() and path.read_bytes() == data:
            return
        raise AnalysisError("refusing to overwrite an existing or redirected output")
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError as exc:
        raise AnalysisError("output publication failed") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    freeze = commands.add_parser("freeze", help="freeze queries from candidate outcomes only")
    freeze.add_argument("--candidates", type=Path, required=True)
    freeze.add_argument("--output", type=Path, required=True)
    score = commands.add_parser("score", help="score a matching freeze against separated reference outcomes")
    score.add_argument("--candidates", type=Path, required=True)
    score.add_argument("--freeze", type=Path, required=True)
    score.add_argument("--truth", type=Path, required=True)
    score.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        report = (freeze_file(args.candidates, args.output) if args.command == "freeze"
                  else score_files(args.candidates, args.freeze, args.truth, args.output))
    except (AnalysisError, OSError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, sort_keys=True))
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
