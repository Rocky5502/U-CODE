"""Bounded numeric snapshots, with independent replay and privacy checks."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from random import Random
import shutil
import subprocess
import sys

import pytest

from scripts import export_query_behavior_snapshot as exporter
from scripts import replay_query_behavior_snapshot as offline
from scripts import replay_composed_queries as original
from scripts import analyze_composed_replicates as pooled
from scripts.composed_panel import ROUTES, plan
from scripts.run_composed_replication import replication_plan
from ucode.composed_contracts import COMPOSED_FAMILIES
from ucode.provider_registry import ProviderResponseRecord, prompt_digest


ROOT = Path(__file__).resolve().parents[1]
TASK = "composed_deadzone_cap-2-sparse"
CANARIES = ("RAW_RESPONSE_CANARY", "MODEL_CANARY", "METADATA_CANARY",
            "SERVICE_ERROR_CANARY", "/Users/private-person/secret", "REQUEST_CANARY")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("network access is forbidden")
    for name in ("socket.create_connection", "socket.socket.connect", "urllib.request.urlopen"):
        monkeypatch.setattr(name, forbidden)


def write_draw(root, jobs, replicate):
    root.mkdir(parents=True)
    for request_id, route, prompt in jobs:
        condition, task_id = pooled._assignment_parts(request_id, route, replicate)
        family, parameter = task_id.removesuffix("-sparse").rsplit("-", 1)
        response = json.dumps(COMPOSED_FAMILIES[family][1](int(parameter)))
        status = "completed"
        if task_id == TASK and condition == "examples":
            position = ROUTES.index(route)
            if position < 2:
                response = json.dumps(["min", 2, ["abs", "x"]])
            elif position == 2:
                response = "RAW_RESPONSE_CANARY /Users/private-person/secret REQUEST_CANARY"
            elif position == 3:
                response, status = "", "failed"
            else:
                response = "32"
        record = ProviderResponseRecord(
            request_id=request_id, provider_id=route, model_id="MODEL_CANARY-" + route,
            prompt_sha256=prompt_digest(prompt), response_text=response, status=status,
            finish_reason="stop" if status == "completed" else "error",
            error_category="SERVICE_ERROR_CANARY" if status == "failed" else None,
            usage_metadata={"private": "METADATA_CANARY"},
        )
        (root / (request_id + ".jsonl")).write_text(
            json.dumps(record.to_json()) + "\n", encoding="utf-8")


@pytest.fixture(scope="module")
def fixture_panel(tmp_path_factory):
    root = tmp_path_factory.mktemp("behavior-panel")
    first, replications = root / "original", root / "replications"
    write_draw(first, plan(ROUTES), 1)
    jobs, metadata = replication_plan(2)
    write_draw(replications / "rep02", jobs, 2)
    (replications / "rep02" / "replication-manifest.json").write_text(
        json.dumps({**metadata, "model_aliases_match_original_panel": True}), encoding="utf-8")
    return first, replications


@pytest.fixture(scope="module")
def snapshot(fixture_panel):
    first, replications = fixture_panel
    return exporter.build_snapshot(original_root=first, replication_root=replications)


def reseal(snapshot):
    for section in offline.HASHED_SECTIONS:
        snapshot[section + "_sha256"] = offline.digest(snapshot[section])
    snapshot["snapshot_sha256"] = offline.digest(
        {key: value for key, value in snapshot.items() if key != "snapshot_sha256"})
    return snapshot


def test_deterministic_sanitized_complete_and_strict(snapshot, fixture_panel, monkeypatch):
    first, replications = fixture_panel
    strict_calls = []
    real_read = exporter.strict_analyzer._read_receipt

    def observed(path):
        strict_calls.append(path)
        return real_read(path)

    monkeypatch.setattr(exporter.strict_analyzer, "_read_receipt", observed)
    again = exporter.build_snapshot(original_root=first, replication_root=replications)
    assert offline.serialize(snapshot) == offline.serialize(again)
    assert len(strict_calls) == 720
    assert {path.parent for path in strict_calls} == {first, replications / "rep02"}
    assert len(snapshot["selection"]["slots"]) == 480
    assert len(snapshot["frozen_choices"]) == 72
    assert snapshot["selection"]["replicates"] == [1, 2]
    text = offline.serialize(snapshot)
    for forbidden in (*CANARIES, *ROUTES, str(first), str(replications),
                      "response_text", "request_id", "elapsed_seconds", "reported_model"):
        assert forbidden not in text
    assert snapshot["provenance"]["source_sha256"]["selector"] == hashlib.sha256(
        (ROOT / "src/ucode/query_baselines.py").read_bytes()).hexdigest()


def assert_original_equal(actual, expected):
    assert actual["receipt_counts"] == expected["receipt_counts"]
    for condition in ("prose", "examples"):
        a, b = actual["by_condition"][condition], expected["by_condition"][condition]
        assert a["counts"] == b["counts"]
        assert a["baselines"] == b["baselines"]
        assert a["receipt_counts"] == b["receipt_counts"]
        for left, right in zip(a["tasks"], b["tasks"]):
            assert left["counts"] == right["counts"]
            assert left["baselines"] == right["baselines"]


def test_exact_metrics_match_existing_analyses(snapshot, fixture_panel):
    first, replications = fixture_panel
    report = offline.replay_snapshot(snapshot)
    assert_original_equal(report["original"], original.replay_queries(first))
    expected = pooled.analyze_panel(original_root=first, replication_root=replications,
                                    replicates=(1, 2))
    assert report["pooled"]["examples_condition_one_query_replay"] == expected[
        "examples_condition_one_query_replay"]
    for group in ("overall", "by_condition", "by_replicate"):
        def projection(value):
            if "planned" in value:
                return {key: count for key, count in value.items()
                        if not key.startswith(("input_tokens", "output_tokens")) and count}
            return {key: projection(item) for key, item in value.items()}
        assert projection(report["accounting"][group]) == projection(expected[group])


def test_frozen_choices_do_not_consult_references(snapshot):
    changed = copy.deepcopy(snapshot)
    changed["reference_labels"]["tasks"][0]["outputs"][1] += 1
    assert offline.freeze_choices(changed["selection"]) == snapshot["frozen_choices"]
    # Scoring consumes the frozen choices directly. The selector is a validator.
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(offline, "freeze_choices", lambda selection: (_ for _ in ()).throw(
            AssertionError("scoring must not rerun selection")))
        assert offline.score_validated_snapshot(snapshot)["original"]["by_condition"]


@pytest.mark.parametrize("mutation", [
    lambda a: a["selection"]["slots"].pop(),
    lambda a: a["selection"]["slots"].append(a["selection"]["slots"][0]),
    lambda a: a["selection"]["vectors"].append(a["selection"]["vectors"][0]),
    lambda a: a["selection"]["slots"][0].update(candidate_id="RAW_RESPONSE_CANARY"),
    lambda a: a["selection"].update(query_inputs=list(reversed(a["selection"]["query_inputs"]))),
    lambda a: a["selection"]["query_inputs"].__setitem__(0, True),
    lambda a: a["selection"]["vectors"][0]["outputs"].__setitem__(0, 1.5),
    lambda a: a["selection"]["vectors"][0]["outputs"].__setitem__(0, True),
    lambda a: a["selection"]["vectors"][0]["outputs"].__setitem__(0, 1 << 193),
    lambda a: a["selection"]["vectors"][0]["outputs"].pop(),
    lambda a: a["selection"]["slots"][0].update(status="unknown"),
    lambda a: a["reference_labels"]["tasks"].append(a["reference_labels"]["tasks"][0]),
    lambda a: a["reference_labels"]["slot_outcomes"][0].update(outcome="neither"),
    lambda a: a["accounting"]["overall"].update(planned=479),
    lambda a: a["provenance"]["source_sha256"].update(selector="z" * 64),
    lambda a: a["provenance"].update(private_path="/Users/private-person/secret"),
    lambda a: a["frozen_choices"][0]["choices"][0].update(query_spend=True),
    lambda a: a["frozen_choices"][0]["choices"][0].update(selected_input=123),
    lambda a: a["frozen_choices"][0]["choices"][0]["choice_distribution"][0][
        "probability"].update(denominator=0),
    lambda a: a["frozen_choices"][0]["choices"][0]["choice_distribution"].append(
        a["frozen_choices"][0]["choices"][0]["choice_distribution"][0]),
])
def test_resealed_schema_and_semantic_tampering_rejected(snapshot, mutation):
    changed = copy.deepcopy(snapshot)
    mutation(changed)
    with pytest.raises(ValueError):
        offline.replay_snapshot(reseal(changed))


def test_unsealed_tamper_rejected(snapshot):
    changed = copy.deepcopy(snapshot)
    changed["selection"]["vectors"][0]["outputs"][0] += 1
    with pytest.raises(ValueError):
        offline.replay_snapshot(changed)


@pytest.mark.parametrize("payload", [
    '{"schema":"x","schema":"y"}', '{"a":{"x":1,"x":2}}',
    '{"x":NaN}', '{"x":Infinity}', '{"x":1.0}', '{"x":1e99}',
    '{"x":' + '9' * 100 + '}', '[' * 40 + '0' + ']' * 40,
])
def test_strict_json_rejection(payload):
    with pytest.raises(ValueError):
        offline.loads_snapshot(payload)


def test_file_byte_integer_and_tree_bounds(snapshot, tmp_path):
    path = tmp_path / "too-large.json"
    path.write_bytes(b" " * (offline.MAX_BYTES + 1))
    with pytest.raises(ValueError):
        offline.load_snapshot(path)
    with pytest.raises(ValueError):
        offline.loads_snapshot('{"x":' + str(offline.MAX_ABS_OUTPUT + 1) + '}')
    changed = copy.deepcopy(snapshot)
    changed["selection"]["slots"][0]["extra"] = "unrecognized"
    with pytest.raises(ValueError):
        offline.replay_snapshot(reseal(changed))


def test_independent_selector_conformance_for_empty_duplicate_and_tied_panels():
    rng = Random(812)
    baseline = exporter.query_baselines
    for size in range(11):
        for trial in range(20):
            population = [tuple(rng.randrange(-2, 3) for _ in offline.QUERY_INPUTS)
                          for _ in range(1 + trial % 5)]
            rows = tuple(rng.choice(population) for _ in range(size))
            panel = baseline.CandidatePanel(offline.QUERY_INPUTS, tuple(
                baseline.Candidate(f"c{i}", row) for i, row in enumerate(rows)))
            choices = baseline.choose_queries(panel, seed=0)
            expected = [{
                "baseline": arm, "selected_input": choices[arm].selected_input,
                "query_spend": choices[arm].query_spend,
                "tied_inputs": list(choices[arm].tied_inputs),
                "choice_distribution": [{"input": x, "probability": {
                    "numerator": p.numerator, "denominator": p.denominator}}
                    for x, p in choices[arm].choice_distribution],
            } for arm in offline.BASELINES]
            assert offline._independent_choices(rows, offline.QUERY_INPUTS, 0) == expected


def test_empty_committees_keep_all_assigned_slots_and_null_rates(snapshot):
    changed = copy.deepcopy(snapshot)
    for slot in changed["selection"]["slots"]:
        slot["status"] = "service_failure"
    changed["selection"]["vectors"] = []
    changed["reference_labels"]["slot_outcomes"] = []
    changed["frozen_choices"] = offline.freeze_choices(changed["selection"])
    changed["accounting"] = offline.derive_accounting(
        changed["selection"], changed["reference_labels"])
    result = offline.replay_snapshot(reseal(changed))
    assert result["accounting"]["overall"]["service_failure"] == 480
    groups = [result["original"]["by_condition"][condition]
              for condition in offline.CONDITIONS]
    groups.append(result["pooled"]["examples_condition_one_query_replay"])
    for group in groups:
        assert group["counts"]["empty_committees"] == 24
        assert group["counts"]["wrong_responses"] == 0
        for metrics in group["baselines"].values():
            assert metrics["query_spend"] == 0
            assert metrics["response_detection_rate"] is None
            assert metrics["expected_wrong_response_detections"] == {"numerator": 0, "denominator": 1}


def test_clean_standalone_replay(snapshot, tmp_path):
    script = tmp_path / "replay_query_behavior_snapshot.py"
    shutil.copyfile(ROOT / "scripts/replay_query_behavior_snapshot.py", script)
    source, destination = tmp_path / "snapshot.json", tmp_path / "result.json"
    source.write_text(offline.serialize(snapshot), encoding="utf-8")
    sha = hashlib.sha256(source.read_bytes()).hexdigest()
    command = [sys.executable, "-I", "-S", str(script), str(source), "--expected-sha256", sha,
               "--output", str(destination)]
    result = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout == result.stderr == ""
    assert json.loads(destination.read_text()) == offline.replay_snapshot(snapshot)
    before = destination.read_bytes()
    assert subprocess.run(command, cwd=tmp_path, capture_output=True).returncode != 0
    assert destination.read_bytes() == before
    source.write_text(source.read_text().replace('"retrospective": true', '"retrospective":false'))
    bad = subprocess.run(command[:-2], cwd=tmp_path, capture_output=True, text=True)
    assert bad.returncode != 0
    assert all(canary not in bad.stdout + bad.stderr for canary in CANARIES)


def test_export_refuses_incomplete_mismatched_and_extra_receipts(fixture_panel, tmp_path):
    first, replications = fixture_panel
    copied = tmp_path / "original"
    shutil.copytree(first, copied)
    target = next(copied.glob("*.jsonl"))
    original_bytes = target.read_bytes()
    target.write_bytes(b"")
    with pytest.raises(ValueError):
        exporter.build_snapshot(original_root=copied, replication_root=replications)
    target.write_bytes(original_bytes)
    a = json.loads(original_bytes)
    a["prompt_sha256"] = "0" * 64
    target.write_text(json.dumps(a), encoding="utf-8")
    with pytest.raises(ValueError):
        exporter.build_snapshot(original_root=copied, replication_root=replications)
    target.write_bytes(original_bytes)
    (copied / "unassigned.jsonl").write_bytes(original_bytes)
    with pytest.raises(ValueError):
        exporter.build_snapshot(original_root=copied, replication_root=replications)


def test_replication_receipts_and_manifest_are_strict(fixture_panel, tmp_path):
    first, replications = fixture_panel
    copied = tmp_path / "replications"
    shutil.copytree(replications, copied)
    target = next((copied / "rep02").glob("*.jsonl"))
    payload = target.read_bytes()
    target.write_bytes(b"")
    with pytest.raises(ValueError):
        exporter.build_snapshot(original_root=first, replication_root=copied)
    target.unlink()
    with pytest.raises(ValueError):
        exporter.build_snapshot(original_root=first, replication_root=copied)
    target.write_bytes(payload)
    record = json.loads(payload)
    record["model_id"] = "MODEL_CANARY_changed"
    target.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ValueError):
        exporter.build_snapshot(original_root=first, replication_root=copied)
    target.write_bytes(payload)
    manifest = copied / "rep02/replication-manifest.json"
    metadata = json.loads(manifest.read_text())
    metadata["plan_sha256"] = "0" * 64
    manifest.write_text(json.dumps(metadata), encoding="utf-8")
    with pytest.raises(ValueError):
        exporter.build_snapshot(original_root=first, replication_root=copied)


def test_export_cli_exclusive_outputs_and_sanitized_failures(fixture_panel, tmp_path, capsys, monkeypatch):
    first, replications = fixture_panel
    destination = tmp_path / "snapshot.json"
    arguments = ["--original", str(first), "--replications", str(replications),
                 "--output", str(destination)]
    assert exporter.main(arguments) == 0
    assert capsys.readouterr().out == ""
    before = destination.read_bytes()
    with pytest.raises(SystemExit):
        exporter.main(arguments)
    assert destination.read_bytes() == before
    monkeypatch.setattr(exporter, "build_snapshot", lambda **kwargs: (_ for _ in ()).throw(
        ValueError("RAW_RESPONSE_CANARY /Users/private-person/secret")))
    with pytest.raises(SystemExit):
        exporter.main(arguments)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert all(canary not in captured.err for canary in CANARIES)


def test_recorded_panel_matches_saved_original_and_pooled_summaries():
    first = ROOT / "runs/composed-paired-v1"
    replications = ROOT / "runs/composed-replications"
    saved_original = ROOT / "dist/figures/composed_query_replay_summary.json"
    saved_pooled = replications / "interim-rep01-rep02-exact-ranking-analysis.json"
    if not all(path.is_file() for path in (saved_original, saved_pooled)) or not first.is_dir():
        pytest.skip("recorded receipts and saved summaries are optional local evidence")
    a = exporter.build_snapshot(original_root=first, replication_root=replications)
    report = offline.replay_snapshot(a)
    expected_original = json.loads(saved_original.read_text())
    expected_pooled = json.loads(saved_pooled.read_text())
    assert_original_equal(report["original"], expected_original)
    assert a["provenance"]["plan_sha256_by_replicate"]["1"] == expected_original["plan_sha256"]
    assert a["provenance"]["receipts_sha256_by_replicate"]["1"] == expected_original["receipts_sha256"]
    assert a["provenance"]["plan_sha256_by_replicate"] == expected_pooled["plan_sha256_by_replicate"]
    assert report["pooled"]["examples_condition_one_query_replay"] == expected_pooled[
        "examples_condition_one_query_replay"]
