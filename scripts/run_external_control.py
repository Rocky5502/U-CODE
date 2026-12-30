"""Run a small, offline finite-contract control on public integer examples.

Only the local JSON data file is read. Candidate IDs select this module's
allowlisted Python functions. No downloaded source, expression text, shell
command, or external program is evaluated or executed.
"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
from typing import Any


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA = REPOSITORY_ROOT / "data" / "external_control" / "benchmark.json"
DEFAULT_OUTPUT = REPOSITORY_ROOT / "data" / "external_control" / "results.json"
SOURCE_REVISION = "21db81a6072fafbf9986f10a8abd6c64613cbff8"
TASK_CANDIDATES = {
    "grains_square": frozenset({"reference", "exponent_off_by_one"}),
    "difference_of_squares": frozenset({"reference", "square_of_sum"}),
    "collatz_steps": frozenset({"reference", "odd_step_add_one"}),
    "sum_multiples_3_5": frozenset(
        {"reference", "sum_factor_streams_independently"}
    ),
    "nth_prime_1_to_20": frozenset({"reference", "index_shift_plus_one"}),
}


def _is_plain_int(value: Any) -> bool:
    return type(value) is int


def load_benchmark(path: str | Path = DEFAULT_DATA) -> tuple[dict[str, Any], bytes]:
    """Load and validate the data-only benchmark without importing its source."""

    source_path = Path(path)
    raw = source_path.read_bytes()
    try:
        benchmark = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("benchmark must be valid UTF-8 JSON") from exc
    if (
        not isinstance(benchmark, dict)
        or type(benchmark.get("schema_version")) is not int
        or benchmark.get("schema_version") != 1
    ):
        raise ValueError("unsupported benchmark schema")
    if benchmark.get("source_revision") != SOURCE_REVISION:
        raise ValueError("benchmark source revision is not the pinned revision")
    if benchmark.get("license") != "MIT":
        raise ValueError("benchmark license must remain MIT")

    sources = benchmark.get("sources")
    if not isinstance(sources, list):
        raise ValueError("sources must be a list")
    source_by_path: dict[str, dict[str, Any]] = {}
    for record in sources:
        if not isinstance(record, dict):
            raise ValueError("each source record must be an object")
        path_name = record.get("path")
        blob = record.get("git_blob")
        if (
            not isinstance(path_name, str)
            or not path_name
            or record.get("source_url")
            != f"{benchmark['source_repository']}/blob/{SOURCE_REVISION}/{path_name}"
            or not isinstance(blob, str)
            or len(blob) != 40
            or any(character not in "0123456789abcdef" for character in blob)
            or path_name in source_by_path
        ):
            raise ValueError("source paths and Git blob IDs must be unique and valid")
        source_by_path[path_name] = record
    if benchmark.get("license_file") not in source_by_path:
        raise ValueError("the declared license file must have pinned provenance")

    tasks = benchmark.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("tasks must be a nonempty list")
    task_ids: set[str] = set()
    for task in tasks:
        if not isinstance(task, dict):
            raise ValueError("each task must be an object")
        task_id = task.get("task_id")
        if not isinstance(task_id, str) or task_id in task_ids:
            raise ValueError("task IDs must be unique nonempty strings")
        task_ids.add(task_id)
        if task_id not in TASK_CANDIDATES:
            raise ValueError(f"no local allowlisted candidates for {task_id!r}")
        if task.get("oracle_id") != task_id:
            raise ValueError("task oracle ID must match its task ID")
        if task.get("source_path") not in source_by_path:
            raise ValueError("each task must refer to a pinned source test file")
        domain = task.get("domain")
        if (
            not isinstance(domain, dict)
            or not _is_plain_int(domain.get("start"))
            or not _is_plain_int(domain.get("stop"))
            or domain["start"] > domain["stop"]
            or domain["stop"] - domain["start"] > 10000
        ):
            raise ValueError("domain must be a bounded inclusive integer interval")
        candidate_ids = task.get("candidate_ids")
        if (
            not isinstance(candidate_ids, list)
            or not candidate_ids
            or len(candidate_ids) != len(set(candidate_ids))
            or set(candidate_ids) != TASK_CANDIDATES[task_id]
        ):
            raise ValueError("candidate IDs do not match the local allowlist")
        observations = task.get("observations")
        if not isinstance(observations, list) or not observations:
            raise ValueError("each task needs at least one public observation")
        case_ids: set[str] = set()
        input_values: set[int] = set()
        for observation in observations:
            if not isinstance(observation, dict):
                raise ValueError("observations must be objects")
            case_id = observation.get("case_id")
            input_value = observation.get("input")
            output_value = observation.get("output")
            if (
                not isinstance(case_id, str)
                or not case_id
                or case_id in case_ids
                or not _is_plain_int(input_value)
                or not _is_plain_int(output_value)
                or not domain["start"] <= input_value <= domain["stop"]
                or input_value in input_values
            ):
                raise ValueError("observation IDs and integer inputs must be unique and in-domain")
            case_ids.add(case_id)
            input_values.add(input_value)
    if task_ids != set(TASK_CANDIDATES):
        raise ValueError("the benchmark task set is incomplete")
    return benchmark, raw


def _prime_at(index: int) -> int:
    """Return the 1-indexed prime for the small indices in this benchmark."""

    if index < 1:
        raise ValueError("prime index must be positive")
    found: list[int] = []
    value = 1
    while len(found) < index:
        value += 1
        if all(value % divisor for divisor in found if divisor * divisor <= value):
            found.append(value)
    return found[-1]


def _collatz_steps(number: int, *, odd_multiplier: int = 3) -> int:
    steps = 0
    while number != 1:
        number = number // 2 if number % 2 == 0 else odd_multiplier * number + 1
        steps += 1
        if steps > 10000:
            raise ValueError("local Collatz candidate exceeded its step bound")
    return steps


def oracle_value(task_id: str, value: int) -> int:
    """Compute a task's expected integer using a local mathematical definition."""

    if task_id == "grains_square":
        return 1 << (value - 1)
    if task_id == "difference_of_squares":
        sum_of_integers = value * (value + 1) // 2
        sum_of_squares = value * (value + 1) * (2 * value + 1) // 6
        return sum_of_integers**2 - sum_of_squares
    if task_id == "collatz_steps":
        return _collatz_steps(value)
    if task_id == "sum_multiples_3_5":
        return sum(number for number in range(1, value) if number % 3 == 0 or number % 5 == 0)
    if task_id == "nth_prime_1_to_20":
        return _prime_at(value)
    raise ValueError(f"unknown task {task_id!r}")


def candidate_value(task_id: str, candidate_id: str, value: int) -> int:
    """Evaluate one allowlisted candidate without dynamic code evaluation."""

    if candidate_id == "reference":
        return oracle_value(task_id, value)
    if task_id == "grains_square" and candidate_id == "exponent_off_by_one":
        return 1 << value
    if task_id == "difference_of_squares" and candidate_id == "square_of_sum":
        return (value * (value + 1) // 2) ** 2
    if task_id == "collatz_steps" and candidate_id == "odd_step_add_one":
        return _collatz_steps(value, odd_multiplier=1)
    if (
        task_id == "sum_multiples_3_5"
        and candidate_id == "sum_factor_streams_independently"
    ):
        return sum(number for number in range(1, value) if number % 3 == 0) + sum(
            number for number in range(1, value) if number % 5 == 0
        )
    if task_id == "nth_prime_1_to_20" and candidate_id == "index_shift_plus_one":
        return _prime_at(value + 1)
    raise ValueError(f"candidate {candidate_id!r} is not allowed for {task_id!r}")


def run_experiment(benchmark: dict[str, Any], raw_data: bytes) -> dict[str, Any]:
    """Compare each candidate with public observations and the whole finite domain."""

    task_results: list[dict[str, Any]] = []
    total_domain_points = 0
    total_observations = 0
    candidate_rows: list[dict[str, Any]] = []
    for task in benchmark["tasks"]:
        task_id = task["task_id"]
        start = task["domain"]["start"]
        stop = task["domain"]["stop"]
        domain = range(start, stop + 1)
        observations = task["observations"]
        total_domain_points += len(domain)
        total_observations += len(observations)

        source_case_mismatches = [
            {
                "case_id": row["case_id"],
                "input": row["input"],
                "source_output": row["output"],
                "local_reference_output": oracle_value(task_id, row["input"]),
            }
            for row in observations
            if oracle_value(task_id, row["input"]) != row["output"]
        ]
        task_candidate_results: list[dict[str, Any]] = []
        for candidate_id in task["candidate_ids"]:
            observation_mismatches = [
                {
                    "case_id": row["case_id"],
                    "input": row["input"],
                    "expected": row["output"],
                    "actual": candidate_value(task_id, candidate_id, row["input"]),
                }
                for row in observations
                if candidate_value(task_id, candidate_id, row["input"]) != row["output"]
            ]
            first_domain_mismatch = None
            for input_value in domain:
                expected = oracle_value(task_id, input_value)
                actual = candidate_value(task_id, candidate_id, input_value)
                if actual != expected:
                    first_domain_mismatch = {
                        "input": input_value,
                        "expected": expected,
                        "actual": actual,
                    }
                    break
            row_result = {
                "candidate_id": candidate_id,
                "public_observation_count": len(observations),
                "public_observation_mismatch_count": len(observation_mismatches),
                "matches_public_observations": not observation_mismatches,
                "public_observation_mismatches": observation_mismatches,
                "domain_size": len(domain),
                "matches_entire_finite_domain": first_domain_mismatch is None,
                "first_domain_mismatch": first_domain_mismatch,
            }
            task_candidate_results.append(row_result)
            candidate_rows.append({"task_id": task_id, **row_result})
        task_results.append(
            {
                "task_id": task_id,
                "domain_start": start,
                "domain_stop": stop,
                "domain_size": len(domain),
                "public_observation_count": len(observations),
                "public_observation_coverage": len(observations) / len(domain),
                "source_examples_match_local_reference": not source_case_mismatches,
                "source_example_mismatches": source_case_mismatches,
                "candidates": task_candidate_results,
            }
        )

    nonreference_rows = [row for row in candidate_rows if row["candidate_id"] != "reference"]
    sparse_compatible = [row for row in nonreference_rows if row["matches_public_observations"]]
    sparse_false_accepts = [
        row for row in sparse_compatible if not row["matches_entire_finite_domain"]
    ]
    return {
        "report_schema_version": 1,
        "benchmark_id": benchmark["benchmark_id"],
        "source_revision": benchmark["source_revision"],
        "benchmark_json_sha256": sha256(raw_data).hexdigest(),
        "method": (
            "fixed allowlisted candidates compared with published examples "
            "and exhaustive local finite-domain references"
        ),
        "source_code_executed": False,
        "provider_calls": 0,
        "task_count": len(task_results),
        "total_finite_domain_points": total_domain_points,
        "total_public_observations": total_observations,
        "nonreference_candidate_count": len(nonreference_rows),
        "nonreference_candidates_matching_public_observations": len(sparse_compatible),
        "sparse_compatible_candidates_failing_finite_domain": len(sparse_false_accepts),
        "sparse_false_accept_task_ids": [row["task_id"] for row in sparse_false_accepts],
        "tasks": task_results,
        "limitations": [
            "Published examples are public and provide no sealed evaluation set.",
            "Finite-domain reference outputs are computed by local mathematical "
            "definitions, not independently authenticated oracles.",
            "The fixed candidate set is hand-selected and too small for "
            "model-performance or population-level claims.",
            "Only single integer inputs and integer outputs on explicitly "
            "bounded domains are included.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA, help="benchmark JSON path")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="report JSON path")
    args = parser.parse_args(argv)
    benchmark, raw = load_benchmark(args.data)
    report = run_experiment(benchmark, raw)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(
        f"Wrote {args.output} with {report['task_count']} tasks, "
        f"{report['total_finite_domain_points']} domain points, and "
        f"{report['sparse_compatible_candidates_failing_finite_domain']} "
        "sparse-compatible finite-domain failure(s)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
