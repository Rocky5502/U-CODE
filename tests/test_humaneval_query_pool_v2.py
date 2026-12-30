"""Response-blind v2 HumanEval input-pool tests.

These tests inspect only inert source metadata and literal input frames. They
do not execute dataset functions, candidate code, hidden tests, or model APIs.
"""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import socket
from unittest.mock import patch

import pytest

from scripts import build_humaneval_query_pool_v2 as pool
from scripts import prepare_humaneval_panel as preparation


ROOT = Path(__file__).resolve().parents[1]
V1_PATH = ROOT / "data/external_control/humaneval_query_pool.json"
V1_SHA256 = "3c03fe637ae2f5b13d34e45758c3031d2662a89d1ac3639b281a34d0b6e7d2d0"
SOURCE_MANIFEST_SHA256 = "f01f3b326a55cb0b5c0e192a1fcba70f381718c2fae241d79c0b068d946da383"
INITIAL_V2_SHA256 = "0a22e201fbef22f54481cbfbe7fea6a4af34b9dbc43ed8d766a30752703797ff"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("v2 pool construction must be offline")

    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)


def _args_for(manifest, task_id):
    row = next(task for task in manifest["tasks"] if task["task_id"] == task_id)
    return [item["args"] for item in row["query_inputs"]]


def _task_for(manifest, task_id):
    return next(task for task in manifest["tasks"] if task["task_id"] == task_id)


def _synthetic_records(output_text):
    records = {}
    for number, entry in preparation.SELECTED_TASKS:
        mandatory_keys = {
            pool.canonical_bytes(item) for item in pool.MANDATORY_CASES.get(number, ())
        }
        args = next(
            item for item in pool.v1.generated_inputs(number)
            if pool.canonical_bytes(item) not in mandatory_keys
        )
        call = f"{entry}({', '.join(repr(argument) for argument in args)})"
        prompt = (
            f"def {entry}(*args):\n"
            f'    """Synthetic inert prompt.\n'
            f"    >>> {call}\n"
            f"    {output_text}\n"
            f'    """\n'
        )
        records[f"HumanEval/{number}"] = {
            "task_id": f"HumanEval/{number}",
            "entry_point": entry,
            "prompt": prompt,
            "canonical_solution": f"synthetic reference {number}",
            "test": f"synthetic hidden test {number}",
        }
    return records


def _forbidden_manifest_keys(value):
    forbidden = {"expected", "answer", "answers", "oracle", "reference", "canonical_solution", "test"}
    if isinstance(value, dict):
        for key, child in value.items():
            assert key not in forbidden
            _forbidden_manifest_keys(child)
    elif isinstance(value, list):
        for child in value:
            _forbidden_manifest_keys(child)


def test_v1_and_initial_v2_bytes_are_unchanged_and_v2_1_has_a_distinct_destination():
    initial_v2 = ROOT / "data/external_control/humaneval_query_pool_v2.json"
    assert pool.DEFAULT_OUTPUT not in {V1_PATH, initial_v2}
    for path, expected in ((V1_PATH, V1_SHA256), (initial_v2, INITIAL_V2_SHA256)):
        if path.exists():
            assert sha256(path.read_bytes()).hexdigest() == expected
    assert pool.DEFAULT_OUTPUT == ROOT / "data/external_control/humaneval_query_pool_v2_1.json"


def test_real_pool_is_bound_to_exact_pinned_source_and_contains_no_answers():
    source = ROOT / "runs/humaneval" / preparation.SOURCE_COMMIT / "HumanEval.jsonl.gz"
    if not source.exists():
        pytest.skip("optional upstream files are not bundled")
    records, source_digest = pool.load_pinned_records()
    manifest = pool.build_pool(records, source_manifest_sha256=source_digest)

    assert source_digest == SOURCE_MANIFEST_SHA256
    assert manifest["schema_version"] == 2
    assert manifest["frame_version"] == "2.1"
    assert manifest["source_repository"] == "openai/human-eval"
    assert manifest["source_commit"] == "b9453e8f1865df0a0057a1383767caa400acfbcf"
    assert [task["task_id"] for task in manifest["tasks"]] == [
        f"HumanEval/{number}" for number, _ in preparation.SELECTED_TASKS
    ]
    _forbidden_manifest_keys(manifest)


def test_required_cases_are_present_exactly_and_marked_mandatory():
    records, source_digest = _synthetic_records('opaque output'), SOURCE_MANIFEST_SHA256
    manifest = pool.build_pool(records, source_manifest_sha256=source_digest)
    for task_id, required_cases in pool.MANDATORY_CASES.items():
        row = _task_for(manifest, f"HumanEval/{task_id}")
        by_id = {item["input_id"]: item["args"] for item in row["query_inputs"]}
        mandatory = [by_id[input_id] for input_id in row["mandatory_input_ids"]]
        assert mandatory == list(required_cases)
        assert all(case in [item["args"] for item in row["query_inputs"]] for case in required_cases)


@pytest.mark.parametrize(
    ("task_id", "case"),
    [
        ("HumanEval/7", [["zabcx"], "abc"]),
        ("HumanEval/29", [["prefix", "xprefix", "prelude"], "pre"]),
        ("HumanEval/12", [["aa", "b", "cc"]]),
        ("HumanEval/18", ["aaaaa", "aaa"]),
        ("HumanEval/33", [[7, -3, 5, -1, 2, 6, -1]]),
        ("HumanEval/37", [[7, -3, 2, 5, 2, -1, 6]]),
        ("HumanEval/40", [[0, 0, 1]]),
        ("HumanEval/40", [[0, 0, 0]]),
        ("HumanEval/43", [[1, -1, 3]]),
        ("HumanEval/43", [[1, 2, 3]]),
        ("HumanEval/56", ["><"]),
        ("HumanEval/56", ["<<<>>>"]),
        ("HumanEval/62", [[0, -1, 1, -1, 1]]),
    ],
)
def test_each_documented_case_is_in_the_frozen_pool(task_id, case):
    records, source_digest = _synthetic_records('opaque output'), SOURCE_MANIFEST_SHA256
    manifest = pool.build_pool(records, source_manifest_sha256=source_digest)
    assert case in _args_for(manifest, task_id)


def test_every_task_is_deterministic_unique_and_bounded():
    records, source_digest = _synthetic_records('opaque output'), SOURCE_MANIFEST_SHA256
    first = pool.build_pool(records, source_manifest_sha256=source_digest)
    second = pool.build_pool(records, source_manifest_sha256=source_digest)
    assert pool.serialize_pool(first) == pool.serialize_pool(second)
    for task in first["tasks"]:
        inputs = task["query_inputs"]
        assert 1 <= len(inputs) <= pool.MAX_QUERY_INPUTS
        assert [item["input_id"] for item in inputs] == list(range(len(inputs)))
        assert len({pool.canonical_bytes(item["args"]) for item in inputs}) == len(inputs)
        assert task["query_input_count"] == len(inputs)
        assert task["input_sha256"] == sha256(
            pool.canonical_bytes([item["args"] for item in inputs])
        ).hexdigest()
        assert set(task["mandatory_input_ids"]).issubset(range(len(inputs)))
        for item in inputs:
            pool.validate_input_domain(int(task["task_id"].split("/")[1]), item["args"])


def test_every_additional_input_is_disjoint_from_visible_prompt_calls():
    records, source_digest = _synthetic_records('opaque output'), SOURCE_MANIFEST_SHA256
    manifest = pool.build_pool(records, source_manifest_sha256=source_digest)
    for task in manifest["tasks"]:
        record = records[task["task_id"]]
        visible = {
            pool.canonical_bytes(args)
            for args in pool.extract_prompt_call_inputs(record["prompt"], record["entry_point"])
        }
        additional = {pool.canonical_bytes(item["args"]) for item in task["query_inputs"]}
        assert visible.isdisjoint(additional), task["task_id"]


def test_mandatory_case_that_duplicates_a_visible_call_is_rejected():
    records = _synthetic_records("opaque output")
    record = records["HumanEval/56"]
    lines = record["prompt"].splitlines()
    call_line = next(index for index, line in enumerate(lines) if ">>>" in line)
    lines[call_line] = "    >>> correct_bracketing('<<<>>>')"
    record["prompt"] = "\n".join(lines) + "\n"
    with pytest.raises(ValueError, match="mandatory input duplicates"):
        pool.build_pool(records, source_manifest_sha256=SOURCE_MANIFEST_SHA256)


def test_selection_does_not_depend_on_prompt_outputs_or_reference_and_test_fields():
    records = _synthetic_records("first opaque output")
    first = pool.build_pool(records, source_manifest_sha256=SOURCE_MANIFEST_SHA256)
    changed = deepcopy(records)
    for record in changed.values():
        record["canonical_solution"] = "changed reference bytes"
        record["test"] = "changed hidden test bytes"
        # Keep each prompt call fixed while changing all displayed outcomes.
        record["prompt"] = record["prompt"].replace("first opaque output", "opaque output")
    second = pool.build_pool(changed, source_manifest_sha256=SOURCE_MANIFEST_SHA256)
    assert {t["task_id"]: [x["args"] for x in t["query_inputs"]] for t in first["tasks"]} == {
        t["task_id"]: [x["args"] for x in t["query_inputs"]] for t in second["tasks"]
    }


@pytest.mark.parametrize(
    ("task_number", "args"),
    [
        (7, [["caf\u00e9"], "a"]),
        (7, [["abc"], ""]),
        (15, [-1]),
        (15, [True]),
        (18, ["abc", ""]),
        (29, [["prefix"], ""]),
        (43, [[0, 0]]),
        (56, [""]),
        (56, ["<x>"]),
        (62, [[1, 0]]),
        (62, [[1]]),
        (33, [[1, 2, 3, 4, 5, 6, 7, 8]]),
    ],
)
def test_off_domain_inputs_are_rejected(task_number, args):
    with pytest.raises(ValueError):
        pool.validate_input_domain(task_number, args)


def test_bad_source_identity_and_digest_are_rejected():
    records, source_digest = _synthetic_records('opaque output'), SOURCE_MANIFEST_SHA256
    with pytest.raises(ValueError):
        pool.build_pool(records, source_manifest_sha256="0" * 64)
    changed = deepcopy(records)
    changed["HumanEval/7"]["entry_point"] = "wrong"
    with pytest.raises(ValueError):
        pool.build_pool(changed, source_manifest_sha256=source_digest)


def test_cli_will_not_overwrite_an_existing_destination(tmp_path, monkeypatch):
    destination = tmp_path / "pool.json"
    destination.write_bytes(b"keep me")
    monkeypatch.setattr(pool, "load_pinned_records", lambda: ({}, SOURCE_MANIFEST_SHA256))
    monkeypatch.setattr(pool, "build_pool", lambda *args, **kwargs: {"tasks": []})
    assert pool.main(["--output", str(destination)]) == 2
    assert destination.read_bytes() == b"keep me"


def test_checked_in_manifest_matches_rebuild_byte_for_byte():
    target = pool.DEFAULT_OUTPUT
    if not target.exists():
        pytest.skip("the v2 manifest is generated after the test-first checks")
    records, source_digest = pool.load_pinned_records()
    rebuilt = pool.build_pool(records, source_manifest_sha256=source_digest)
    assert target.read_bytes() == pool.serialize_pool(rebuilt)
