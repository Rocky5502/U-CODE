"""Deterministic checks for the balanced hosted-panel replication plan."""
from collections import Counter
import json

import pytest

from scripts.run_composed_replication import main, replication_plan


def test_replication_plan_is_complete_paired_and_order_balanced():
    jobs, metadata = replication_plan(2, seed=2027)
    assert len(jobs) == 240
    assert metadata["slots"] == 240
    assert len(metadata["prose_first_tasks"]) == 12
    assert len(metadata["examples_first_tasks"]) == 12

    by_case_route = {}
    per_route = Counter()
    for request_id, route, prompt in jobs:
        assert request_id.startswith("rep02-")
        assert prompt
        remainder = request_id.removeprefix("rep02-")
        condition, task_id, suffix = remainder.split("-", 1)[0], None, None
        assert condition in {"prose", "examples"}
        assert request_id.endswith("-" + route)
        stem = request_id.removesuffix("-" + route).removeprefix("rep02-")
        condition, task_id = stem.split("-", 1)
        by_case_route.setdefault((task_id, route), []).append(condition)
        per_route[route] += 1

    assert len(by_case_route) == 24 * 5
    assert all(Counter(conditions) == Counter({"prose": 1, "examples": 1})
               for conditions in by_case_route.values())
    assert set(per_route.values()) == {48}


def test_seed_repeats_exact_plan_and_changed_seed_changes_order_assignment():
    first, metadata = replication_plan(3, seed=2030)
    repeated, same_metadata = replication_plan(3, seed=2030)
    other, other_metadata = replication_plan(3, seed=2031)
    assert first == repeated
    assert metadata == same_metadata
    assert metadata["plan_sha256"] == same_metadata["plan_sha256"]
    assert metadata["plan_sha256"] != other_metadata["plan_sha256"]
    assert first != other


@pytest.mark.parametrize("replicate, seed, expected_digest", [
    (2, 202712, "94392560832a84d640ec2654be4e990cc466303d709789e5c99a5442c04f7291"),
    (3, 202713, "2fe0ec98001c3ff7dce444f98f778ad5ce065b89ab756f954462eb1de88fcd8f"),
])
def test_default_seeds_match_frozen_plans_and_analyzer(replicate, seed, expected_digest):
    from scripts.analyze_composed_replicates import _jobs_for

    jobs, metadata = replication_plan(replicate)
    assert metadata["seed"] == seed
    assert (jobs, metadata) == replication_plan(replicate, seed=seed)
    assert jobs == _jobs_for(replicate)
    assert metadata["plan_sha256"] == expected_digest
    assert len(jobs) == 240
    assert len(metadata["prose_first_tasks"]) == 12
    assert len(metadata["examples_first_tasks"]) == 12


@pytest.mark.parametrize("replicate, seed, expected_digest", [
    (2, 0, "0775af30c44fa02c489b603fb10c3c88ee29524d20a14346212c7a3107e6bd43"),
    (3, 0, "bdcaf893f6d3d915d4da07e6611b62df9002ab6aa924d49fb47d0b1aa5ca9339"),
    (2, 202702, "06eaafd6b488b2fdc1904a0cc4d7810c54b8198c29e18e8dd69adb35053d1955"),
    (3, 202703, "6d577769340b628e5bf784e550a17829a2f9c538b411f2c29b974be38eefabb8"),
    (3, 2030, "b0cf817cc3635e6d1f630886b66ab5d5c5d23e7f4a2f8d95940cf36659e3209f"),
])
def test_explicit_seeds_preserve_existing_plan_digests(replicate, seed, expected_digest):
    _, metadata = replication_plan(replicate, seed=seed)
    assert metadata["seed"] == seed
    assert metadata["plan_sha256"] == expected_digest


@pytest.mark.parametrize("replicate, explicit_seed, expected_seed", [
    (2, None, 202712),
    (3, None, 202713),
    (2, 0, 0),
    (3, 2030, 2030),
])
def test_cli_preview_records_default_and_explicit_seeds(
    replicate, explicit_seed, expected_seed, capsys, tmp_path, monkeypatch
):
    def reject_collection(*args, **kwargs):
        raise AssertionError("preview must not collect live responses")

    monkeypatch.setattr("scripts.run_composed_replication.collect_replication", reject_collection)
    directory = tmp_path / "preview"
    argv = ["--replicate", str(replicate), "--directory", str(directory)]
    if explicit_seed is not None:
        argv.extend(["--seed", str(explicit_seed)])
    assert main(argv) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["seed"] == expected_seed
    assert preview["plan_sha256"] == replication_plan(replicate, seed=expected_seed)[1]["plan_sha256"]
    assert preview["sent"] == 0
    assert not directory.exists()


def test_replication_ids_are_disjoint_from_the_original_panel():
    from scripts.composed_panel import ROUTES, plan

    original_ids = {request_id for request_id, _, _ in plan(ROUTES)}
    for replicate in (2, 3):
        repeated_ids = {request_id for request_id, _, _ in replication_plan(replicate)[0]}
        assert len(repeated_ids) == 240
        assert not (original_ids & repeated_ids)
