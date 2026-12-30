"""Inert input-pool tests without dataset execution or model calls."""

import copy
from hashlib import sha256
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts import build_humaneval_query_pool as pool
from scripts import prepare_humaneval_panel as preparation


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("input-pool construction is offline")
    monkeypatch.setattr("socket.create_connection", forbidden)
    monkeypatch.setattr("socket.socket.connect", forbidden)
    monkeypatch.setattr("urllib.request.urlopen", forbidden)


def test_literal_types_remain_distinct():
    assert pool.encode_literal(True) != pool.encode_literal(1)
    assert pool.encode_literal([1, 2]) != pool.encode_literal((1, 2))
    assert pool.encode_literal(None) == {"type": "none"}
    assert pool.encode_literal((0, 1)) == {
        "type": "tuple", "items": [{"type": "int", "value": 0}, {"type": "int", "value": 1}]
    }


@pytest.mark.parametrize("value", [1.0, float("nan"), {}, {1}, object(), 1 << 64, "\ud800"])
def test_unsupported_and_unbounded_literal_values_fail(value):
    with pytest.raises(ValueError):
        pool.encode_literal(value)


def test_recursive_and_deep_literal_values_fail():
    circular = []
    circular.append(circular)
    with pytest.raises(ValueError):
        pool.encode_literal(circular)
    deep = None
    for _ in range(20):
        deep = [deep]
    with pytest.raises(ValueError):
        pool.encode_literal(deep)
    with pytest.raises(ValueError):
        pool.encode_literal([0] * 5000)


def test_examples_are_parsed_without_calling_dataset_function():
    source = '''def function(numbers):
    """A fixed authored example.
    >>> function([1, -2])
    (0, 1)
    """
'''
    visible = pool.extract_visible_examples(source, "function", "HumanEval/8")
    assert visible == [{"args": [[1, -2]], "expected": pool.encode_literal((0, 1))}]


def test_longest_blank_output_has_one_documented_none_exception():
    source = '''def longest(strings):
    """Return None when the list is empty.
    >>> longest([])

    """
'''
    assert pool.extract_visible_examples(source, "longest", "HumanEval/12")[0]["expected"] == {"type": "none"}
    with pytest.raises(ValueError):
        pool.extract_visible_examples(source.replace("longest", "other"), "other", "HumanEval/99")


@pytest.mark.parametrize("call", [
    "other([1])", "function(imported)", "function(*[[1]])", "function(x=[1])",
    "function(__import__('os'))", "function([x for x in []])",
])
def test_nonliteral_or_mismatched_example_calls_fail(call):
    source = f'''def function(numbers):
    """Example.
    >>> {call}
    0
    """
'''
    with pytest.raises(ValueError):
        pool.extract_visible_examples(source, "function", "HumanEval/5")


def test_pool_inputs_are_deterministic_and_have_no_oracle_fields():
    for number, entry in preparation.SELECTED_TASKS:
        first = pool.generated_inputs(number)
        assert first == pool.generated_inputs(number)
        assert first
        assert len(first) <= pool.MAX_QUERY_INPUTS
        assert len({pool.canonical_bytes(row) for row in first}) == len(first)
        for args in first:
            assert type(args) is list
            pool.encode_literal(args)


def test_primary_restrictions_exclude_disputed_boundaries():
    assert all(args[1] for args in pool.generated_inputs(18))
    assert all(args[0] for args in pool.generated_inputs(6))
    assert all(args[0] for args in pool.generated_inputs(14))
    assert all(args[0] >= 0 for args in pool.generated_inputs(15))
    assert all(len(args[0]) == len(set(args[0])) for args in pool.generated_inputs(43))
    assert all(len(args[0]) >= 2 and args[0][-1] != 0 for args in pool.generated_inputs(62))


def test_stable_stratification_keeps_each_available_stratum():
    rows = {"small": [[[1]]], "large": [[[n, 0]] for n in range(1000)]}
    result = pool.stratified_inputs(5, rows, limit=8)
    assert [[1]] in result
    assert len(result) == 8
    assert result == pool.stratified_inputs(5, dict(reversed(tuple(rows.items()))), limit=8)


def test_bound_build_uses_only_prompt_text_and_metadata():
    prompt = '''def function(x):
    """Example.
    >>> function(0)
    0
    """
'''
    records = {f"HumanEval/{number}": {
        "task_id": f"HumanEval/{number}", "entry_point": entry,
        "prompt": prompt.replace("function", entry),
        "canonical_solution": "REFERENCE_MUST_NOT_ENTER_POOL",
        "test": "HIDDEN_TEST_MUST_NOT_ENTER_POOL",
    } for number, entry in preparation.SELECTED_TASKS}
    result = pool.build_pool(records, source_manifest_sha256="1" * 64)
    serialized = json.dumps(result)
    assert "REFERENCE_MUST_NOT_ENTER_POOL" not in serialized
    assert "HIDDEN_TEST_MUST_NOT_ENTER_POOL" not in serialized
    assert len(result["tasks"]) == 18
    assert result["oracle_status"] == "held_out_answers_absent"
    changed = copy.deepcopy(records)
    for row in changed.values():
        row["canonical_solution"] = "changed"
        row["test"] = "changed"
    assert pool.build_pool(changed, source_manifest_sha256="1" * 64) == result


def test_real_pinned_pool_rebuild_is_byte_identical():
    source = ROOT / "runs/humaneval" / preparation.SOURCE_COMMIT / "HumanEval.jsonl.gz"
    target = ROOT / "data/external_control/humaneval_query_pool.json"
    if not source.exists() or not target.exists():
        pytest.skip("real pinned cache and generated pool are local-only optional fixtures")
    manifest = ROOT / "data/external_control/humaneval_panel_manifest.json"
    records, _ = preparation.parse_records(preparation.read_bounded(source, preparation.MAX_COMPRESSED_BYTES))
    result = pool.build_pool(records, source_manifest_sha256=sha256(manifest.read_bytes()).hexdigest())
    assert pool.serialize_pool(result) == target.read_bytes()
    for row in result["tasks"]:
        keys = {pool.canonical_bytes(x["args"]) for x in row["visible_examples"]}
        assert not keys.intersection(pool.canonical_bytes(x["args"]) for x in row["query_inputs"])


def test_no_overwrite_cli_output(tmp_path, monkeypatch):
    target = tmp_path / "pool.json"
    target.write_bytes(b"original")
    monkeypatch.setattr(pool, "load_pinned_records", lambda: ({}, "1" * 64))
    monkeypatch.setattr(pool, "build_pool", lambda *a, **k: {"test": True})
    assert pool.main(["--output", str(target)]) == 2
    assert target.read_bytes() == b"original"
