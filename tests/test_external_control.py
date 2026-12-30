"""Offline checks for the data-only Exercism finite-contract control."""

from __future__ import annotations

from copy import deepcopy
import json
import pytest

from scripts.run_external_control import (
    DEFAULT_DATA,
    candidate_value,
    load_benchmark,
    main,
    oracle_value,
    run_experiment,
)


def test_pinned_sources_and_rights_are_present():
    benchmark, _ = load_benchmark(DEFAULT_DATA)
    assert benchmark["license"] == "MIT"
    assert benchmark["source_revision"] == "21db81a6072fafbf9986f10a8abd6c64613cbff8"
    assert (DEFAULT_DATA.parent / benchmark["license_file"]).is_file()
    source_paths = {row["path"] for row in benchmark["sources"]}
    assert {task["source_path"] for task in benchmark["tasks"]} <= source_paths
    assert all(len(row["git_blob"]) == 40 for row in benchmark["sources"])
    assert all(
        row["source_url"].startswith("https://github.com/exercism/python/blob/")
        for row in benchmark["sources"]
    )


def test_public_observations_match_local_task_definitions():
    benchmark, _ = load_benchmark(DEFAULT_DATA)
    for task in benchmark["tasks"]:
        for row in task["observations"]:
            assert oracle_value(task["task_id"], row["input"]) == row["output"]


def test_published_examples_can_leave_a_finite_domain_counterexample():
    benchmark, raw = load_benchmark(DEFAULT_DATA)
    report = run_experiment(benchmark, raw)
    assert report["task_count"] == 5
    assert report["total_finite_domain_points"] == 248
    assert report["total_public_observations"] == 36
    assert report["source_code_executed"] is False
    assert report["provider_calls"] == 0
    assert report["sparse_false_accept_task_ids"] == ["sum_multiples_3_5"]

    task = next(row for row in report["tasks"] if row["task_id"] == "sum_multiples_3_5")
    mutant = next(
        row
        for row in task["candidates"]
        if row["candidate_id"] == "sum_factor_streams_independently"
    )
    assert mutant["matches_public_observations"] is True
    assert mutant["matches_entire_finite_domain"] is False
    assert mutant["first_domain_mismatch"] == {"input": 16, "expected": 60, "actual": 75}


def test_reference_candidates_match_every_finite_domain_point():
    benchmark, raw = load_benchmark(DEFAULT_DATA)
    report = run_experiment(benchmark, raw)
    for task in report["tasks"]:
        reference = next(row for row in task["candidates"] if row["candidate_id"] == "reference")
        assert reference["matches_public_observations"] is True
        assert reference["matches_entire_finite_domain"] is True
        assert reference["first_domain_mismatch"] is None


@pytest.mark.parametrize(
    ("task_id", "candidate_id", "value", "expected"),
    [
        ("grains_square", "reference", 64, 9223372036854775808),
        ("difference_of_squares", "reference", 5, 170),
        ("collatz_steps", "reference", 12, 9),
        ("sum_multiples_3_5", "reference", 10, 23),
        ("nth_prime_1_to_20", "reference", 20, 71),
    ],
)
def test_independent_reference_examples(task_id, candidate_id, value, expected):
    assert candidate_value(task_id, candidate_id, value) == expected


@pytest.mark.parametrize(
    "mutate",
    [
        lambda item: item["tasks"][0]["domain"].update({"start": True}),
        lambda item: item["tasks"][0]["observations"][0].update({"input": True}),
        lambda item: item["tasks"][0].update({"candidate_ids": ["reference", "eval"]}),
        lambda item: item.update({"source_revision": "main"}),
    ],
)
def test_malformed_or_unpinned_metadata_is_rejected(tmp_path, mutate):
    benchmark, _ = load_benchmark(DEFAULT_DATA)
    changed = deepcopy(benchmark)
    mutate(changed)
    bad_path = tmp_path / "bad.json"
    bad_path.write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(ValueError):
        load_benchmark(bad_path)


def test_command_line_writes_a_deterministic_local_report(tmp_path):
    output_path = tmp_path / "external-report.json"
    assert main(["--data", str(DEFAULT_DATA), "--output", str(output_path)]) == 0
    report = json.loads(output_path.read_text(encoding="utf-8"))
    assert report["benchmark_id"] == "exercism_integer_finite_contract_control_v1"
    assert report["sparse_compatible_candidates_failing_finite_domain"] == 1
