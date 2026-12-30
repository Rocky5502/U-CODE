#!/usr/bin/env python3
"""Validate pinned DafnyBench metadata and write a source-free pilot manifest."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import sys
import urllib.request
import zipfile
from collections import defaultdict
from pathlib import PurePosixPath
from typing import Iterable


SOURCE_REPOSITORY = "sun-wendy/DafnyBench"
SOURCE_COMMIT = "0cd28feed9cd0179b07fdb9d002f8c39063658e4"
SOURCE_URL = f"https://codeload.github.com/{SOURCE_REPOSITORY}/zip/{SOURCE_COMMIT}"
EXPECTED_TASKS = 782
MAX_PANEL = 60
PANEL_SEED = "ucode-dafnybench-pilot-v1"
DATASET_ROOT = "DafnyBench/dataset"
HINTS_METADATA = "DafnyBench/metadata/hints_removed_metadata.csv"
GROUND_TRUTH_METADATA = "DafnyBench/metadata/ground_truth_metadata.csv"
BUNDLED_SOURCE_RECORDS = "DafnyBench/test.json"


class PreflightError(ValueError):
    """Raised when a local archive fails the pinned source preflight."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_member_name(name: str) -> tuple[str, ...]:
    """Return normalized ZIP path components or reject unsafe names."""
    if not name or "\\" in name or name.startswith("/"):
        raise PreflightError(f"unsafe ZIP member path: {name!r}")
    if re.match(r"^[A-Za-z]:", name):
        raise PreflightError(f"drive-qualified ZIP member path: {name!r}")
    trimmed = name[:-1] if name.endswith("/") else name
    parts = trimmed.split("/")
    if not trimmed or any(part in ("", ".", "..") for part in parts):
        raise PreflightError(f"unsafe ZIP member path: {name!r}")
    if PurePosixPath(name).is_absolute():
        raise PreflightError(f"absolute ZIP member path: {name!r}")
    return tuple(parts)


def _read_archive(source_zip: str) -> tuple[str, dict[str, bytes], str]:
    try:
        with open(source_zip, "rb") as stream:
            archive_bytes = stream.read()
        with zipfile.ZipFile(source_zip) as archive:
            files: dict[str, bytes] = {}
            root_names: set[str] = set()
            for info in archive.infolist():
                components = _safe_member_name(info.filename)
                mode = (info.external_attr >> 16) & 0xFFFF
                if mode and (mode & 0o170000) == 0o120000:
                    raise PreflightError(f"symbolic link in ZIP: {info.filename}")
                if info.flag_bits & 0x1:
                    raise PreflightError(f"encrypted ZIP member: {info.filename}")
                root_names.add(components[0])
                if info.is_dir():
                    continue
                normalized = "/".join(components)
                if normalized in files:
                    raise PreflightError(f"duplicate ZIP member: {normalized}")
                files[normalized] = archive.read(info)
    except PreflightError:
        raise
    except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
        raise PreflightError(f"cannot read source ZIP: {exc}") from exc

    if len(root_names) != 1:
        raise PreflightError("archive must contain exactly one top-level directory")
    root = next(iter(root_names))
    if root != f"DafnyBench-{SOURCE_COMMIT}":
        raise PreflightError("archive directory does not match the pinned commit")
    return root, files, sha256(archive_bytes)


def _read_metadata(files: dict[str, bytes], path: str, label: str) -> list[dict[str, str]]:
    try:
        text = files[path].decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text, newline=""))
        required = {"test_ID", "test_file"}
        if label == "hints_removed":
            required.add("verifies_without_hints")
        if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
            raise PreflightError(f"{label} metadata has an invalid header")
        rows = list(reader)
    except KeyError:
        raise PreflightError(f"missing required metadata path: {path}") from None
    except (UnicodeError, csv.Error) as exc:
        raise PreflightError(f"cannot parse {label} metadata: {exc}") from exc
    if len(rows) != EXPECTED_TASKS:
        raise PreflightError(f"{label} metadata has {len(rows)} rows, expected {EXPECTED_TASKS}")

    ids: set[str] = set()
    filenames: set[str] = set()
    for row in rows:
        task_id = row.get("test_ID", "")
        filename = row.get("test_file", "")
        if not re.fullmatch(r"\d{3}", task_id):
            raise PreflightError(f"invalid {label} task ID")
        if task_id in ids or filename in filenames:
            raise PreflightError(f"duplicate {label} task ID or filename")
        if not filename or PurePosixPath(filename).name != filename or "\\" in filename:
            raise PreflightError(f"unsafe {label} task filename")
        ids.add(task_id)
        filenames.add(filename)
    return rows


def filename_prefix(filename: str) -> str:
    """Derive a provisional source label from the archive's flattened name."""
    stem = PurePosixPath(filename).stem
    stem = re.sub(r"_no_hints$", "", stem)
    if "_tmp_" in stem:
        prefix = stem.split("_tmp_", 1)[0]
    else:
        prefix = stem.split("_", 1)[0]
    return prefix.casefold() or stem.casefold()


def paired_ground_truth_filename(hints_filename: str) -> str:
    """Normalize only the terminal suffix used by the pinned release."""
    suffix = "_no_hints.dfy"
    if not hints_filename.endswith(suffix):
        raise PreflightError("hints-removed filename lacks the expected terminal suffix")
    return hints_filename[:-len(suffix)] + ".dfy"


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _bundled_source_records(data: bytes) -> dict[str, dict[str, str]]:
    try:
        rows = json.loads(data.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise PreflightError("cannot parse bundled source records") from exc
    if not isinstance(rows, list) or len(rows) != EXPECTED_TASKS:
        raise PreflightError("bundled source records have an invalid row count")
    by_name: dict[str, dict[str, str]] = {}
    ids: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or any(
            not isinstance(row.get(field), str)
            for field in ("test_ID", "test_file", "ground_truth", "hints_removed")
        ):
            raise PreflightError("invalid bundled source record")
        name, task_id = row["test_file"], row["test_ID"]
        if (
            not re.fullmatch(r"\d{3}", task_id)
            or not name.endswith(".dfy")
            or PurePosixPath(name).name != name
            or "\\" in name
            or name in by_name or task_id in ids
        ):
            raise PreflightError("invalid or duplicate bundled source identity")
        ids.add(task_id)
        by_name[name] = row
    return by_name


def _rank(seed: str, value: str) -> str:
    return sha256(f"{seed}\0{value}".encode("utf-8"))


def _select_panel(candidates: list[dict[str, str]], limit: int) -> list[dict[str, str]]:
    """Select one hash-ranked task per provisional group before any repeats."""
    by_group: dict[str, list[dict[str, str]]] = defaultdict(list)
    for item in candidates:
        by_group[item["provisional_group"]].append(item)
    for group in by_group:
        by_group[group].sort(key=lambda x: (_rank(PANEL_SEED, x["task_id"]), x["task_id"]))
    group_order = sorted(by_group, key=lambda group: (_rank(PANEL_SEED, group), group))

    panel: list[dict[str, str]] = []
    round_index = 0
    while len(panel) < limit:
        added = False
        for group in group_order:
            if round_index < len(by_group[group]):
                panel.append(by_group[group][round_index])
                added = True
                if len(panel) == limit:
                    break
        if not added:
            break
        round_index += 1
    return panel


def build_manifest(source_zip: str, limit: int = MAX_PANEL, *, all_eligible: bool = False) -> dict:
    if type(limit) is not int or limit < 1 or limit > MAX_PANEL:
        raise PreflightError(f"panel limit must be between 1 and {MAX_PANEL}")
    if type(all_eligible) is not bool:
        raise PreflightError("all_eligible must be a boolean")
    if all_eligible and limit != MAX_PANEL:
        raise PreflightError("eligible census cannot be combined with a smaller panel limit")
    root, files, archive_hash = _read_archive(source_zip)
    root_prefix = f"{root}/"
    for path in ("LICENSE", "README.md", HINTS_METADATA, GROUND_TRUTH_METADATA, BUNDLED_SOURCE_RECORDS):
        if root_prefix + path not in files:
            raise PreflightError(f"missing required metadata path: {path}")

    license_text = files[root_prefix + "LICENSE"].decode("utf-8", errors="replace")
    if "apache license" not in license_text.casefold() or "version 2.0" not in license_text.casefold():
        raise PreflightError("LICENSE does not identify Apache License 2.0")
    readme = files[root_prefix + "README.md"].decode("utf-8", errors="replace")
    if not re.search(r"\b782\b", readme):
        raise PreflightError("README.md does not document the expected 782 programs")

    hint_rows = _read_metadata(files, root_prefix + HINTS_METADATA, "hints_removed")
    truth_rows = _read_metadata(files, root_prefix + GROUND_TRUTH_METADATA, "ground_truth")
    hints_by_id = {row["test_ID"]: row for row in hint_rows}
    truth_by_id = {row["test_ID"]: row for row in truth_rows}
    truth_by_name = {row["test_file"]: row for row in truth_rows}
    bundled = _bundled_source_records(files[root_prefix + BUNDLED_SOURCE_RECORDS])
    if set(bundled) != set(truth_by_name):
        raise PreflightError("bundled source filenames do not match ground-truth metadata")

    truth_files = {
        path[len(root_prefix + DATASET_ROOT + "/ground_truth/"):]: body
        for path, body in files.items()
        if path.startswith(root_prefix + DATASET_ROOT + "/ground_truth/") and path.endswith(".dfy")
    }
    hint_files = {
        path[len(root_prefix + DATASET_ROOT + "/hints_removed/"):]: body
        for path, body in files.items()
        if path.startswith(root_prefix + DATASET_ROOT + "/hints_removed/") and path.endswith(".dfy")
    }

    all_candidates = []
    for task_id in sorted(hints_by_id):
        hint_row = hints_by_id[task_id]
        hint_name = hint_row["test_file"]
        truth_name = paired_ground_truth_filename(hint_name)
        if truth_name not in truth_by_name:
            raise PreflightError(f"metadata task {task_id} has no unique filename-matched ground truth")
        truth_row = truth_by_name[truth_name]
        if hint_name not in hint_files or truth_name not in truth_files:
            raise PreflightError(f"metadata task {task_id} has a missing source file")
        record = bundled[truth_name]
        if record["test_ID"] != truth_row["test_ID"]:
            raise PreflightError(f"bundled source identity mismatch for task {task_id}")
        try:
            truth_text = truth_files[truth_name].decode("utf-8")
            hints_text = hint_files[hint_name].decode("utf-8")
        except UnicodeError as exc:
            raise PreflightError(f"source text encoding error for task {task_id}") from exc
        if (
            _normalize_newlines(truth_text) != _normalize_newlines(record["ground_truth"])
            or _normalize_newlines(hints_text) != _normalize_newlines(record["hints_removed"])
        ):
            raise PreflightError(f"bundled source content mismatch for task {task_id}")
        status = hint_row["verifies_without_hints"].strip().casefold()
        if status not in {"true", "false"}:
            raise PreflightError(f"invalid upstream no-hints status for task {task_id}")
        all_candidates.append({
            "task_id": task_id,
            "ground_truth_task_id": truth_row["test_ID"],
            "ground_truth_path": f"{DATASET_ROOT}/ground_truth/{truth_name}",
            "ground_truth_sha256": sha256(truth_files[truth_name]),
            "hints_removed_path": f"{DATASET_ROOT}/hints_removed/{hint_name}",
            "hints_removed_sha256": sha256(hint_files[hint_name]),
            "upstream_verifies_without_hints": status == "true",
            "provisional_group": filename_prefix(hint_name),
        })

    candidates = [item for item in all_candidates if not item["upstream_verifies_without_hints"]]
    if not candidates:
        raise PreflightError("no upstream-labeled nonverifying no-hints tasks found")
    panel = (
        sorted(candidates, key=lambda item: item["task_id"])
        if all_eligible else _select_panel(candidates, limit)
    )
    raw_truth_count = len(truth_files)
    raw_hint_count = len(hint_files)
    manifest = {
        "manifest_version": 2,
        "source": {
            "repository": SOURCE_REPOSITORY,
            "commit": SOURCE_COMMIT,
            "archive_sha256": archive_hash,
            "license": "Apache-2.0 (repository-level declaration)",
            "metadata_paths": {
                "hints_removed": HINTS_METADATA,
                "ground_truth": GROUND_TRUTH_METADATA,
            },
            "metadata_sha256": {
                "hints_removed": sha256(files[root_prefix + HINTS_METADATA]),
                "ground_truth": sha256(files[root_prefix + GROUND_TRUTH_METADATA]),
            },
            "pairing_audit": {
                "method": "unique normalized filenames, cross-checked against bundled source records",
                "bundled_source_records_path": BUNDLED_SOURCE_RECORDS,
                "bundled_source_records_sha256": sha256(files[root_prefix + BUNDLED_SOURCE_RECORDS]),
                "bundled_source_pairs_checked": len(all_candidates),
                "source_comparison": "Unicode text with CRLF and CR normalized to LF",
                "same_id_join_filename_mismatches": sum(
                    truth_by_id.get(item["task_id"], {}).get("test_file")
                    != PurePosixPath(item["ground_truth_path"]).name
                    for item in all_candidates
                ),
                "eligible_same_id_join_filename_mismatches": sum(
                    item["task_id"] != item["ground_truth_task_id"] for item in candidates
                ),
                "selected_same_id_join_filename_mismatches": sum(
                    item["task_id"] != item["ground_truth_task_id"] for item in panel
                ),
            },
            "metadata_rows": {"ground_truth": len(truth_rows), "hints_removed": len(hint_rows)},
            "raw_dafny_files": {"ground_truth": raw_truth_count, "hints_removed": raw_hint_count},
            "unreferenced_dafny_files": {
                "ground_truth": raw_truth_count - EXPECTED_TASKS,
                "hints_removed": raw_hint_count - EXPECTED_TASKS,
            },
        },
        "selection": {
            "seed": PANEL_SEED,
            "method": (
                "all upstream-labeled no-hints nonverifying tasks, ordered by task ID"
                if all_eligible else
                "hash-ranked sample, one task per filename-derived group before repeats"
            ),
            "eligible_population": "upstream metadata says verifies_without_hints=False",
            "eligible_count": len(candidates),
            "panel_count": len(panel),
            "panel_limit": len(candidates) if all_eligible else limit,
            "group_label": "provisional filename-derived groups, not authenticated independent lineages",
            "status_limit": "Upstream labels were not independently rerun by this preflight.",
        },
        "tasks": panel,
        "interpretation": (
            "DafnyBench checks programs against supplied benchmark specifications. "
            "It does not validate specification intent or establish independent lineage risk."
        ),
    }
    if all_eligible:
        manifest["selection"]["scope"] = "eligible_census"
    return manifest


def fetch_pinned_archive(destination: str) -> None:
    """Download only the codeload archive at the pinned immutable commit."""
    from pathlib import Path

    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".partial")
    request = urllib.request.Request(
        SOURCE_URL,
        headers={"User-Agent": "U-CODE-DafnyBench-preflight/1"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response, temporary.open("wb") as output:
            while chunk := response.read(1024 * 1024):
                output.write(chunk)
        temporary.replace(target)
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise PreflightError(f"pinned source fetch failed: {exc}") from exc


def main(argv: Iterable[str] | None = None) -> int:
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-zip", default="data/external/dafnybench-pinned.zip")
    parser.add_argument("--output", default="data/external/dafnybench-panel-manifest.json")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--limit", type=int, default=MAX_PANEL)
    selection.add_argument(
        "--all-eligible", action="store_true",
        help="index every upstream-labeled nonverifying task for a compatibility census",
    )
    parser.add_argument("--fetch", action="store_true", help="fetch the pinned codeload archive")
    args = parser.parse_args(argv)
    try:
        if args.fetch:
            fetch_pinned_archive(args.source_zip)
        manifest = build_manifest(args.source_zip, args.limit, all_eligible=args.all_eligible)
        target = Path(args.output)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8") as stream:
            json.dump(manifest, stream, indent=2, sort_keys=True)
            stream.write("\n")
    except (PreflightError, OSError) as exc:
        print(f"preflight failed: {exc}", file=sys.stderr)
        return 2
    print(f"wrote {manifest['selection']['panel_count']} metadata-only task records to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
