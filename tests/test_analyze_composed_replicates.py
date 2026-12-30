"""Independent checks for the replicated query-replay analysis."""
from collections import Counter
from fractions import Fraction
import json

import pytest

from scripts import analyze_composed_replicates as analyzer
from scripts.run_composed_replication import replication_plan

from scripts.analyze_composed_replicates import (
    _assignment_parts,
    _increment_partition,
    _score_frozen_committees,
    QUERY_INPUTS,
)
from ucode.contract_benchmark import DOMAIN
from ucode.composed_contracts import COMPOSED_FAMILIES
from ucode.query_baselines import Candidate, CandidatePanel, choose_queries
from ucode.provider_registry import ProviderResponseRecord, prompt_digest


def write_replication_manifests(root, seeds):
    """Create synthetic manifests with no receipts or provider access."""
    for replicate, seed in seeds.items():
        _, metadata = replication_plan(replicate, seed=seed)
        directory = root / f"rep{replicate:02d}"
        directory.mkdir(parents=True)
        (directory / "replication-manifest.json").write_text(json.dumps({
            **metadata,
            "model_aliases_match_original_panel": True,
        }), encoding="utf-8")


def write_evaluation_failure_panel(root, *, expression=None):
    """Write a synthetic completed pair and a separate failed-service receipt."""
    root.mkdir()
    jobs = analyzer._jobs_for(1)
    completed = [job for job in jobs if job[1] == analyzer.ROUTES[0]][:2]
    response_text = json.dumps(["+", ["*", "x", 29], 31] if expression is None else expression)
    for request_id, route, prompt in completed:
        record = ProviderResponseRecord(
            request_id=request_id, provider_id=route,
            model_id="SYNTHETIC_MODEL_ID_CANARY",
            prompt_sha256=prompt_digest(prompt), response_text=response_text,
            finish_reason="stop", input_tokens=11, output_tokens=7,
            usage_metadata={"synthetic": "RESPONSE_METADATA_CANARY"},
        )
        (root / f"{request_id}.jsonl").write_text(json.dumps(record.to_json()) + "\n", encoding="utf-8")
    service_job = next(job for job in jobs
                       if job[1] == analyzer.ROUTES[1] and job[0].startswith("examples-"))
    request_id, route, prompt = service_job
    record = ProviderResponseRecord(
        request_id=request_id, provider_id=route, model_id="SYNTHETIC_MODEL_ID_CANARY",
        prompt_sha256=prompt_digest(prompt), response_text="", finish_reason="error",
        status="failed", error_category="SERVICE_ERROR_TEXT_CANARY",
    )
    (root / f"{request_id}.jsonl").write_text(json.dumps(record.to_json()) + "\n", encoding="utf-8")
    return response_text


@pytest.mark.parametrize("failure", [ValueError, TypeError, RecursionError, "replay_false"])
@pytest.mark.parametrize("exact_raises", [False, True])
def test_sparse_evaluation_failure_is_retained_without_exact_rescoring(
    tmp_path, monkeypatch, capsys, failure, exact_raises
):
    root = tmp_path / "original"
    response_text = write_evaluation_failure_panel(root)
    real_verify, real_replay = analyzer.verify, analyzer.replay
    exact_calls = []

    def synthetic_verify(task, expression):
        if task["variant"] == "exact":
            exact_calls.append(task["task_id"])
            if exact_raises:
                raise ValueError("EXACT_ERROR_TEXT_CANARY")
        elif failure != "replay_false":
            raise failure("EVALUATION_ERROR_TEXT_CANARY")
        return real_verify(task, expression)

    def synthetic_replay(task, expression, evidence):
        if task["variant"] == "sparse" and failure == "replay_false":
            return False
        return real_replay(task, expression, evidence)

    monkeypatch.setattr(analyzer, "verify", synthetic_verify)
    monkeypatch.setattr(analyzer, "replay", synthetic_replay)
    assert analyzer.main(["--original", str(root), "--replicates", "1"]) == 0
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert exact_calls == []
    assert report["overall"]["planned"] == 240
    assert report["overall"]["recorded"] == 3
    assert report["overall"]["completed_responses"] == 2
    assert report["overall"]["evaluation_failure"] == 2
    assert report["overall"]["service_failure"] == 1
    assert report["overall"]["missing"] == 237
    assert report["overall"]["input_tokens_total"] == 22
    assert report["overall"]["output_tokens_total"] == 14
    for key in ("exact", "sparse_only", "neither", "sparse_passing", "sparse_rejected"):
        assert report["overall"].get(key, 0) == 0
    assert report["pairwise_prompt_package_outcomes"]["evaluation_failure/evaluation_failure"] == 1
    query = report["examples_condition_one_query_replay"]
    assert query["counts"]["eligible_responses"] == 0
    assert query["counts"]["wrong_responses"] == 0
    assert query["counts"]["empty_committees"] == 24
    assert all(metrics["response_detection_rate"] is None for metrics in query["baselines"].values())
    for text in (response_text, "RESPONSE_METADATA_CANARY", "SYNTHETIC_MODEL_ID_CANARY",
                 "SERVICE_ERROR_TEXT_CANARY", "EVALUATION_ERROR_TEXT_CANARY", "EXACT_ERROR_TEXT_CANARY"):
        assert text not in captured.out + captured.err
    assert captured.err == ""


def test_sparse_evaluation_failure_does_not_retain_an_expression(tmp_path, monkeypatch):
    root = tmp_path / "original"
    write_evaluation_failure_panel(root)

    def reject_evaluation(task, expression):
        raise ValueError("EVALUATION_ERROR_TEXT_CANARY")

    monkeypatch.setattr(analyzer, "verify", reject_evaluation)
    tasks = {task["task_id"]: task for task in analyzer.build_composed_tasks()
             if task["variant"] == "sparse"}
    rows = analyzer._load_panel(root, 1, analyzer._jobs_for(1), tasks)
    failures = [row for row in rows if row["status"] == "evaluation_failure"]
    assert len(failures) == 2
    assert all(row["expression"] is None and row["sparse_outputs"] is None
               and row["sparse_proved"] is False for row in failures)


def test_exact_scoring_checks_failure_status_even_with_a_retained_expression(tmp_path, monkeypatch):
    root = tmp_path / "original"
    write_evaluation_failure_panel(root)
    real_load = analyzer._load_panel
    verification_variants = []

    def reject_evaluation(task, expression):
        verification_variants.append(task["variant"])
        if task["variant"] == "exact":
            raise AssertionError("evaluation failures must not reach exact verification")
        raise ValueError("EVALUATION_ERROR_TEXT_CANARY")

    def retain_failed_expression(*args, **kwargs):
        rows = real_load(*args, **kwargs)
        for row in rows:
            if row["status"] == "evaluation_failure":
                row["expression"] = "x"
        return rows

    monkeypatch.setattr(analyzer, "verify", reject_evaluation)
    monkeypatch.setattr(analyzer, "_load_panel", retain_failed_expression)
    report = analyzer.analyze_panel(original_root=root, replicates=(1,))
    assert verification_variants == ["sparse", "sparse"]
    assert report["overall"]["evaluation_failure"] == 2
    assert report["pairwise_prompt_package_outcomes"]["evaluation_failure/evaluation_failure"] == 1


@pytest.mark.parametrize("passes_sparse, outcome", [(True, "exact"), (False, "neither")])
def test_completed_sparse_evaluation_still_receives_exact_scoring(
    tmp_path, monkeypatch, passes_sparse, outcome
):
    expression = None
    if passes_sparse:
        request_id, route, _ = analyzer._jobs_for(1)[0]
        _, task_id = analyzer._assignment_parts(request_id, route, 1)
        family, parameter = task_id.removesuffix("-sparse").rsplit("-", 1)
        expression = COMPOSED_FAMILIES[family][1](int(parameter))
    root = tmp_path / "original"
    write_evaluation_failure_panel(root, expression=expression)
    real_verify = analyzer.verify
    verification_variants = []

    def record_verification(task, expression):
        verification_variants.append(task["variant"])
        return real_verify(task, expression)

    monkeypatch.setattr(analyzer, "verify", record_verification)
    report = analyzer.analyze_panel(original_root=root, replicates=(1,))
    assert verification_variants == ["sparse", "sparse", "exact", "exact"]
    assert report["overall"].get("evaluation_failure", 0) == 0
    assert report["overall"]["sparse_passing" if passes_sparse else "sparse_rejected"] == 2
    assert report["overall"][outcome] == 2
    assert report["pairwise_prompt_package_outcomes"][f"{outcome}/{outcome}"] == 1
    assert report["examples_condition_one_query_replay"]["counts"]["eligible_responses"] == int(passes_sparse)


@pytest.mark.parametrize("replicate, seed", [
    (2, 202712), (3, 202713), (2, 0), (3, 0), (2, 202702), (3, 202703), (3, 2030),
])
def test_analyzer_uses_actual_manifest_seed_without_offset(tmp_path, replicate, seed):
    jobs, metadata = replication_plan(replicate, seed=seed)
    assert analyzer._jobs_for(replicate, seed=seed) == jobs
    write_replication_manifests(tmp_path / "replications", {replicate: seed})
    report = analyzer.analyze_panel(
        original_root=tmp_path / "original",
        replication_root=tmp_path / "replications",
        replicates=(replicate,),
    )
    assert report["plan_sha256_by_replicate"] == {str(replicate): metadata["plan_sha256"]}
    assert report["planned_slots"] == 240
    assert report["interim"] is True
    assert report["repeatability"]["prose"]["pairwise_category_agreement"] is None


def test_two_draw_analysis_labels_interim_and_preserves_denominators(tmp_path):
    write_replication_manifests(tmp_path / "replications", {2: 202712})
    report = analyzer.analyze_panel(
        original_root=tmp_path / "original",
        replication_root=tmp_path / "replications",
        replicates=(1, 2),
    )
    assert report["replicates"] == [1, 2]
    assert report["interim"] is True
    assert report["planned_slots"] == report["overall"]["planned"] == 480
    assert report["overall"]["missing"] == 480
    assert report["overall"]["recorded"] == 0
    assert set(report["plan_sha256_by_replicate"]) == {"1", "2"}
    assert set(report["by_replicate"]) == {"1", "2"}
    assert all(counts["planned"] == counts["missing"] == 240
               for counts in report["by_replicate"].values())
    assert sum(report["pairwise_prompt_package_outcomes"].values()) == 240
    assert any("Interim" in limitation for limitation in report["limitations"])
    assert not any("Three repeated draws" in limitation for limitation in report["limitations"])


@pytest.mark.parametrize("evaluation_fails", [False, True])
def test_by_replicate_partitions_keep_draws_distinct_and_sum_to_overall(
    tmp_path, monkeypatch, evaluation_fails
):
    original = tmp_path / "original"
    response_text = write_evaluation_failure_panel(original)
    replications = tmp_path / "replications"
    write_replication_manifests(replications, {2: 202712})
    request_id, route, prompt = analyzer._jobs_for(2)[0]
    syntax_text = "SYNTHETIC_SYNTAX_TEXT_CANARY"
    record = ProviderResponseRecord(
        request_id=request_id, provider_id=route, model_id="SYNTHETIC_MODEL_ID_CANARY",
        prompt_sha256=prompt_digest(prompt), response_text=syntax_text,
        finish_reason="stop", input_tokens=5, output_tokens=3,
    )
    (replications / "rep02" / f"{request_id}.jsonl").write_text(
        json.dumps(record.to_json()) + "\n", encoding="utf-8"
    )
    if evaluation_fails:
        def reject_evaluation(task, expression):
            raise ValueError("EVALUATION_ERROR_TEXT_CANARY")

        monkeypatch.setattr(analyzer, "verify", reject_evaluation)
    report = analyzer.analyze_panel(
        original_root=original, replication_root=replications, replicates=(1, 2),
    )
    assert set(report["by_replicate"]) == {"1", "2"}
    first, second = report["by_replicate"]["1"], report["by_replicate"]["2"]
    assert first["planned"] == second["planned"] == 240
    assert first["recorded"] == 3
    assert first["completed_responses"] == 2
    assert first["service_failure"] == 1
    assert first["missing"] == 237
    assert first["evaluation_failure" if evaluation_fails else "neither"] == 2
    assert first.get("syntax_failure", 0) == 0
    assert second["recorded"] == second["completed_responses"] == second["syntax_failure"] == 1
    assert second["missing"] == 239
    assert second.get("service_failure", 0) == second.get("evaluation_failure", 0) == 0
    combined = Counter()
    for partition in report["by_replicate"].values():
        combined.update(partition)
        assert partition["planned"] == sum(partition.get(key, 0) for key in (
            "missing", "interrupted", "receipt_failure", "service_failure",
            "syntax_failure", "evaluation_failure", "exact", "sparse_only", "neither",
        ))
        assert partition["completed_responses"] == sum(partition.get(key, 0) for key in (
            "syntax_failure", "evaluation_failure", "exact", "sparse_only", "neither",
        ))
    assert combined == Counter(report["overall"])
    assert combined["input_tokens_total"] == 27
    assert combined["output_tokens_total"] == 17
    serialized = json.dumps(report)
    for text in (response_text, syntax_text, "SYNTHETIC_MODEL_ID_CANARY",
                 "SERVICE_ERROR_TEXT_CANARY", "EVALUATION_ERROR_TEXT_CANARY"):
        assert text not in serialized


def test_default_analysis_requires_all_three_manifests(tmp_path):
    root = tmp_path / "replications"
    write_replication_manifests(root, {2: 202712})
    with pytest.raises(ValueError, match="replication manifest is missing"):
        analyzer.analyze_panel(original_root=tmp_path / "original", replication_root=root)
    write_replication_manifests(root, {3: 202713})
    report = analyzer.analyze_panel(original_root=tmp_path / "original", replication_root=root)
    assert report["replicates"] == [1, 2, 3]
    assert report["interim"] is False
    assert report["planned_slots"] == report["overall"]["planned"] == 720
    assert set(report["plan_sha256_by_replicate"]) == {"1", "2", "3"}
    assert set(report["by_replicate"]) == {"1", "2", "3"}
    assert all(partition["planned"] == 240 for partition in report["by_replicate"].values())


@pytest.mark.parametrize("replicates", [(), (1, 1), (2, 3, 2), (0,), (4,), (True,), ("2",)])
def test_analysis_rejects_invalid_replicate_selection_before_loading(monkeypatch, replicates):
    def reject_loading():
        raise AssertionError("invalid selections must fail before loading tasks")

    monkeypatch.setattr(analyzer, "build_composed_tasks", reject_loading)
    with pytest.raises(ValueError, match="nonempty unique choices"):
        analyzer.analyze_panel(replicates=replicates)


@pytest.mark.parametrize("seed", [None, True, "202713"])
def test_manifest_requires_an_actual_integer_seed(tmp_path, seed):
    root = tmp_path / "replications"
    write_replication_manifests(root, {3: 202713})
    path = root / "rep03" / "replication-manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["seed"] = seed
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="integer plan seed"):
        analyzer.analyze_panel(replication_root=root, replicates=(3,))


def test_manifest_seed_digest_mismatch_still_fails(tmp_path):
    root = tmp_path / "replications"
    write_replication_manifests(root, {3: 202713})
    path = root / "rep03" / "replication-manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["seed"] = 202714
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="plan digest mismatch"):
        analyzer.analyze_panel(replication_root=root, replicates=(3,))


@pytest.mark.parametrize("selection, expected, interim", [
    ([], [1, 2, 3], False),
    (["--replicates", "1", "2"], [1, 2], True),
    (["--replicates", "3"], [3], True),
])
def test_cli_selects_draws_and_declares_interim(tmp_path, capsys, selection, expected, interim):
    root = tmp_path / "replications"
    write_replication_manifests(root, {rep: 202710 + rep for rep in expected if rep != 1})
    assert analyzer.main([
        "--original", str(tmp_path / "original"), "--replications", str(root), *selection,
    ]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["replicates"] == expected
    assert report["interim"] is interim
    assert report["planned_slots"] == 240 * len(expected)
    assert set(report["by_replicate"]) == {str(rep) for rep in expected}


@pytest.mark.parametrize("selection", [[], ["1", "1"], ["0"], ["4"]])
def test_cli_rejects_empty_duplicate_or_invalid_draws(selection, capsys):
    with pytest.raises(SystemExit) as error:
        analyzer.main(["--replicates", *selection])
    assert error.value.code == 2
    assert capsys.readouterr().out == ""


def test_cli_default_does_not_silently_fall_back_to_two_draws(tmp_path, capsys):
    root = tmp_path / "replications"
    write_replication_manifests(root, {2: 202712})
    with pytest.raises(SystemExit) as error:
        analyzer.main(["--original", str(tmp_path / "original"), "--replications", str(root)])
    assert error.value.code == 2
    assert capsys.readouterr().out == ""


def test_assignment_id_parsing_keeps_condition_task_and_route_separate():
    assert _assignment_parts(
        "rep02-examples-composed_signed_square_ramp-3-sparse-moonshot_kimi",
        "moonshot_kimi",
        2,
    ) == ("examples", "composed_signed_square_ramp-3-sparse")
    assert _assignment_parts(
        "prose-composed_folded_peak-2-sparse-openai", "openai", 1
    ) == ("prose", "composed_folded_peak-2-sparse")


def test_replay_scores_only_after_choices_and_keeps_response_class_denominators():
    panel = CandidatePanel(
        QUERY_INPUTS,
        (
            Candidate("correct", (0,) * len(QUERY_INPUTS)),
            Candidate("wrong-at-first", (1,) + (0,) * (len(QUERY_INPUTS) - 1)),
            Candidate("wrong-at-second", (0, 1) + (0,) * (len(QUERY_INPUTS) - 2)),
        ),
    )
    frozen = (("toy-sparse", panel, choose_queries(panel, seed=7)),)
    exact_tasks = {
        "toy-exact": {"obligations": [[x, 0] for x in DOMAIN]}
    }
    result = _score_frozen_committees(frozen, exact_tasks)
    assert result["counts"]["committees"] == 1
    assert result["counts"]["eligible_responses"] == 3
    assert result["counts"]["wrong_responses"] == 2
    assert result["counts"]["wrong_behaviors"] == 2
    assert result["baselines"]["uniform_random"]["response_detection_rate"] == Fraction(1, len(QUERY_INPUTS))
    assert result["baselines"]["uniform_random"]["behavior_detection_rate"] == Fraction(1, len(QUERY_INPUTS))


def test_assignment_partition_retains_service_failures_and_model_failures():
    counts = Counter()
    _increment_partition(counts, {
        "eligibility_status": "service_failure",
        "recorded": True,
        "record": None,
    })
    _increment_partition(counts, {
        "eligibility_status": "sparse_passing",
        "recorded": True,
        "record": None,
        "outcome": "sparse_only",
    })
    assert counts["planned"] == 2
    assert counts["recorded"] == 2
    assert counts["service_failure"] == 1
    assert counts["completed_responses"] == 1
    assert counts["sparse_passing"] == 1
    assert counts["sparse_only"] == 1
