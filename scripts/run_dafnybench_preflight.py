#!/usr/bin/env python3
"""Run a paired Dafny baseline only on the pinned DafnyBench panel files.

This runner never accepts model output. It verifies only source files whose
hashes are already bound by the metadata-only panel manifest.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable


MANIFEST_DEFAULT = Path("data/formal_verification/dafnybench_panel_manifest.json")
SOURCE_ROOT_DEFAULT = Path("runs/dafnybench/source/DafnyBench-0cd28feed9cd0179b07fdb9d002f8c39063658e4")
OUTPUT_DEFAULT = Path("runs/dafnybench/dafny-preflight-result.json")
SUMMARY_RE = re.compile(
    r"Dafny program verifier finished with (?P<verified>\d+) verified, "
    r"(?P<errors>\d+) errors?(?P<suffix>[^\r\n]*)"
)
OUTCOME_ORDER = (
    "VERIFIED", "VERIFICATION_FAILED", "SOURCE_ERROR", "NO_OBLIGATIONS",
    "TIMEOUT", "INCONCLUSIVE", "WARNING_AS_ERROR", "SOURCE_CHANGED",
    "TOOL_ERROR", "UNCLASSIFIED",
)


class PreflightRunError(ValueError):
    """Raised for a malformed manifest or unavailable local toolchain."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_source_file(source_root: Path, relative: str, expected_sha256: str) -> Path:
    candidate = (source_root / relative).resolve()
    root = source_root.resolve()
    if not candidate.is_relative_to(root) or not candidate.is_file():
        raise PreflightRunError("manifest source file is missing or escapes the source root")
    if _sha256_file(candidate) != expected_sha256:
        raise PreflightRunError("manifest source-file digest mismatch")
    return candidate


def _minimal_environment() -> dict[str, str]:
    """Pass only runtime/toolchain variables, never provider credentials."""
    allowed = {
        "PATH", "DOTNET_ROOT", "DOTNET_CLI_HOME", "DOTNET_CLI_TELEMETRY_OPTOUT",
        "DOTNET_SKIP_FIRST_TIME_EXPERIENCE", "NUGET_PACKAGES", "TMPDIR", "TEMP",
        "TMP", "HOME", "LANG", "LC_ALL", "SYSTEMROOT", "WINDIR",
        "DOTNET_MULTILEVEL_LOOKUP",
    }
    env = {key: value for key, value in os.environ.items() if key in allowed}
    env.setdefault("DOTNET_CLI_TELEMETRY_OPTOUT", "1")
    env.setdefault("DOTNET_SKIP_FIRST_TIME_EXPERIENCE", "1")
    return env


def _run_process(command: list[str], *, cwd: Path, timeout_seconds: float) -> tuple[int | None, str, float, bool]:
    start = time.monotonic()
    process = subprocess.Popen(
        command,
        cwd=cwd,
        env=_minimal_environment(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=False,
        start_new_session=(os.name == "posix"),
    )
    timed_out = False
    try:
        stdout, stderr = process.communicate(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
        if os.name == "posix":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            process.kill()
        stdout, stderr = process.communicate()
    return process.returncode, stdout + "\n" + stderr, time.monotonic() - start, timed_out


def output_diagnostics(text: str, timed_out: bool) -> dict:
    """Retain numeric diagnostics without source fragments or message text."""
    summaries = list(SUMMARY_RE.finditer(text))
    summary = summaries[0] if len(summaries) == 1 else None
    suffix = summary.group("suffix") if summary is not None else ""
    internal_timeout = bool(re.search(
        r"\b(?:verification timed out|verification time(?:d)? out|[1-9]\d* time[ -]?outs?|[1-9]\d* timed out)\b",
        text, re.IGNORECASE,
    ))
    inconclusive = bool(re.search(
        r"\b(?:inconclusive|out of resource|resource limit exceeded|resource exhaustion)\b",
        text, re.IGNORECASE,
    ))
    warnings = len(re.findall(r"\bWarning:", text, re.IGNORECASE))
    return {
        "summary_count": len(summaries),
        "verified_obligations": int(summary.group("verified")) if summary else None,
        "verification_errors": int(summary.group("errors")) if summary else None,
        "external_timeout": timed_out,
        "verifier_timeout_reported": internal_timeout,
        "inconclusive_reported": inconclusive,
        "warning_messages": warnings,
        "warnings_as_errors_reported": bool(re.search(
            r"warnings? (?:occurred|treated as errors|were found)|warnings-as-errors", text,
            re.IGNORECASE,
        )),
        "unrecognized_summary_suffix": bool(suffix.strip()) and not (
            internal_timeout or inconclusive
        ),
    }


def classify_output(return_code: int | None, text: str, timed_out: bool) -> str:
    if timed_out:
        return "TIMEOUT"
    # A signal or an unexpected exit cannot be rescued by a partial summary.
    if return_code not in {0, 1, 2, 3, 4}:
        return "TOOL_ERROR"
    diagnostics = output_diagnostics(text, timed_out)
    if diagnostics["verifier_timeout_reported"]:
        return "TIMEOUT"
    if diagnostics["inconclusive_reported"]:
        return "INCONCLUSIVE"
    if re.search(r"\b(?:parse|resolution/type) errors? detected\b", text, re.IGNORECASE):
        return "SOURCE_ERROR"
    if "CLI: Error:" in text or diagnostics["summary_count"] > 1:
        return "TOOL_ERROR"
    if diagnostics["summary_count"] == 1:
        if diagnostics["unrecognized_summary_suffix"]:
            return "UNCLASSIFIED"
        if diagnostics["verification_errors"]:
            return "VERIFICATION_FAILED" if return_code == 4 else "TOOL_ERROR"
        if return_code == 2 and diagnostics["warnings_as_errors_reported"]:
            return "WARNING_AS_ERROR"
        if return_code != 0:
            return "TOOL_ERROR"
        if diagnostics["verified_obligations"] == 0:
            return "NO_OBLIGATIONS"
        return "VERIFIED"
    if return_code != 0:
        return "TOOL_ERROR"
    return "UNCLASSIFIED"


def _tool_version(executable: str, *, timeout_seconds: float) -> str:
    path = shutil.which(executable) if not Path(executable).is_absolute() else executable
    if path is None:
        raise PreflightRunError("requested executable was not found")
    version_timeout = max(5.0, min(30.0, timeout_seconds))
    code, text, _, timed_out = _run_process(
        [str(path), "--version"], cwd=Path.cwd(), timeout_seconds=version_timeout
    )
    if timed_out or code != 0:
        raise PreflightRunError("tool version check failed")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        raise PreflightRunError("tool version check returned no text")
    return lines[0]


def run_preflight(
    manifest_path: str | Path,
    source_root: str | Path,
    *,
    dafny_executable: str,
    z3_executable: str,
    timeout_seconds: float = 30.0,
    workers: int = 4,
) -> dict:
    if (
        isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, (int, float))
        or not 0 < timeout_seconds < float("inf")
        or type(workers) is not int
        or workers < 1
    ):
        raise PreflightRunError("timeout and worker count must be positive")
    started_utc = datetime.now(timezone.utc).isoformat()
    run_started = time.monotonic()
    runner_sha256 = _sha256_file(Path(__file__))
    manifest_file = Path(manifest_path)
    try:
        manifest_bytes = manifest_file.read_bytes()
        manifest = json.loads(manifest_bytes)
    except (OSError, json.JSONDecodeError) as exc:
        raise PreflightRunError("unable to read panel manifest") from exc
    if (
        not isinstance(manifest, dict)
        or not isinstance(manifest.get("source"), dict)
        or manifest["source"].get("commit") != "0cd28feed9cd0179b07fdb9d002f8c39063658e4"
        or not isinstance(manifest.get("tasks"), list)
        or not manifest["tasks"]
    ):
        raise PreflightRunError("manifest is not the expected pinned DafnyBench panel")
    if manifest.get("manifest_version") != 2:
        raise PreflightRunError("preflight requires a filename-paired version-2 manifest")

    source = Path(source_root).resolve()
    dataset_working_directory = source / "DafnyBench"
    if not dataset_working_directory.is_dir():
        raise PreflightRunError("pinned DafnyBench source directory is missing")
    dafny_path = shutil.which(dafny_executable) if not Path(dafny_executable).is_absolute() else dafny_executable
    z3_path = shutil.which(z3_executable) if not Path(z3_executable).is_absolute() else z3_executable
    if not dafny_path or not z3_path:
        raise PreflightRunError("Dafny or Z3 executable was not found")
    dafny_path, z3_path = str(Path(dafny_path).resolve()), str(Path(z3_path).resolve())
    jobs: list[tuple[str, str, Path, str, str]] = []
    task_ids: set[str] = set()
    source_paths: set[Path] = set()
    if not isinstance(manifest.get("selection", {}), dict):
        raise PreflightRunError("invalid manifest selection record")
    declared_count = manifest.get("selection", {}).get("panel_count")
    if declared_count is not None and (
        type(declared_count) is not int or declared_count != len(manifest["tasks"])
    ):
        raise PreflightRunError("manifest panel count does not match task records")
    for item in manifest["tasks"]:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("task_id"), str)
            or not re.fullmatch(r"\d{3}", item["task_id"])
        ):
            raise PreflightRunError("invalid panel task record")
        if item["task_id"] in task_ids:
            raise PreflightRunError("panel task IDs must be unique")
        task_ids.add(item["task_id"])
        if item.get("upstream_verifies_without_hints") is not False:
            raise PreflightRunError("panel tasks must have the upstream nonverifying label")
        truth_id = item.get("ground_truth_task_id")
        if not isinstance(truth_id, str) or not re.fullmatch(r"\d{3}", truth_id):
            raise PreflightRunError("panel task lacks a ground-truth metadata ID")
        truth_name = Path(str(item.get("ground_truth_path", ""))).name
        hints_name = Path(str(item.get("hints_removed_path", ""))).name
        suffix = "_no_hints.dfy"
        if not hints_name.endswith(suffix) or truth_name != hints_name[:-len(suffix)] + ".dfy":
            raise PreflightRunError("cross-variant filenames do not identify the same source program")
        for variant, path_key, digest_key in (
            ("ground_truth", "ground_truth_path", "ground_truth_sha256"),
            ("hints_removed", "hints_removed_path", "hints_removed_sha256"),
        ):
            relative = item.get(path_key)
            expected = item.get(digest_key)
            if (
                not isinstance(relative, str)
                or not isinstance(expected, str)
                or not re.fullmatch(r"[0-9a-f]{64}", expected)
            ):
                raise PreflightRunError("panel task record lacks a source path or digest")
            candidate = _safe_source_file(source, relative, expected)
            if candidate in source_paths:
                raise PreflightRunError("panel source paths must be unique")
            source_paths.add(candidate)
            source_metadata_id = truth_id if variant == "ground_truth" else item["task_id"]
            jobs.append((item["task_id"], variant, candidate, expected, source_metadata_id))

    dafny_version = _tool_version(dafny_path, timeout_seconds=timeout_seconds)
    z3_version = _tool_version(z3_path, timeout_seconds=timeout_seconds)

    def execute(job: tuple[str, str, Path, str, str]) -> dict:
        task_id, variant, file_path, expected, source_metadata_id = job
        source_before = _sha256_file(file_path)
        if source_before != expected:
            raise PreflightRunError("source changed after manifest validation")
        command = [
            dafny_path, "verify", "--solver-path", z3_path, "--cores", "1",
            "--show-snippets", "false", str(file_path),
        ]
        code, output, elapsed, timed_out = _run_process(
            command,
            cwd=dataset_working_directory,
            timeout_seconds=timeout_seconds,
        )
        source_after = _sha256_file(file_path)
        return {
            "task_id": task_id,
            "variant": variant,
            "source_metadata_task_id": source_metadata_id,
            "status": (
                classify_output(code, output, timed_out)
                if source_before == source_after else "SOURCE_CHANGED"
            ),
            "exit_code": code,
            "elapsed_seconds": round(elapsed, 6),
            "output_sha256": hashlib.sha256(output.encode("utf-8", errors="replace")).hexdigest(),
            "source_sha256_before": source_before,
            "source_sha256_after": source_after,
            "diagnostics": output_diagnostics(output, timed_out),
        }

    records: list[dict] = []
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(execute, job) for job in jobs]
        for future in as_completed(futures):
            records.append(future.result())
    records.sort(key=lambda row: (row["task_id"], row["variant"]))

    by_task: dict[str, dict[str, dict]] = {}
    for row in records:
        by_task.setdefault(row["task_id"], {})[row["variant"]] = row
    task_manifest = {str(item["task_id"]): item for item in manifest["tasks"]}
    task_results = []
    for task_id in sorted(by_task):
        pair = by_task[task_id]
        original = task_manifest[task_id]
        no_hints_verified = pair["hints_removed"]["status"] == "VERIFIED"
        task_results.append({
            "task_id": task_id,
            "ground_truth_task_id": original["ground_truth_task_id"],
            "provisional_group": original.get("provisional_group"),
            "upstream_verifies_without_hints": original.get("upstream_verifies_without_hints"),
            "observed_ground_truth_status": pair["ground_truth"]["status"],
            "observed_hints_removed_status": pair["hints_removed"]["status"],
            "upstream_label_matches_observed": (
                original.get("upstream_verifies_without_hints") == no_hints_verified
                if pair["hints_removed"]["status"] in {"VERIFIED", "VERIFICATION_FAILED"}
                else None
            ),
            "ground_truth_elapsed_seconds": pair["ground_truth"]["elapsed_seconds"],
            "hints_removed_elapsed_seconds": pair["hints_removed"]["elapsed_seconds"],
        })

    def counts(rows: list[dict], key: str) -> dict[str, int]:
        return {status: sum(row[key] == status for row in rows) for status in OUTCOME_ORDER}

    labels = [row for row in task_results if row["upstream_label_matches_observed"] is not None]
    concordant = sum(row["upstream_label_matches_observed"] is True for row in labels)
    return {
        "result_schema_version": 2,
        "benchmark_id": "dafnybench_hint_completion_preflight",
        "source_commit": manifest["source"]["commit"],
        "panel_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "panel_manifest_version": manifest["manifest_version"],
        "toolchain": {"dafny": dafny_version, "z3": z3_version},
        "reproducibility": {
            "runner_sha256": runner_sha256,
            "dafny_executable_sha256": _sha256_file(Path(dafny_path)),
            "z3_executable_sha256": _sha256_file(Path(z3_path)),
            "python_version": platform.python_version(),
            "operating_system": platform.system(),
            "operating_system_release": platform.release(),
            "architecture": platform.machine(),
            "logical_cpu_count": os.cpu_count(),
            "started_utc": started_utc,
            "completed_utc": datetime.now(timezone.utc).isoformat(),
            "elapsed_wall_seconds": round(time.monotonic() - run_started, 6),
        },
        "execution": {
            "model_api_calls": 0,
            "source_text_or_output_stored": False,
            "timeout_seconds_per_file": timeout_seconds,
            "workers": workers,
            "cores_per_verifier": 1,
            "invocation": (
                "dafny verify --solver-path <z3-executable> --cores 1 "
                "--show-snippets false <manifest-bound-source-file>"
            ),
            "shell": False,
            "timing_interpretation": "local setup diagnostics, not controlled performance measurements",
        },
        "denominators": {
            "panel_tasks": len(task_results),
            "paired_files": len(records),
            "eligible_upstream_labeled_nonverifying": len(task_results),
            "upstream_label_comparison_tasks": len(labels),
        },
        "outcome_counts": {
            "ground_truth": counts([r for r in records if r["variant"] == "ground_truth"], "status"),
            "hints_removed": counts([r for r in records if r["variant"] == "hints_removed"], "status"),
            "upstream_label_concordant": concordant,
            "upstream_label_comparison_denominator": len(labels),
        },
        "tasks": task_results,
        "file_records": records,
        "interpretation_limit": (
            "This is a verifier/toolchain and upstream-label preflight on a selected panel. "
            "It contains no model outcomes and does not validate specification intent or lineage independence."
        ),
    }


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=MANIFEST_DEFAULT)
    parser.add_argument("--source-root", type=Path, default=SOURCE_ROOT_DEFAULT)
    parser.add_argument("--dafny", default="dafny")
    parser.add_argument("--z3", default="z3")
    parser.add_argument("--timeout-seconds", type=float, default=30.0)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--output", type=Path, default=OUTPUT_DEFAULT)
    args = parser.parse_args(argv)
    try:
        result = run_preflight(
            args.manifest,
            args.source_root,
            dafny_executable=args.dafny,
            z3_executable=args.z3,
            timeout_seconds=args.timeout_seconds,
            workers=args.workers,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except (PreflightRunError, OSError) as exc:
        print(f"DafnyBench preflight failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({
        "tasks": result["denominators"]["panel_tasks"],
        "files": result["denominators"]["paired_files"],
        "ground_truth": result["outcome_counts"]["ground_truth"],
        "hints_removed": result["outcome_counts"]["hints_removed"],
        "output": str(args.output),
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
