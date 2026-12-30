#!/usr/bin/env python3
"""Validate a descriptive HumanEval requirements audit using local inert text."""

from __future__ import annotations

import argparse
import hashlib
import json
import keyword
import os
from pathlib import Path
import re
import stat
import sys
from typing import Iterable
import zlib


ROOT = Path(__file__).resolve().parents[1]
REVISION = "b9453e8f1865df0a0057a1383767caa400acfbcf"
GZIP_SHA256 = "b796127e635a67f93fb35c04f4cb03cf06f38c8072ee7cee8833d7bee06979ef"
JSONL_SHA256 = "1d49078ba3e2b196b9344535bef34a43021f038fad9561d6ee7c53450609a6a2"
LICENSE_SHA256 = "bcba3de214851cce46ed5af42d6698044616eeace887c3231bc7a20474ab639e"
MANIFEST_SHA256 = "f01f3b326a55cb0b5c0e192a1fcba70f381718c2fae241d79c0b068d946da383"
MAX_GZIP = 2 * 1024 * 1024
MAX_JSONL = 4 * 1024 * 1024
MAX_DOCUMENT = 512 * 1024
MAX_JSON_LINE = 256 * 1024
MAX_STRING = 128 * 1024
MAX_QUOTE = 200
TEXT_FIELDS = ("prompt", "canonical_solution", "test")
RECORD_FIELDS = frozenset({"task_id", "entry_point", *TEXT_FIELDS})
TASKS = (
    (5, "intersperse"), (6, "parse_nested_parens"),
    (7, "filter_by_substring"), (8, "sum_product"), (12, "longest"),
    (14, "all_prefixes"), (15, "string_sequence"), (18, "how_many_times"),
    (26, "remove_duplicates"), (29, "filter_by_prefix"), (33, "sort_third"),
    (37, "sort_even"), (40, "triples_sum_to_zero"), (43, "pairs_sum_to_zero"),
    (48, "is_palindrome"), (56, "correct_bracketing"), (58, "common"),
    (62, "derivative"),
)
DIMENSIONS = frozenset({"behavior", "inputs", "output", "empty", "ties_and_duplicates",
                        "exceptions", "mutation"})
FINDING_KINDS = frozenset({"wording", "boundary", "type", "exception", "test_coverage",
                           "test_binding", "example_consistency"})
CONDITIONS = frozenset({"no_contradiction_observed", "wording_clarified_by_example"})
GUARDS = {
    "dataset_code_executed": False,
    "dataset_code_imported": False,
    "runtime_built": False,
    "independent_intent_adjudication": False,
    "independent_oracle": False,
    "task_admission": False,
    "sandbox_demonstrated": False,
    "implementation_status": "blocked_pending_demonstrated_sandbox_capability",
    "pool_status": "proposals_only_pool_builder_owns_frozen_inputs",
}


class AuditError(ValueError):
    """Audit coverage or its binding to the pinned source is invalid."""


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise AuditError("duplicate JSON key")
        result[key] = value
    return result


def _constant(value: str) -> None:
    raise AuditError("nonfinite JSON constant")


def _float(value: str) -> None:
    raise AuditError("floating-point JSON numbers are outside the audit schema")


def parse_json(data: bytes | str) -> object:
    try:
        text = data.decode("utf-8") if isinstance(data, bytes) else data
        return json.loads(text, object_pairs_hook=_object, parse_constant=_constant, parse_float=_float)
    except AuditError:
        raise
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise AuditError("invalid UTF-8 JSON") from exc


def field_metadata(text: str) -> dict:
    encoded = text.encode("utf-8")
    return {"sha256": digest(encoded), "utf8_bytes": len(encoded), "characters": len(text)}


def parse_source(compressed: bytes) -> tuple[dict[str, dict], bytes]:
    """Decode bounded data without parsing, compiling, or executing Python source."""
    if type(compressed) is not bytes or not 0 < len(compressed) <= MAX_GZIP:
        raise AuditError("invalid compressed source size")
    try:
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        raw = decoder.decompress(compressed, MAX_JSONL + 1)
    except zlib.error as exc:
        raise AuditError("invalid gzip data or checksum") from exc
    if len(raw) > MAX_JSONL or decoder.unconsumed_tail:
        raise AuditError("decompressed source exceeds byte limit")
    if not decoder.eof or decoder.unused_data:
        raise AuditError("truncated gzip, trailing bytes, or multiple members")
    lines = raw.splitlines()
    if len(lines) != 164:
        raise AuditError("source must contain exactly 164 records")
    records = {}
    for line in lines:
        if not line or len(line) > MAX_JSON_LINE:
            raise AuditError("empty or oversized source record")
        row = parse_json(line)
        if type(row) is not dict or set(row) != RECORD_FIELDS:
            raise AuditError("invalid source record schema")
        for value in row.values():
            if type(value) is not str or not value or "\x00" in value:
                raise AuditError("source fields must be nonempty strings without NUL")
            try:
                encoded = value.encode("utf-8")
            except UnicodeError as exc:
                raise AuditError("invalid source Unicode") from exc
            if len(encoded) > MAX_STRING:
                raise AuditError("source field exceeds byte limit")
        identity = row["task_id"]
        match = re.fullmatch(r"HumanEval/(0|[1-9][0-9]{0,2})", identity)
        if not match or int(match.group(1)) >= 164:
            raise AuditError("invalid task ID")
        if identity in records:
            raise AuditError("duplicate source task ID")
        entry = row["entry_point"]
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", entry) or keyword.iskeyword(entry):
            raise AuditError("invalid entry point")
        records[identity] = row
    if set(records) != {f"HumanEval/{i}" for i in range(164)}:
        raise AuditError("incomplete source identity coverage")
    for number, entry in TASKS:
        if records[f"HumanEval/{number}"]["entry_point"] != entry:
            raise AuditError("selected source entry point mismatch")
    return records, raw


def parse_document(document: bytes) -> dict:
    if type(document) is not bytes or not 0 < len(document) <= MAX_DOCUMENT:
        raise AuditError("invalid audit document size")
    try:
        text = document.decode("utf-8")
    except UnicodeError as exc:
        raise AuditError("audit document is not UTF-8") from exc
    blocks = re.findall(r"^```json[ \t]*\n(.*?)^```[ \t]*$", text, re.MULTILINE | re.DOTALL)
    if len(blocks) != 1:
        raise AuditError("audit must contain exactly one fenced JSON object")
    result = parse_json(blocks[0])
    if type(result) is not dict:
        raise AuditError("audit JSON must be an object")
    return result


def _text(value: object, label: str) -> None:
    if type(value) is not str or not value.strip() or len(value) > 3000:
        raise AuditError(f"missing or invalid {label}")
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        raise AuditError(f"invalid Unicode in {label}") from exc


def _text_list(value: object, label: str, minimum: int = 1) -> None:
    if type(value) is not list or not minimum <= len(value) <= 30:
        raise AuditError(f"missing or invalid {label}")
    for item in value:
        _text(item, label)
    if len(set(value)) != len(value):
        raise AuditError(f"duplicate {label}")


def _evidence(task: dict, row: dict) -> set[str]:
    evidence = task.get("evidence")
    if type(evidence) is not list or not 3 <= len(evidence) <= 16:
        raise AuditError("each task needs short evidence from all three source fields")
    ids = set()
    fields = set()
    for item in evidence:
        if type(item) is not dict or set(item) != {"id", "field", "quote"}:
            raise AuditError("invalid evidence schema")
        identity, field, quote = item["id"], item["field"], item["quote"]
        if type(identity) is not str or not re.fullmatch(r"[pct][1-9][0-9]?", identity) or identity in ids:
            raise AuditError("invalid or duplicate evidence ID")
        if type(field) is not str or field not in TEXT_FIELDS:
            raise AuditError("invalid evidence source field")
        if type(quote) is not str or not quote.strip() or len(quote) > MAX_QUOTE:
            raise AuditError("evidence excerpt must be short verbatim text")
        if quote not in row[field]:
            raise AuditError("evidence excerpt is absent from its pinned source field")
        ids.add(identity)
        fields.add(field)
    if fields != set(TEXT_FIELDS):
        raise AuditError("evidence coverage must include prompt, canonical solution, and tests")
    return ids


def _validate_task(task: dict, row: dict) -> None:
    required = {"task_id", "entry_point", "provenance", "evidence", "requirements",
                "example_consistency", "findings", "visible_checks", "input_pool_proposal"}
    if set(task) != required:
        raise AuditError("invalid task audit schema")
    if task["entry_point"] != row["entry_point"]:
        raise AuditError("audit entry point differs from source")
    expected = {field: field_metadata(row[field]) for field in TEXT_FIELDS}
    if task["provenance"] != expected:
        raise AuditError("task source digest or length mismatch")
    for metadata in task["provenance"].values():
        if any(type(metadata[key]) is not int for key in ("utf8_bytes", "characters")):
            raise AuditError("source lengths must be exact integers")
    evidence_ids = _evidence(task, row)
    requirements = task["requirements"]
    if type(requirements) is not dict or set(requirements) != DIMENSIONS:
        raise AuditError("incomplete requirement dimensions")
    for value in requirements.values():
        _text(value, "requirement inspection")
    consistency = task["example_consistency"]
    if type(consistency) is not dict or set(consistency) != {"status", "assessment"}:
        raise AuditError("invalid example consistency schema")
    if type(consistency["status"]) is not str or consistency["status"] not in CONDITIONS:
        raise AuditError("invalid example consistency status")
    _text(consistency["assessment"], "example consistency assessment")
    findings = task["findings"]
    if type(findings) is not list or not 1 <= len(findings) <= 12:
        raise AuditError("each task needs descriptive findings")
    for finding in findings:
        if type(finding) is not dict or set(finding) != {"kind", "observation", "evidence_ids", "recommendation"}:
            raise AuditError("invalid finding schema")
        if type(finding["kind"]) is not str or finding["kind"] not in FINDING_KINDS:
            raise AuditError("invalid finding kind")
        _text(finding["observation"], "finding observation")
        _text(finding["recommendation"], "finding recommendation")
        refs = finding["evidence_ids"]
        _text_list(refs, "finding evidence references")
        if not set(refs) <= evidence_ids:
            raise AuditError("finding references unknown source evidence")
    visible = task["visible_checks"]
    if type(visible) is not list or not visible:
        raise AuditError("missing visible prompt checks")
    actual = re.findall(r"^[ \t]*>>>[ \t]+(.+)$", row["prompt"], re.MULTILINE)
    if visible != actual:
        raise AuditError("visible checks must exactly cover prompt example calls in order")
    plan = task["input_pool_proposal"]
    if type(plan) is not dict or set(plan) != {"status", "primary_domain", "bounds", "strata", "sensitivity", "policy"}:
        raise AuditError("invalid pool proposal schema")
    if plan["status"] != "proposal_only":
        raise AuditError("audit cannot declare a frozen input pool")
    for key in ("primary_domain", "bounds", "policy"):
        _text(plan[key], "pool " + key)
    for key in ("strata", "sensitivity"):
        _text_list(plan[key], "pool " + key, minimum=2 if key == "strata" else 1)


def validate_audit(audit: dict, compressed: bytes, license_bytes: bytes,
                   manifest_bytes: bytes) -> dict:
    """Validate text provenance and coverage without adjudicating semantic truth."""
    if digest(compressed) != GZIP_SHA256:
        raise AuditError("gzip SHA-256 differs from pinned source")
    if digest(license_bytes) != LICENSE_SHA256:
        raise AuditError("LICENSE SHA-256 differs from pinned source")
    if digest(manifest_bytes) != MANIFEST_SHA256:
        raise AuditError("panel manifest changed from the fixed implementation")
    records, raw = parse_source(compressed)
    if digest(raw) != JSONL_SHA256:
        raise AuditError("JSONL SHA-256 differs from pinned source")
    manifest = parse_json(manifest_bytes)
    if type(manifest) is not dict:
        raise AuditError("invalid panel manifest")
    expected_tasks = []
    for number, entry in TASKS:
        identity = f"HumanEval/{number}"
        row = records[identity]
        expected_tasks.append({"task_id": identity, "entry_point": entry,
                               **{field: field_metadata(row[field]) for field in TEXT_FIELDS}})
    if manifest.get("tasks") != expected_tasks:
        raise AuditError("fixed panel task metadata differs from the source")
    if type(audit) is not dict or set(audit) != {"schema_version", "method", "source", "guards", "tasks"}:
        raise AuditError("invalid audit schema")
    if type(audit["schema_version"]) is not int or audit["schema_version"] != 1:
        raise AuditError("invalid audit schema version")
    if audit["method"] != "descriptive inspection of pinned source text":
        raise AuditError("audit method must remain descriptive source inspection")
    if type(audit["guards"]) is not dict or set(audit["guards"]) != set(GUARDS):
        raise AuditError("invalid audit claim boundaries")
    for key, value in GUARDS.items():
        if type(audit["guards"][key]) is not type(value) or audit["guards"][key] != value:
            raise AuditError("audit cannot claim execution, independent adjudication, or sandbox readiness")
    expected_source = {
        "repository": "openai/human-eval", "revision": REVISION,
        "gzip_sha256": GZIP_SHA256, "jsonl_sha256": JSONL_SHA256,
        "license_sha256": LICENSE_SHA256, "panel_manifest_sha256": MANIFEST_SHA256,
        "record_count": 164,
    }
    if audit["source"] != expected_source:
        raise AuditError("audit source provenance differs from pinned source")
    tasks = audit["tasks"]
    if type(tasks) is not list or len(tasks) != len(TASKS) or any(type(task) is not dict for task in tasks):
        raise AuditError("audit must cover all 18 selected tasks")
    if [task.get("task_id") for task in tasks] != [row["task_id"] for row in expected_tasks]:
        raise AuditError("audit IDs must exactly match the ordered fixed panel")
    for task in tasks:
        _validate_task(task, records[task["task_id"]])
    return {
        "status": "validated_source_binding_and_coverage",
        "tasks": len(tasks), "source_fields": 3 * len(tasks),
        "verbatim_excerpts": sum(len(task["evidence"]) for task in tasks),
        "visible_prompt_checks": sum(len(task["visible_checks"]) for task in tasks),
        "independent_oracle": False, "dataset_code_executed": False,
        "implementation_status": GUARDS["implementation_status"],
    }


def read_local(value: str | Path, limit: int) -> bytes:
    text = os.fspath(value)
    if not text or "\\" in text or "\x00" in text:
        raise AuditError("unsafe local path")
    path = Path(text)
    if any(part == ".." or part.casefold() == "private-api" or part.casefold().startswith(".env")
           for part in path.parts):
        raise AuditError("forbidden or traversing local path")
    path = Path(os.path.abspath(path))
    for component in (*reversed(path.parents), path):
        if component.is_symlink():
            raise AuditError("symlink paths are disabled")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                raise AuditError("local input must be a bounded regular file")
            data = stream.read(limit + 1)
            if len(data) > limit:
                raise AuditError("local input exceeds byte limit")
            return data
    except OSError as exc:
        raise AuditError("cannot read required local input") from exc


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    cache = ROOT / "runs/humaneval" / REVISION
    parser.add_argument("--audit", default=str(ROOT / "docs/HUMANEVAL_REQUIREMENT_AUDIT_2026-12-27.md"))
    parser.add_argument("--source-gzip", default=str(cache / "HumanEval.jsonl.gz"))
    parser.add_argument("--license-file", default=str(cache / "LICENSE"))
    parser.add_argument("--manifest", default=str(ROOT / "data/external_control/humaneval_panel_manifest.json"))
    parser.add_argument("--json", action="store_true", help="print the validation summary as JSON")
    args = parser.parse_args(argv)
    try:
        audit = parse_document(read_local(args.audit, MAX_DOCUMENT))
        summary = validate_audit(audit, read_local(args.source_gzip, MAX_GZIP),
                                 read_local(args.license_file, 16 * 1024),
                                 read_local(args.manifest, MAX_DOCUMENT))
    except (AuditError, OSError) as exc:
        print(f"HumanEval requirement audit failed. {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True, allow_nan=False))
    else:
        print(f"Validated source binding and coverage for {summary['tasks']} tasks, "
              f"{summary['verbatim_excerpts']} excerpts, and "
              f"{summary['visible_prompt_checks']} visible prompt checks.")
        print("Descriptive source inspection only. Implementation remains blocked pending demonstrated sandbox capability.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
