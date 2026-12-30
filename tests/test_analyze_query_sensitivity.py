"""Synthetic offline checks for post hoc matched query sensitivity."""
from fractions import Fraction
from itertools import permutations
import json

import pytest

from scripts import analyze_composed_replicates as paired
from scripts import analyze_query_sensitivity as sensitivity
from scripts.run_composed_replication import replication_plan
from ucode.composed_contracts import COMPOSED_FAMILIES
from ucode.contract_benchmark import digest
from ucode.provider_registry import ProviderResponseRecord, prompt_digest
from ucode.query_baselines import Candidate, CandidatePanel


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("network and API access are forbidden")

    monkeypatch.setattr("socket.create_connection", forbidden)
    monkeypatch.setattr("socket.socket.connect", forbidden)
    monkeypatch.setattr("urllib.request.urlopen", forbidden)


def make_panel(rows, inputs=(-1, 1, 2)):
    return CandidatePanel(tuple(inputs), tuple(Candidate(f"c{i}", tuple(row)) for i, row in enumerate(rows)))


def score(rows, truth, *, task_id="task", family="authored-family", inputs=(-1, 1, 2)):
    frozen = sensitivity.freeze_committee(task_id, family, make_panel(rows, inputs))
    return sensitivity.score_committee(frozen, dict(zip(inputs, truth)))


def fraction(value):
    return Fraction(value["numerator"], value["denominator"])


def write_manifest(root, *, seed=202712):
    jobs, metadata = replication_plan(2, seed=seed)
    directory = root / "rep02"
    directory.mkdir(parents=True)
    path = directory / "replication-manifest.json"
    path.write_text(json.dumps({**metadata, "model_aliases_match_original_panel": True}), encoding="utf-8")
    return path, jobs


def write_receipt(root, job, response="0", *, failed=False, **overrides):
    root.mkdir(parents=True, exist_ok=True)
    request_id, route, prompt = job
    record = ProviderResponseRecord(
        request_id=request_id, provider_id=route, model_id="MODEL_TEXT_CANARY",
        reported_model="REPORTED_MODEL_CANARY", prompt_sha256=prompt_digest(prompt),
        response_text="" if failed else response, finish_reason="error" if failed else "stop",
        status="failed" if failed else "completed",
        error_category="SERVICE_ERROR_CANARY" if failed else None,
        usage_metadata={"synthetic": "RESPONSE_METADATA_CANARY"},
    ).to_json()
    record.update(overrides)
    path = root / f"{request_id}.jsonl"
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")
    return path


def reference_for(job, replicate=1):
    request_id, route, _ = job
    _, task_id = paired._assignment_parts(request_id, route, replicate)
    family, parameter = task_id.removesuffix("-sparse").rsplit("-", 1)
    return json.dumps(COMPOSED_FAMILIES[family][1](int(parameter)))


def test_tie_control_and_floor_cost_use_matched_exact_distributions():
    task = score(((0, 0, 0),) * 4 + ((1, 1, 0),), (0, 1, 0))
    arms = task["arms"]
    assert task["maximizing_inputs"] == (-1, 1)
    assert task["maximum_distinct_behavior_gini"] == Fraction(1, 2)
    assert arms[sensitivity.DETERMINISTIC]["expected_wrong_response_detections"] == 1
    assert arms[sensitivity.RANDOMIZED_TIES]["expected_wrong_response_detections"] == Fraction(5, 2)
    assert arms[sensitivity.UNIFORM]["expected_wrong_response_detections"] == Fraction(5, 3)
    assert arms[sensitivity.GUARDED]["expected_wrong_response_detections"] == Fraction(25, 12)
    assert task["guarded_vs_uniform"]["response_expected_detection_difference"] == Fraction(5, 12)
    assert arms[sensitivity.GUARDED]["inspection_floor"] == Fraction(1, 6)
    assert arms[sensitivity.GUARDED]["required_inspection_floor"] == Fraction(1, 6)
    summary = sensitivity.aggregate_tasks([task])
    assert summary["tie_effect_with_matched_fallback"]["response_expected_detection_difference"] == Fraction(3, 2)
    costs = {row["lambda"]: row for row in summary["matched_lambda_floor_cost"]}
    assert costs[Fraction(1, 2)]["response_expected_detection_difference"] == Fraction(5, 12)
    assert costs[Fraction(1, 2)]["behavior_expected_detection_difference"] == Fraction(1, 6)
    assert costs[Fraction(1, 2)]["expected_gini_cost"] == Fraction(1, 12)
    for level in sensitivity.DEFAULT_LAMBDAS:
        arm = arms[sensitivity.lambda_name(level)]
        expected = ((1 - level) * arms[sensitivity.RANDOMIZED_TIES]["expected_wrong_response_detections"]
                    + level * arms[sensitivity.UNIFORM]["expected_wrong_response_detections"])
        assert arm["expected_wrong_response_detections"] == expected
        assert arm["query_spend"] == 1
        assert arm["inspection_floor"] >= level / 3
    assert all(arm["query_spend"] == 1 for arm in arms.values())


def test_multivalue_mathematical_ties_are_independent_of_candidate_order():
    rows = ((0, 1, 0), (0, 1, 1), (0, 2, 0), (1, 1, 0), (2, 0, 0))
    original = sensitivity.freeze_committee("task", "family", make_panel(rows, (-2, 5, 9)))
    assert original.maximum_gain == Fraction(14, 25)
    assert original.maximizing_inputs == (-2, 5)
    for ordered in permutations(rows):
        changed = sensitivity.freeze_committee("task", "family", make_panel(ordered, (-2, 5, 9)))
        assert changed.policies == original.policies


def test_zero_gain_uniform_fallback_is_separate_from_deterministic_control():
    task = score(((0, 0, 0),) * 3, (0, 0, 1))
    assert task["gain_zero"] is True
    assert task["unanimous"] is True
    assert task["guarded_distribution_differs_from_uniform"] is False
    uniform = task["arms"][sensitivity.UNIFORM]
    assert task["arms"][sensitivity.DETERMINISTIC]["expected_wrong_response_detections"] == 0
    for name in (sensitivity.DETERMINISTIC_FALLBACK, sensitivity.RANDOMIZED_TIES,
                 *(sensitivity.lambda_name(level) for level in sensitivity.DEFAULT_LAMBDAS)):
        assert task["arms"][name]["distribution"] == uniform["distribution"]
        assert task["arms"][name]["query_spend"] == 1
    assert sensitivity.aggregate_tasks([task])["uniform_fallback_effect"]["response_expected_detection_difference"] == 1


def test_single_influential_task_disappears_under_whole_family_deletion():
    influence = score(((0, 0, 0),) * 4 + ((1, 1, 0),), (0, 1, 0), task_id="influence", family="family-a")
    neutral = score(((1, 0, 0),) * 10, (0, 0, 0), task_id="neutral", family="family-b")
    empty = score((), (0, 0, 0), task_id="sibling", family="family-a")
    summary = sensitivity.sensitivity_summary([influence, neutral, empty])
    assert summary["nonzero_guarded_vs_uniform_task_ids"] == ["influence"]
    difference = summary["aggregate"]["guarded_vs_uniform"]
    assert difference["response_rate_difference"] == Fraction(1, 36)
    assert difference["behavior_rate_difference"] == Fraction(1, 18)
    assert difference["response_rate_difference"] != Fraction(1, 24)  # Unweighted mean of task rates.
    deleted = {row["excluded_authored_family"]: row for row in summary["leave_one_family_out"]}
    assert deleted["family-a"]["excluded_task_ids"] == ["influence", "sibling"]
    assert deleted["family-a"]["guarded_vs_uniform"]["response_rate_difference"] == 0
    assert deleted["family-b"]["guarded_vs_uniform"]["response_rate_difference"] == Fraction(1, 12)
    assert summary["behavior_strata"]["unanimous"]["counts"]["wrong_responses"] == 10
    assert summary["behavior_strata"]["diverse"]["counts"]["wrong_responses"] == 5


def test_negative_gain_and_negative_floor_cost_are_preserved():
    task = score(((0, 0, 0),) * 4 + ((1, 1, 0),), (0, 0, 1))
    assert task["guarded_vs_uniform"]["response_expected_detection_difference"] == Fraction(-2, 3)
    cost = next(row for row in sensitivity.aggregate_tasks([task])["matched_lambda_floor_cost"]
                if row["lambda"] == Fraction(1, 2))
    assert cost["response_expected_detection_difference"] == Fraction(-2, 3)


def test_empty_and_correct_only_committees_have_null_detection_rates():
    empty = score((), (0, 0, 0))
    correct = score(((0, 0, 0),), (0, 0, 0))
    assert empty["gain_zero"] is None
    for name in sensitivity.ARM_NAMES:
        assert empty["arms"][name]["query_spend"] == 0
        assert correct["arms"][name]["query_spend"] == 1
        assert empty["arms"][name]["response_detection_rate"] is None
        assert correct["arms"][name]["behavior_detection_rate"] is None
    summary = sensitivity.sensitivity_summary([empty])
    assert summary["leave_one_family_out"][0]["guarded_vs_uniform"]["response_rate_difference"] is None


def test_all_committees_freeze_before_any_truth_scoring(tmp_path, monkeypatch):
    events = []
    real_freeze, real_score = sensitivity.freeze_committee, sensitivity.score_committee

    def freeze(*args, **kwargs):
        assert "score" not in events
        events.append("freeze")
        return real_freeze(*args, **kwargs)

    def evaluate(*args, **kwargs):
        assert events.count("freeze") == 24
        events.append("score")
        return real_score(*args, **kwargs)

    monkeypatch.setattr(sensitivity, "freeze_committee", freeze)
    monkeypatch.setattr(sensitivity, "score_committee", evaluate)
    report = sensitivity.analyze_sensitivity(original_root=tmp_path / "original")
    assert events == ["freeze"] * 24 + ["score"] * 24
    assert report["aggregate"]["counts"]["empty_committees"] == 24


def test_all_assigned_failure_states_remain_and_no_raw_text_leaks(tmp_path, monkeypatch):
    root = tmp_path / "original"
    jobs = sensitivity._jobs_for(1)
    write_receipt(root, jobs[0], failed=True)
    (root / f"{jobs[1][0]}.jsonl").write_text("MALFORMED_RECEIPT_CANARY", encoding="utf-8")
    (root / f"{jobs[2][0]}.jsonl").write_text("", encoding="utf-8")
    write_receipt(root, jobs[3], "SYNTAX_RESPONSE_CANARY")
    write_receipt(root, jobs[4], "31")
    write_receipt(root, jobs[5], "0")
    write_receipt(root, jobs[6], reference_for(jobs[6]))
    real_verify = paired.verify

    def sometimes_fail(task, expression):
        if expression == 31:
            raise TypeError("EVALUATION_ERROR_CANARY")
        return real_verify(task, expression)

    monkeypatch.setattr(paired, "verify", sometimes_fail)
    report = sensitivity.analyze_sensitivity(original_root=root)
    counts = report["assigned_slots"]["overall"]
    assert counts["planned"] == 240
    assert counts["recorded"] == 5
    assert counts["completed_responses"] == 4
    assert counts["missing"] == 233
    assert all(counts[status] == 1 for status in sensitivity.STATUSES if status != "missing")
    assert sum(counts[status] for status in sensitivity.STATUSES) == counts["planned"]
    assert report["aggregate"]["counts"]["eligible_responses"] == 1
    assert all(arm["query_spend"] == 1 for arm in report["aggregate"]["arms"].values())
    assert report["reproducibility"]["replicate_inputs"]["1"]["receipt_inventory"]["present_files"] == 7
    serialized = json.dumps(report)
    for marker in ("MALFORMED_RECEIPT_CANARY", "SYNTAX_RESPONSE_CANARY", "MODEL_TEXT_CANARY",
                   "REPORTED_MODEL_CANARY", "SERVICE_ERROR_CANARY", "EVALUATION_ERROR_CANARY",
                   "RESPONSE_METADATA_CANARY", '"response_text"', '"outputs"'):
        assert marker not in serialized
    assert report["posthoc"] and report["exploratory"] and report["first_party"] and report["interim"]


@pytest.mark.parametrize("field, value", [
    ("request_id", "wrong-id"), ("provider_id", "wrong-route"), ("prompt_sha256", "0" * 64),
])
def test_receipt_identity_mismatches_fail_closed(tmp_path, field, value):
    root = tmp_path / "original"
    write_receipt(root, sensitivity._jobs_for(1)[0], **{field: value})
    with pytest.raises(ValueError, match="identity or prompt digest mismatch"):
        sensitivity.analyze_sensitivity(original_root=root)


def test_extra_receipts_are_rejected(tmp_path):
    root = tmp_path / "original"
    root.mkdir()
    (root / "unexpected.jsonl").write_text("EXTRA_CANARY", encoding="utf-8")
    with pytest.raises(ValueError, match="unexpected receipt"):
        sensitivity.analyze_sensitivity(original_root=root)


@pytest.mark.parametrize("replicates", [(), (2,), (1, 1), (2, 1), (1, 2, 3), (True,), ("1",)])
def test_replicate_validation_precedes_data_loading(monkeypatch, replicates):
    def forbidden():
        raise AssertionError("invalid replicate choice reached task loading")

    monkeypatch.setattr(sensitivity, "build_composed_tasks", forbidden)
    with pytest.raises(ValueError, match="replicates must be"):
        sensitivity.analyze_sensitivity(replicates=replicates)


@pytest.mark.parametrize("field, value", [
    ("seed", None), ("seed", True), ("seed", 202713), ("replicate", 3),
    ("slots", 239), ("slots", 240.0), ("task_count", 23), ("task_count", 24.0), ("routes", []),
    ("plan_sha256", "0" * 64), ("model_aliases_match_original_panel", False),
])
def test_invalid_replication_manifest_is_rejected(tmp_path, field, value):
    root = tmp_path / "replications"
    path, _ = write_manifest(root)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest[field] = value
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="manifest"):
        sensitivity.analyze_sensitivity(original_root=tmp_path / "original", replication_root=root, replicates=(1, 2))


@pytest.mark.parametrize("seed", [0, 202712, 12345])
def test_pooled_analysis_uses_actual_recorded_seed_and_is_deterministic(tmp_path, seed):
    root = tmp_path / "replications"
    path, jobs = write_manifest(root, seed=seed)
    args = {"original_root": tmp_path / "original", "replication_root": root, "replicates": (1, 2)}
    first = sensitivity.analyze_sensitivity(**args)
    assert first == sensitivity.analyze_sensitivity(**args)
    inputs = first["reproducibility"]["replicate_inputs"]["2"]
    assert inputs["plan_seed"] == seed
    assert inputs["plan_sha256"] == digest(jobs)
    assert first["assigned_slots"]["overall"]["planned"] == 480
    assert set(first["assigned_slots"]["by_replicate"]) == {"1", "2"}
    assert all(task["assigned_examples"]["planned"] == 10 for task in first["tasks"])


def test_missing_second_manifest_is_not_silently_ignored(tmp_path):
    with pytest.raises(FileNotFoundError):
        sensitivity.analyze_sensitivity(original_root=tmp_path / "original",
                                        replication_root=tmp_path / "replications", replicates=(1, 2))


def test_receipt_symlinks_are_rejected(tmp_path):
    root = tmp_path / "original"
    root.mkdir()
    target = tmp_path / "outside"
    target.write_text("SYNTHETIC_OUTSIDE_CANARY", encoding="utf-8")
    (root / f"{sensitivity._jobs_for(1)[0][0]}.jsonl").symlink_to(target)
    with pytest.raises(ValueError, match="symlinks"):
        sensitivity.analyze_sensitivity(original_root=root)


def test_changed_receipts_are_rejected(tmp_path, monkeypatch):
    real_inventory = sensitivity._inventory
    calls = []

    def changed(*args):
        inventory = real_inventory(*args)
        calls.append(True)
        if len(calls) == 2:
            inventory["sha256"] = "changed"
        return inventory

    monkeypatch.setattr(sensitivity, "_inventory", changed)
    with pytest.raises(ValueError, match="inventory changed"):
        sensitivity.analyze_sensitivity(original_root=tmp_path / "original")


def test_changed_analysis_dependencies_are_rejected(tmp_path, monkeypatch):
    calls = []

    def changed():
        calls.append(True)
        return {"synthetic.py": "first" if len(calls) == 1 else "second"}

    monkeypatch.setattr(sensitivity, "_code_hashes", changed)
    with pytest.raises(ValueError, match="dependencies changed"):
        sensitivity.analyze_sensitivity(original_root=tmp_path / "original")


def test_output_created_during_analysis_is_not_overwritten(tmp_path, monkeypatch):
    output = tmp_path / "output.json"

    def collision(**kwargs):
        output.write_text("EXISTING_SYNTHETIC_OUTPUT", encoding="utf-8")
        return {"replicates": [1], "aggregate": {"counts": {}}}

    monkeypatch.setattr(sensitivity, "analyze_sensitivity", collision)
    with pytest.raises(SystemExit):
        sensitivity.main(["--output", str(output)])
    assert output.read_text(encoding="utf-8") == "EXISTING_SYNTHETIC_OUTPUT"


def test_cli_writes_exact_rationals_and_refuses_overwrite(tmp_path, capsys):
    output = tmp_path / "sensitivity.json"
    argv = ["--original", str(tmp_path / "original"), "--output", str(output)]
    assert sensitivity.main(argv) == 0
    original = output.read_bytes()
    report = json.loads(original)
    assert fraction(report["aggregate"]["arms"][sensitivity.UNIFORM]["expected_wrong_response_detections"]) == 0

    def assert_no_float(value):
        assert type(value) is not float
        if isinstance(value, dict):
            for item in value.values():
                assert_no_float(item)
        elif isinstance(value, list):
            for item in value:
                assert_no_float(item)

    assert_no_float(report)
    capsys.readouterr()
    with pytest.raises(SystemExit) as error:
        sensitivity.main(argv)
    assert error.value.code == 2
    assert output.read_bytes() == original
    assert "CANARY" not in capsys.readouterr().err


@pytest.mark.parametrize("values", [[], ["2"], ["1", "1"], ["2", "1"], ["3"]])
def test_cli_rejects_invalid_replicates_without_writing(tmp_path, values):
    output = tmp_path / "output.json"
    with pytest.raises(SystemExit) as error:
        sensitivity.main(["--replicates", *values, "--output", str(output)])
    assert error.value.code == 2
    assert not output.exists()


def test_cli_errors_do_not_expose_receipt_text(tmp_path, capsys):
    root = tmp_path / "original"
    write_receipt(root, sensitivity._jobs_for(1)[0], request_id="IDENTITY_TEXT_CANARY")
    output = tmp_path / "output.json"
    with pytest.raises(SystemExit):
        sensitivity.main(["--original", str(root), "--output", str(output)])
    captured = capsys.readouterr()
    assert "CANARY" not in captured.out + captured.err
    assert not output.exists()
