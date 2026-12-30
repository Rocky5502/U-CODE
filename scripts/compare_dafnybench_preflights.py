#!/usr/bin/env python3
"""Compare validated DafnyBench file statuses across two solver runs.

This is an offline, source-free comparison. Both inputs must bind the same
corrected manifest and the same recorded non-solver configuration. Solver
build changes and solver version changes remain jointly represented.
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
from typing import Iterable

from summarize_dafnybench_preflight import (
    MAX_MANIFEST_BYTES,
    MAX_RESULT_BYTES,
    PreflightSummaryError,
    STATUSES,
    VARIANTS,
    build_summary,
)


class ComparisonError(ValueError):
    """A run failed validation or the configurations cannot be matched."""


def compare_results(left_bytes: bytes, right_bytes: bytes, manifest_bytes: bytes) -> dict:
    """Validate both complete runs before comparing any file status."""
    try:
        summaries = {
            "left": build_summary(left_bytes, manifest_bytes),
            "right": build_summary(right_bytes, manifest_bytes),
        }
    except PreflightSummaryError as exc:
        raise ComparisonError("input validation failed") from exc

    left_summary, right_summary = summaries["left"], summaries["right"]
    same_configuration = (
        left_summary["source"] == right_summary["source"]
        and left_summary["toolchain"]["dafny"] == right_summary["toolchain"]["dafny"]
        and left_summary["execution"] == right_summary["execution"]
        and all(
            left_summary["reproducibility"][key] == right_summary["reproducibility"][key]
            for key in (
                "runner_sha256", "dafny_executable_sha256", "python_version",
                "operating_system", "operating_system_release", "architecture",
                "logical_cpu_count",
            )
        )
    )
    if not same_configuration:
        raise ComparisonError("non-solver configuration differs")

    # Parsing is safe only after the strict validator has checked these bytes.
    left, right = json.loads(left_bytes), json.loads(right_bytes)
    indexed = {
        side: {(row["task_id"], row["variant"]): row["status"]
               for row in result["file_records"]}
        for side, result in (("left", left), ("right", right))
    }
    if set(indexed["left"]) != set(indexed["right"]):
        raise ComparisonError("validated file membership differs")

    transitions = {variant: Counter() for variant in VARIANTS}
    changed = []
    for task_id, variant in sorted(indexed["left"]):
        before, after = indexed["left"][(task_id, variant)], indexed["right"][(task_id, variant)]
        transitions[variant][before, after] += 1
        if before != after:
            changed.append({"task_id": task_id, "variant": variant,
                            "left_status": before, "right_status": after})

    solver_changed = (
        left_summary["reproducibility"]["z3_executable_sha256"]
        != right_summary["reproducibility"]["z3_executable_sha256"]
    )
    return {
        "comparison_schema_version": 1,
        "experiment": "dafnybench_solver_status_sensitivity",
        "source": left_summary["source"],
        "panel": left_summary["panel"],
        "runs": {
            side: {
                "result_sha256": summary["preflight_result_sha256"],
                "dafny": summary["toolchain"]["dafny"],
                "z3": summary["toolchain"]["z3"],
                "solver_executable_sha256": summary["reproducibility"]["z3_executable_sha256"],
                "started_utc": summary["reproducibility"]["started_utc"],
                "completed_utc": summary["reproducibility"]["completed_utc"],
                "outcome_counts": summary["outcome_counts"],
            }
            for side, summary in summaries.items()
        },
        "same_non_solver_configuration": True,
        "solver_executable_changed": solver_changed,
        "common_execution": left_summary["execution"],
        "common_reproducibility": {
            key: left_summary["reproducibility"][key]
            for key in (
                "runner_sha256", "dafny_executable_sha256", "python_version",
                "operating_system", "operating_system_release", "architecture",
                "logical_cpu_count",
            )
        },
        "denominators": {"tasks": left_summary["denominators"]["panel_tasks"],
                         "files": len(indexed["left"])},
        "overall": {
            "same_status_files": len(indexed["left"]) - len(changed),
            "changed_status_files": len(changed),
            "tasks_with_any_status_change": len({row["task_id"] for row in changed}),
        },
        "status_transitions": {
            variant: [
                {"left_status": before, "right_status": after,
                 "files": transitions[variant][before, after]}
                for before in STATUSES for after in STATUSES
                if transitions[variant][before, after]
            ]
            for variant in VARIANTS
        },
        "changed_files": changed,
        "interpretation": {
            "scope": left_summary["interpretation"]["scope"],
            "unit": "the same manifest-bound source file under each recorded solver build",
            "solver": "Build and version differences are jointly observed. No causal attribution to a particular solver change is established.",
            "timing": "Elapsed times are local setup telemetry and support no controlled performance comparison.",
            "verification": "Statuses concern the supplied specifications and toolchain assumptions. Intent correctness is unestablished.",
            "models": "This comparison contains zero model API calls and no generated-code effectiveness result.",
        },
    }


def _read_bounded(path: Path, maximum: int) -> bytes:
    with path.open("rb") as handle:
        data = handle.read(maximum + 1)
    if not data or len(data) > maximum:
        raise ComparisonError("input is empty or exceeds its size bound")
    return data


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--left", type=Path, required=True)
    parser.add_argument("--right", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        inputs = (args.left, args.right, args.manifest)
        if any(args.output.resolve() == path.resolve()
               or (args.output.exists() and path.exists() and args.output.samefile(path))
               for path in inputs):
            raise ComparisonError("output must not overwrite an input")
        report = compare_results(
            _read_bounded(args.left, MAX_RESULT_BYTES),
            _read_bounded(args.right, MAX_RESULT_BYTES),
            _read_bounded(args.manifest, MAX_MANIFEST_BYTES),
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as handle:
            handle.write(json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n")
    except (ComparisonError, OSError) as exc:
        parser.error(str(exc) if isinstance(exc, ComparisonError) else "unable to read or create comparison file")
    print(json.dumps(report["overall"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
