"""Synthetic-only tests for the separated HumanEval query analysis adapter.

All records below are inert JSON strings. These tests never execute dataset,
candidate, reference, or test code and do not contact a model API.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

from scripts import humaneval_query_analysis as analysis


TASK = "HumanEval/synthetic"
POOL = {TASK: (0, 1)}
EXECUTION_DIGEST = "a" * 64


def _candidate_document(*, outcomes=None, failed=False):
    if outcomes is None:
        outcomes = (("\"A\"", "\"A\""), ("\"B\"", "\"B\""))
    candidates = [
        {
            "candidate_id": "candidate-a",
            "candidate_status": "completed",
            "parse_status": "valid",
            "visible_examples_status": "pass",
            "query_outcomes": [
                {"input_id": input_id, "outcome": outcome}
                for input_id, outcome in enumerate(outcomes[0])
            ],
        },
        {
            "candidate_id": "candidate-b",
            "candidate_status": "completed",
            "parse_status": "valid",
            "visible_examples_status": "pass",
            "query_outcomes": [
                {"input_id": input_id, "outcome": outcome}
                for input_id, outcome in enumerate(outcomes[1])
            ],
        },
    ]
    if failed:
        candidates.append(
            {
                "candidate_id": "candidate-failed",
                "candidate_status": "provider_failed",
                "parse_status": "not_applicable",
                "visible_examples_status": "not_run",
                "query_outcomes": [],
            }
        )
    return {
        "schema_version": 1,
        "dataset": "HumanEval",
        "source_commit": analysis.SOURCE_COMMIT,
        "pool_sha256": analysis.POOL_SHA256,
        "execution_manifest_sha256": EXECUTION_DIGEST,
        "tasks": [{"task_id": TASK, "candidates": candidates}],
    }


def _truth_document(outcomes=("\"A\"", "\"A\"")):
    return {
        "schema_version": 1,
        "dataset": "HumanEval",
        "source_commit": analysis.SOURCE_COMMIT,
        "pool_sha256": analysis.POOL_SHA256,
        "tasks": [
            {
                "task_id": TASK,
                "query_outcomes": [
                    {"input_id": input_id, "outcome": outcome}
                    for input_id, outcome in enumerate(outcomes)
                ],
            }
        ],
    }


def _write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, separators=(",", ":")), encoding="utf-8")


@pytest.fixture(autouse=True)
def synthetic_pool(monkeypatch):
    monkeypatch.setattr(analysis, "load_pool", lambda: POOL)


def test_freeze_then_score_flow_and_exact_finite_scoring(tmp_path):
    candidates_path = tmp_path / "candidates.json"
    freeze_path = tmp_path / "freeze.json"
    truth_path = tmp_path / "truth.json"
    score_path = tmp_path / "score.json"
    _write_json(candidates_path, _candidate_document(failed=True))
    _write_json(truth_path, _truth_document())

    frozen = analysis.freeze_file(candidates_path, freeze_path)
    assert frozen["status"] == "frozen"
    assert frozen["tasks"] == 1
    assert frozen["eligible_candidates"] == 2
    assert frozen["oracle_labels_read"] is False
    freeze_artifact = json.loads(freeze_path.read_text(encoding="utf-8"))
    assert freeze_artifact["candidate_file_sha256"] == hashlib.sha256(
        candidates_path.read_bytes()
    ).hexdigest()
    assert freeze_artifact["failure_accounting"] == {
        TASK: {"assigned": 3, "eligible": 2}
    }
    assert freeze_artifact["candidate_code_executed_by_this_tool"] is False
    assert freeze_artifact["oracle_labels_read_by_this_stage"] is False

    scored = analysis.score_files(candidates_path, freeze_path, truth_path, score_path)
    assert scored["status"] == "scored"
    assert scored["candidate_code_executed"] is False
    artifact = json.loads(score_path.read_text(encoding="utf-8"))
    task = artifact["result"]["per_task"][0]
    assert task["counts"]["candidate_instances"] == 2
    assert task["counts"]["wrong_responses"] == 1
    assert task["counts"]["wrong_behaviors"] == 1
    for policy_metrics in task["policies"].values():
        assert policy_metrics["wrong_responses"] == 1
        assert policy_metrics["expected_wrong_response_detections"] == {
            "numerator": 1,
            "denominator": 1,
        }
        assert policy_metrics["response_detection_rate"] == {
            "numerator": 1,
            "denominator": 1,
        }
        assert policy_metrics["expected_wrong_behavior_detections"] == {
            "numerator": 1,
            "denominator": 1,
        }


def test_freeze_does_not_consult_oracle_labels(tmp_path, monkeypatch):
    candidates_path = tmp_path / "candidates.json"
    freeze_path = tmp_path / "freeze.json"
    _write_json(candidates_path, _candidate_document())

    def forbidden(*args, **kwargs):
        raise AssertionError("freeze stage consulted reference outcomes")

    monkeypatch.setattr(analysis, "_validate_truth", forbidden)
    report = analysis.freeze_file(candidates_path, freeze_path)
    assert report["oracle_labels_read"] is False
    assert freeze_path.is_file()


def test_failure_accounting_excludes_ineligible_candidates_from_panels(tmp_path):
    candidates_path = tmp_path / "candidates.json"
    freeze_path = tmp_path / "freeze.json"
    _write_json(candidates_path, _candidate_document(failed=True))

    analysis.freeze_file(candidates_path, freeze_path)
    artifact = json.loads(freeze_path.read_text(encoding="utf-8"))
    assert artifact["failure_accounting"][TASK] == {"assigned": 3, "eligible": 2}
    panel_record = artifact["snapshot"]["panels"][0]
    assert [candidate["candidate_id"] for candidate in panel_record["candidates"]] == [
        "candidate-a",
        "candidate-b",
    ]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda value: value.update(unregistered_field="rejected"),
        lambda value: value["tasks"][0].update(unregistered_field="rejected"),
        lambda value: value["tasks"][0]["candidates"][0].update(extra="rejected"),
        lambda value: value.update(schema_version=True),
        lambda value: value["tasks"][0]["candidates"][0]["query_outcomes"][0].update(
            input_id=True
        ),
    ],
    ids=("top-level-extra", "task-extra", "candidate-extra", "bool-version", "bool-input-id"),
)
def test_candidate_schema_rejects_extra_fields_and_bool_integer_substitutions(mutate):
    value = _candidate_document()
    mutate(value)
    with pytest.raises(analysis.AnalysisError):
        analysis._validate_candidates(value, POOL)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda value: value.update(extra="rejected"),
        lambda value: value["tasks"][0].update(extra="rejected"),
        lambda value: value.update(schema_version=True),
        lambda value: value["tasks"][0]["query_outcomes"][0].update(input_id=True),
    ],
    ids=("top-level-extra", "task-extra", "bool-version", "bool-input-id"),
)
def test_truth_schema_rejects_extra_fields_and_bool_integer_substitutions(mutate):
    value = _truth_document()
    mutate(value)
    with pytest.raises(analysis.AnalysisError):
        analysis._validate_truth(value, POOL)


@pytest.mark.parametrize(
    "bad_json",
    [
        '{"schema_version":1,"schema_version":1}',
        '{"schema_version":NaN}',
        '{not-json',
    ],
    ids=("duplicate-key", "nonfinite-json", "malformed-json"),
)
def test_json_reader_rejects_duplicate_keys_nonfinite_values_and_malformed_json(
    tmp_path, bad_json
):
    path = tmp_path / "bad.json"
    path.write_text(bad_json, encoding="utf-8")
    with pytest.raises(analysis.AnalysisError):
        analysis._read_json(path, 4096)


def test_score_rejects_candidate_file_changed_after_freezing(tmp_path):
    candidates_path = tmp_path / "candidates.json"
    freeze_path = tmp_path / "freeze.json"
    truth_path = tmp_path / "truth.json"
    score_path = tmp_path / "score.json"
    original = _candidate_document()
    _write_json(candidates_path, original)
    _write_json(truth_path, _truth_document())
    analysis.freeze_file(candidates_path, freeze_path)

    changed = copy.deepcopy(original)
    changed["execution_manifest_sha256"] = "b" * 64
    _write_json(candidates_path, changed)
    with pytest.raises(analysis.AnalysisError, match="candidate file differs"):
        analysis.score_files(candidates_path, freeze_path, truth_path, score_path)
    assert not score_path.exists()


def test_candidate_digest_is_bound_to_exact_file_bytes(tmp_path):
    candidates_path = tmp_path / "candidates.json"
    freeze_path = tmp_path / "freeze.json"
    value = _candidate_document()
    _write_json(candidates_path, value)
    first_bytes = candidates_path.read_bytes()
    analysis.freeze_file(candidates_path, freeze_path)

    # Whitespace changes preserve parsed data but must invalidate the binding.
    candidates_path.write_text(json.dumps(value, indent=2), encoding="utf-8")
    assert candidates_path.read_bytes() != first_bytes
    with pytest.raises(analysis.AnalysisError, match="candidate file differs"):
        analysis.score_files(
            candidates_path,
            freeze_path,
            tmp_path / "missing-truth.json",
            tmp_path / "score.json",
        )


def test_ineligible_candidate_with_outcomes_is_rejected():
    value = _candidate_document(failed=True)
    failed_candidate = value["tasks"][0]["candidates"][-1]
    failed_candidate["query_outcomes"] = [{"input_id": 0, "outcome": "null"}]
    with pytest.raises(analysis.AnalysisError, match="ineligible candidate"):
        analysis._validate_candidates(value, POOL)


def test_noncanonical_outcome_string_is_rejected():
    value = _candidate_document()
    value["tasks"][0]["candidates"][0]["query_outcomes"][0]["outcome"] = ' {"x":1}'
    with pytest.raises(analysis.AnalysisError, match="canonical JSON"):
        analysis._validate_candidates(value, POOL)
