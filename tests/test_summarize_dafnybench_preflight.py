"""Synthetic-only validation tests for the source-free preflight summary."""

import copy
import hashlib
import json
import sys
from pathlib import Path

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import summarize_dafnybench_preflight as summary


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def encode(value):
    return json.dumps(value, sort_keys=True, allow_nan=False).encode()


def diagnostics(**changes):
    result = {
        "summary_count": 1, "verified_obligations": 2, "verification_errors": 0,
        "external_timeout": False, "verifier_timeout_reported": False,
        "inconclusive_reported": False, "warning_messages": 0,
        "warnings_as_errors_reported": False, "unrecognized_summary_suffix": False,
    }
    result.update(changes)
    return result


def fixture(task_count=2, *, census=False):
    tasks = []
    records = []
    task_results = []
    pairs = [("VERIFIED", "VERIFICATION_FAILED"), ("VERIFIED", "SOURCE_ERROR")]
    for index in range(task_count):
        statuses = pairs[index % len(pairs)]
        task_id = f"{index:03d}"
        truth_id = f"{(index + 1) % 44:03d}" if census and index < 44 else task_id
        task = {"task_id": task_id, "ground_truth_task_id": truth_id, "provisional_group": f"group{index}",
                "upstream_verifies_without_hints": False}
        for variant, status in zip(summary.VARIANTS, statuses):
            source_hash = digest(f"synthetic-source-{task_id}-{variant}")
            suffix = "_no_hints" if variant == "hints_removed" else ""
            task[f"{variant}_path"] = f"DafnyBench/dataset/{variant}/task{task_id}{suffix}.dfy"
            task[f"{variant}_sha256"] = source_hash
            diagnostic = diagnostics()
            if status == "VERIFICATION_FAILED":
                diagnostic = diagnostics(verified_obligations=1, verification_errors=1)
                code = 4
            elif status == "SOURCE_ERROR":
                diagnostic = diagnostics(summary_count=0, verified_obligations=None, verification_errors=None)
                code = 2
            else:
                code = 0
            records.append({
                "task_id": task_id, "source_metadata_task_id": truth_id if variant == "ground_truth" else task_id,
                "variant": variant, "status": status, "exit_code": code,
                "elapsed_seconds": 0.5, "source_sha256_before": source_hash,
                "source_sha256_after": source_hash, "output_sha256": digest(f"output-{task_id}-{variant}"),
                "diagnostics": diagnostic,
            })
        tasks.append(task)
        task_results.append({
            "task_id": task_id, "ground_truth_task_id": truth_id, "provisional_group": task["provisional_group"],
            "upstream_verifies_without_hints": False,
            "observed_ground_truth_status": statuses[0], "observed_hints_removed_status": statuses[1],
            "upstream_label_matches_observed": True if statuses[1] == "VERIFICATION_FAILED" else None,
            "ground_truth_elapsed_seconds": 0.5, "hints_removed_elapsed_seconds": 0.5,
        })
    manifest = {
        "manifest_version": 2,
        "source": {"repository": summary.SOURCE_REPOSITORY, "commit": summary.SOURCE_COMMIT,
                   "archive_sha256": summary.SOURCE_ARCHIVE_SHA256,
                   "pairing_audit": {
                       "method": summary.PAIRING_METHOD,
                       "bundled_source_records_path": "DafnyBench/test.json",
                       "bundled_source_records_sha256": summary.BUNDLED_SOURCE_RECORDS_SHA256,
                       "bundled_source_pairs_checked": 782,
                       "source_comparison": summary.SOURCE_COMPARISON,
                       "same_id_join_filename_mismatches": 102,
                       "eligible_same_id_join_filename_mismatches": 44,
                       "selected_same_id_join_filename_mismatches": min(task_count, 44) if census else 0,
                   }},
        "selection": {"seed": summary.PANEL_SEED, "panel_count": task_count,
                      "panel_limit": task_count if census else 60, "eligible_count": 574,
                      "method": summary.CENSUS_METHOD if census else summary.SAMPLE_METHOD,
                      "eligible_population": summary.ELIGIBLE_POPULATION},
        "tasks": tasks,
    }
    counts = {
        variant: {status: sum(row["variant"] == variant and row["status"] == status for row in records)
                  for status in summary.STATUSES}
        for variant in summary.VARIANTS
    }
    comparisons = sum(row["upstream_label_matches_observed"] is not None for row in task_results)
    counts.update(upstream_label_concordant=comparisons, upstream_label_comparison_denominator=comparisons)
    result = {
        "result_schema_version": 2, "panel_manifest_version": 2, "benchmark_id": summary.BENCHMARK_ID,
        "source_commit": summary.SOURCE_COMMIT,
        "panel_manifest_sha256": hashlib.sha256(encode(manifest)).hexdigest(),
        "toolchain": {"dafny": "4.11.0+synthetic", "z3": "Z3 version 5.5.0 - 64 bit"},
        "reproducibility": {
            "runner_sha256": digest("runner"), "dafny_executable_sha256": digest("dafny"),
            "z3_executable_sha256": digest("z3"), "python_version": "3.11.8",
            "operating_system": "Darwin", "operating_system_release": "25.1.0", "architecture": "arm64",
            "logical_cpu_count": 8, "started_utc": "2026-12-27T16:00:00+00:00",
            "completed_utc": "2026-12-27T16:00:02+00:00", "elapsed_wall_seconds": 2.0,
        },
        "execution": {
            "model_api_calls": 0, "source_text_or_output_stored": False,
            "timeout_seconds_per_file": 60.0, "workers": 2, "cores_per_verifier": 1,
            "invocation": summary.INVOCATION, "shell": False,
            "timing_interpretation": summary.TIMING_INTERPRETATION,
        },
        "denominators": {"panel_tasks": task_count, "paired_files": 2 * task_count,
                         "eligible_upstream_labeled_nonverifying": task_count, "upstream_label_comparison_tasks": comparisons},
        "outcome_counts": counts, "tasks": task_results, "file_records": records,
        "interpretation_limit": "An ignored upstream explanation.",
    }
    if census:
        manifest["selection"]["scope"] = "eligible_census"
        result["reproducibility"]["completed_utc"] = "2026-12-27T16:10:00+00:00"
        result["reproducibility"]["elapsed_wall_seconds"] = 600.0
        rebind(result, manifest)
    return result, manifest


def build(result, manifest):
    return summary.build_summary(encode(result), encode(manifest))


def rebind(result, manifest):
    result["panel_manifest_sha256"] = hashlib.sha256(encode(manifest)).hexdigest()


def recount(result):
    """Keep aggregate bookkeeping valid while testing lower-level constraints."""
    records = {(row["task_id"], row["variant"]): row for row in result["file_records"]}
    matches = []
    for task in result["tasks"]:
        for variant in summary.VARIANTS:
            record = records[(task["task_id"], variant)]
            task[f"observed_{variant}_status"] = record["status"]
            task[f"{variant}_elapsed_seconds"] = record["elapsed_seconds"]
        status = task["observed_hints_removed_status"]
        task["upstream_label_matches_observed"] = status == "VERIFICATION_FAILED" if status in {
            "VERIFIED", "VERIFICATION_FAILED"
        } else None
        matches.append(task["upstream_label_matches_observed"])
    comparable = sum(value is not None for value in matches)
    for variant in summary.VARIANTS:
        result["outcome_counts"][variant] = {
            status: sum(row["variant"] == variant and row["status"] == status for row in result["file_records"])
            for status in summary.STATUSES
        }
    result["outcome_counts"]["upstream_label_concordant"] = sum(value is True for value in matches)
    result["outcome_counts"]["upstream_label_comparison_denominator"] = comparable
    result["denominators"]["upstream_label_comparison_tasks"] = comparable


def test_valid_paired_summary_recomputes_counts_transitions_and_provenance():
    result, manifest = fixture()
    actual = build(result, manifest)
    assert actual["source"]["panel_manifest_sha256"] == result["panel_manifest_sha256"]
    assert actual["source"]["panel_manifest_version"] == 2
    assert actual["preflight_result_sha256"] == hashlib.sha256(encode(result)).hexdigest()
    assert actual["outcome_counts"] == result["outcome_counts"]
    assert actual["denominators"] == result["denominators"]
    assert actual["pair_transition_counts"] == [
        {"ground_truth_status": "VERIFIED", "hints_removed_status": "VERIFICATION_FAILED", "tasks": 1},
        {"ground_truth_status": "VERIFIED", "hints_removed_status": "SOURCE_ERROR", "tasks": 1},
    ]
    assert actual["panel"]["eligible_source_tasks"] == 574
    assert actual["panel"]["provisional_groups"] == 2
    assert actual["execution"]["workers"] == 2
    assert actual["execution"]["cores_per_verifier"] == 1
    total = actual["diagnostic_counts"]["all_files"]
    assert total["files"] == 4
    assert total["reported_verified_count"] == 5
    assert total["reported_verification_error_count"] == 1
    assert total["files_with_unknown_reported_verified_count"] == 1
    assert actual["status_terminology"]["NO_OBLIGATIONS"] == "zero reported verified count"
    assert "does not measure individual logical obligations or assertions" in actual["interpretation"]["diagnostic_limit"]
    assert actual["interpretation"]["scope"] == "selected_panel_only"
    assert "do not estimate" in actual["interpretation"]["sampling_limit"]
    assert "intent-correctness" in actual["interpretation"]["verification_limit"]


def test_full_eligible_census_has_complete_counts_and_precise_finite_population_scope():
    result, manifest = fixture(574, census=True)
    actual = build(result, manifest)
    assert actual["denominators"]["panel_tasks"] == 574
    assert actual["denominators"]["paired_files"] == 1148
    assert actual["outcome_counts"]["ground_truth"]["VERIFIED"] == 574
    assert actual["outcome_counts"]["hints_removed"]["VERIFICATION_FAILED"] == 287
    assert actual["outcome_counts"]["hints_removed"]["SOURCE_ERROR"] == 287
    assert actual["denominators"]["upstream_label_comparison_tasks"] == 287
    assert sum(row["tasks"] for row in actual["pair_transition_counts"]) == 574
    assert actual["pairing_validation"]["tasks_with_distinct_ground_truth_task_id"] == 44
    assert actual["pairing_validation"]["selected_same_id_join_filename_mismatches"] == 44
    assert actual["diagnostic_counts"]["all_files"]["files"] == 1148
    assert actual["population_coverage"] == {
        "eligible_source_tasks": 574, "included_tasks": 574,
        "excluded_eligible_tasks": 0, "all_eligible_tasks_included": True,
    }
    assert actual["panel"]["selection_scope"] == "eligible_census"
    assert actual["panel"]["selection_method"] == summary.CENSUS_METHOD
    interpretation = actual["interpretation"]
    assert interpretation["scope"] == "eligible_census"
    assert "census of all 574" in interpretation["claim"]
    assert "sampling_limit" not in interpretation
    assert "208 other source tasks" in interpretation["population_limit"]
    assert "sample" not in json.dumps(interpretation).lower()
    assert "No model calls" in interpretation["model_limit"]
    assert actual["execution"]["model_api_calls"] == 0


def test_sample_scope_and_cap_are_preserved():
    result, manifest = fixture(60)
    actual = build(result, manifest)
    assert actual["panel"]["selection_scope"] == "selected_panel_only"
    assert actual["panel"]["selection_method"] == summary.SAMPLE_METHOD
    assert actual["population_coverage"]["excluded_eligible_tasks"] == 514
    assert actual["population_coverage"]["all_eligible_tasks_included"] is False
    assert actual["interpretation"]["scope"] == "selected_panel_only"
    assert "sampling_limit" in actual["interpretation"]
    assert "population_limit" not in actual["interpretation"]


@pytest.mark.parametrize("declaration", ["scope_only", "method_only", "mode_only", "wrong_scope", "wrong_method",
                                           "wrong_mode", "missing_population", "wrong_population"])
def test_partial_or_conflicting_census_declarations_fail_closed(declaration):
    result, manifest = fixture()
    selection = manifest["selection"]
    if declaration == "scope_only":
        selection["scope"] = "eligible_census"
    elif declaration == "method_only":
        selection["method"] = summary.CENSUS_METHOD
    elif declaration == "mode_only":
        selection["mode"] = "all-eligible"
    elif declaration == "wrong_scope":
        selection["scope"] = "all-tasks"
    elif declaration == "wrong_method":
        selection["method"] = "unrecognized selection rule"
    elif declaration == "wrong_mode":
        selection["mode"] = "census"
    elif declaration == "missing_population":
        del selection["eligible_population"]
    else:
        selection["eligible_population"] = "all 782 source tasks"
    rebind(result, manifest)
    with pytest.raises(summary.PreflightSummaryError):
        build(result, manifest)


@pytest.mark.parametrize("field", ["panel_count", "panel_limit", "eligible_count"])
@pytest.mark.parametrize("value", [0, 60, 573, 575, 782, True, 574.0])
def test_census_counts_and_limits_must_be_exactly_574(field, value):
    result, manifest = fixture(574, census=True)
    manifest["selection"][field] = value
    rebind(result, manifest)
    with pytest.raises(summary.PreflightSummaryError):
        build(result, manifest)


def test_small_population_cannot_be_redeclared_as_complete_pinned_census():
    result, manifest = fixture()
    manifest["selection"].update(scope="eligible_census", method=summary.CENSUS_METHOD,
                                 panel_count=2, panel_limit=2, eligible_count=2)
    rebind(result, manifest)
    with pytest.raises(summary.PreflightSummaryError, match="all 574"):
        build(result, manifest)


@pytest.mark.parametrize("mutation", ["missing_scope", "missing_method", "sample_method", "unknown_scope",
                                      "wrong_mode", "unsorted_tasks", "missing_task", "missing_file",
                                      "duplicate_file", "missing_task_result", "wrong_audit_coverage"])
def test_full_census_rejects_missing_declarations_partial_records_and_inconsistent_audit(mutation):
    result, manifest = fixture(574, census=True)
    if mutation == "missing_scope":
        del manifest["selection"]["scope"]
    elif mutation == "missing_method":
        del manifest["selection"]["method"]
    elif mutation == "sample_method":
        manifest["selection"]["method"] = summary.SAMPLE_METHOD
    elif mutation == "unknown_scope":
        manifest["selection"]["scope"] = "census"
    elif mutation == "wrong_mode":
        manifest["selection"]["mode"] = "sample"
    elif mutation == "unsorted_tasks":
        manifest["tasks"].reverse()
    elif mutation == "missing_task":
        manifest["tasks"].pop()
    elif mutation == "missing_file":
        result["file_records"].pop()
    elif mutation == "duplicate_file":
        result["file_records"][-1] = copy.deepcopy(result["file_records"][0])
    elif mutation == "missing_task_result":
        result["tasks"].pop()
    else:
        manifest["source"]["pairing_audit"]["eligible_same_id_join_filename_mismatches"] = 45
    rebind(result, manifest)
    with pytest.raises(summary.PreflightSummaryError):
        build(result, manifest)


def test_more_than_60_tasks_requires_an_explicit_complete_census():
    result, manifest = fixture(61)
    manifest["selection"]["panel_limit"] = 61
    rebind(result, manifest)
    with pytest.raises(summary.PreflightSummaryError, match="sample panel limit"):
        build(result, manifest)


def test_pretty_printed_full_census_fits_bounded_inputs_and_remains_small_in_output():
    result, manifest = fixture(574, census=True)
    result_bytes = json.dumps(result, indent=2, allow_nan=False).encode()
    manifest_bytes = json.dumps(manifest, indent=2, allow_nan=False).encode()
    result["panel_manifest_sha256"] = hashlib.sha256(manifest_bytes).hexdigest()
    result_bytes = json.dumps(result, indent=2, allow_nan=False).encode()
    assert len(manifest_bytes) < summary.MAX_MANIFEST_BYTES
    assert len(result_bytes) < summary.MAX_RESULT_BYTES
    actual = summary.build_summary(result_bytes, manifest_bytes)
    assert len(json.dumps(actual, indent=2).encode()) < 16 * 1024
    assert "file_records" not in actual and "tasks" not in actual


@pytest.mark.parametrize("mode", ["all-eligible", None])
def test_census_accepts_optional_compatible_mode_and_existing_preparer_declaration(mode):
    result, manifest = fixture(574, census=True)
    if mode is not None:
        manifest["selection"]["mode"] = mode
        rebind(result, manifest)
    assert build(result, manifest)["interpretation"]["scope"] == "eligible_census"


@pytest.mark.parametrize("mutation", ["source_hash", "source_metadata", "task_status", "aggregate", "diagnostics"])
def test_census_preserves_source_identity_status_and_aggregate_validations(mutation):
    result, manifest = fixture(574, census=True)
    if mutation == "source_hash":
        result["file_records"][-1]["source_sha256_after"] = "a" * 64
    elif mutation == "source_metadata":
        result["file_records"][0]["source_metadata_task_id"] = "000"
    elif mutation == "task_status":
        result["tasks"][-1]["observed_ground_truth_status"] = "TIMEOUT"
    elif mutation == "aggregate":
        result["outcome_counts"]["ground_truth"]["VERIFIED"] = 573
    else:
        result["file_records"][-1]["diagnostics"]["summary_count"] = True
    with pytest.raises(summary.PreflightSummaryError):
        build(result, manifest)


def test_census_cli_only_writes_requested_temporary_aggregate(tmp_path, capsys):
    result, manifest = fixture(574, census=True)
    result_path, manifest_path, output = [tmp_path / name for name in ("result.json", "manifest.json", "summary.json")]
    result_path.write_bytes(encode(result))
    manifest_path.write_bytes(encode(manifest))
    assert summary.main(["--result", str(result_path), "--manifest", str(manifest_path),
                         "--output", str(output)]) == 0
    actual = json.loads(output.read_bytes())
    assert actual["interpretation"]["scope"] == "eligible_census"
    assert actual["denominators"]["paired_files"] == 1148
    assert json.loads(capsys.readouterr().out) == {"panel_tasks": 574, "paired_files": 1148}
    assert result_path.read_bytes() == encode(result)
    assert manifest_path.read_bytes() == encode(manifest)


def test_census_result_record_order_does_not_change_aggregate_evidence():
    result, manifest = fixture(574, census=True)
    first = build(result, manifest)
    result["tasks"].reverse()
    result["file_records"].reverse()
    second = build(result, manifest)
    first.pop("preflight_result_sha256")
    second.pop("preflight_result_sha256")
    assert first == second


@pytest.mark.parametrize("scope", [None, True, 1, [], {}])
def test_mistyped_explicit_selection_scope_is_rejected(scope):
    result, manifest = fixture()
    manifest["selection"]["scope"] = scope
    rebind(result, manifest)
    with pytest.raises(summary.PreflightSummaryError, match="selection scope"):
        build(result, manifest)


@pytest.mark.parametrize("name", ["MAX_MANIFEST_BYTES", "MAX_RESULT_BYTES"])
def test_census_rejects_inputs_above_either_explicit_byte_limit(name, monkeypatch):
    result, manifest = fixture(574, census=True)
    monkeypatch.setattr(summary, name, 1024)
    with pytest.raises(summary.PreflightSummaryError, match="size limit"):
        build(result, manifest)


@pytest.mark.parametrize("version", [1, 0, 3, True, 2.0, "2", None])
def test_manifest_version_two_is_required_even_when_digest_is_rebound(version):
    result, manifest = fixture()
    manifest["manifest_version"] = version
    rebind(result, manifest)
    with pytest.raises(summary.PreflightSummaryError, match="manifest version 2"):
        build(result, manifest)


@pytest.mark.parametrize("version", [1, 0, 3, True, 2.0, "2", None])
def test_top_level_result_must_explicitly_bind_manifest_version_two(version):
    result, manifest = fixture()
    result["panel_manifest_version"] = version
    with pytest.raises(summary.PreflightSummaryError, match="manifest version 2"):
        build(result, manifest)


@pytest.mark.parametrize("variant", summary.VARIANTS)
@pytest.mark.parametrize("value", [None, True, 0, "00", "999", "wrong_namespace", "missing"])
def test_each_file_requires_its_variant_specific_source_metadata_id(variant, value):
    result, manifest = fixture()
    manifest["tasks"][0]["ground_truth_task_id"] = "777"
    manifest["source"]["pairing_audit"]["selected_same_id_join_filename_mismatches"] = 1
    result["tasks"][0]["ground_truth_task_id"] = "777"
    result["file_records"][0]["source_metadata_task_id"] = "777"
    record = next(row for row in result["file_records"] if row["task_id"] == "000" and row["variant"] == variant)
    if value == "missing":
        del record["source_metadata_task_id"]
    elif value == "wrong_namespace":
        record["source_metadata_task_id"] = "000" if variant == "ground_truth" else "777"
    else:
        record["source_metadata_task_id"] = value
    rebind(result, manifest)
    with pytest.raises(summary.PreflightSummaryError, match="source metadata"):
        build(result, manifest)


def test_manifest_requires_ground_truth_id_for_each_filename_pair():
    result, manifest = fixture()
    del manifest["tasks"][0]["ground_truth_task_id"]
    rebind(result, manifest)
    with pytest.raises(summary.PreflightSummaryError, match="ground-truth task ID"):
        build(result, manifest)


@pytest.mark.parametrize("field,value", [
    ("method", "same CSV task ID"),
    ("bundled_source_records_path", "elsewhere.json"),
    ("bundled_source_records_sha256", "a" * 64),
    ("bundled_source_pairs_checked", 781),
    ("bundled_source_pairs_checked", 782.0),
    ("source_comparison", "unspecified normalization"),
    ("same_id_join_filename_mismatches", True),
    ("same_id_join_filename_mismatches", 783),
    ("eligible_same_id_join_filename_mismatches", 103),
    ("selected_same_id_join_filename_mismatches", 1),
])
def test_pairing_audit_must_bind_pinned_bundled_source_and_consistent_counts(field, value):
    result, manifest = fixture()
    manifest["source"]["pairing_audit"][field] = value
    rebind(result, manifest)
    with pytest.raises(summary.PreflightSummaryError):
        build(result, manifest)


def test_manifest_pairing_audit_is_required():
    result, manifest = fixture()
    del manifest["source"]["pairing_audit"]
    rebind(result, manifest)
    with pytest.raises(summary.PreflightSummaryError, match="pairing audit"):
        build(result, manifest)


@pytest.mark.parametrize("version", [1, 0, 3, True, "2", None])
def test_rejects_old_unknown_and_mistyped_result_versions(version):
    result, manifest = fixture()
    result["result_schema_version"] = version
    with pytest.raises(summary.PreflightSummaryError, match="schema 2"):
        build(result, manifest)


def test_manifest_digest_binds_exact_bytes_including_whitespace():
    result, manifest = fixture()
    with pytest.raises(summary.PreflightSummaryError, match="digest mismatch"):
        summary.build_summary(encode(result), encode(manifest) + b"\n")


def test_independent_ground_truth_ids_can_differ_or_cross_namespaces():
    result, manifest = fixture()
    # A cross-namespace permutation is valid when filenames identify the pairs.
    for task, other_id in zip(manifest["tasks"], ("001", "000")):
        task["ground_truth_task_id"] = other_id
    for row in result["tasks"] + result["file_records"]:
        row["ground_truth_task_id"] = "001" if row["task_id"] == "000" else "000"
        if "variant" in row and row["variant"] == "ground_truth":
            row["source_metadata_task_id"] = row["ground_truth_task_id"]
    manifest["source"]["pairing_audit"]["selected_same_id_join_filename_mismatches"] = 2
    rebind(result, manifest)
    actual = build(result, manifest)
    assert actual["pairing_validation"]["tasks_with_ground_truth_task_id"] == 2
    assert actual["pairing_validation"]["tasks_with_distinct_ground_truth_task_id"] == 2
    assert actual["pairing_validation"]["normalized_filenames_match"] is True
    assert actual["outcome_counts"] == result["outcome_counts"]


def test_ground_truth_id_is_required_in_every_task_result():
    result, manifest = fixture()
    del result["tasks"][0]["ground_truth_task_id"]
    with pytest.raises(summary.PreflightSummaryError, match="ground-truth task ID"):
        build(result, manifest)


@pytest.mark.parametrize("value", [None, True, 7, "7", "0000", "bad"])
def test_manifest_ground_truth_ids_are_validated(value):
    result, manifest = fixture()
    manifest["tasks"][0]["ground_truth_task_id"] = value
    rebind(result, manifest)
    with pytest.raises(summary.PreflightSummaryError, match="ground-truth task ID"):
        build(result, manifest)


def test_duplicate_ground_truth_ids_are_rejected_within_their_own_namespace():
    result, manifest = fixture()
    for task in manifest["tasks"]:
        task["ground_truth_task_id"] = "555"
    rebind(result, manifest)
    with pytest.raises(summary.PreflightSummaryError, match="duplicate manifest ground-truth"):
        build(result, manifest)


@pytest.mark.parametrize("section", ["tasks", "file_records"])
@pytest.mark.parametrize("value", [None, 777, "001", "bad"])
def test_optional_result_ground_truth_metadata_must_match_manifest(section, value):
    result, manifest = fixture()
    manifest["tasks"][0]["ground_truth_task_id"] = "777"
    manifest["source"]["pairing_audit"]["selected_same_id_join_filename_mismatches"] = 1
    for row in result["file_records"]:
        if row["task_id"] == "000" and row["variant"] == "ground_truth":
            row["source_metadata_task_id"] = "777"
    result[section][0]["ground_truth_task_id"] = value
    rebind(result, manifest)
    with pytest.raises(summary.PreflightSummaryError):
        build(result, manifest)


@pytest.mark.parametrize("section", ["tasks", "file_records"])
def test_result_ground_truth_id_requires_authoritative_manifest_metadata(section):
    result, manifest = fixture()
    result[section][0]["ground_truth_task_id"] = "777"
    with pytest.raises(summary.PreflightSummaryError, match="does not match the manifest"):
        build(result, manifest)


@pytest.mark.parametrize("filename", ["unrelated.dfy", "task0002.dfy", "task000_no_hints.dfy"])
def test_same_csv_id_cannot_rescue_a_mismatched_filename_pair(filename):
    result, manifest = fixture()
    manifest["tasks"][0]["ground_truth_task_id"] = manifest["tasks"][0]["task_id"]
    manifest["tasks"][0]["ground_truth_path"] = f"DafnyBench/dataset/ground_truth/{filename}"
    rebind(result, manifest)
    with pytest.raises(summary.PreflightSummaryError, match="pair filenames do not match"):
        build(result, manifest)


def test_hints_suffix_normalization_only_removes_the_terminal_suffix():
    result, manifest = fixture()
    manifest["tasks"][0]["ground_truth_path"] = "DafnyBench/dataset/ground_truth/task_no_hints_part.dfy"
    manifest["tasks"][0]["hints_removed_path"] = "DafnyBench/dataset/hints_removed/task_no_hints_part_no_hints.dfy"
    rebind(result, manifest)
    assert build(result, manifest)["pairing_validation"]["normalized_filenames_match"] is True


def test_corrected_manifest_cannot_reuse_result_bound_to_old_manifest():
    result, manifest = fixture()
    manifest["tasks"][0]["ground_truth_task_id"] = "777"
    with pytest.raises(summary.PreflightSummaryError, match="digest mismatch"):
        build(result, manifest)


@pytest.mark.parametrize("field", ["repository", "commit", "archive_sha256"])
def test_rejects_unpinned_manifest_source(field):
    result, manifest = fixture()
    manifest["source"][field] = "incorrect"
    rebind(result, manifest)
    with pytest.raises(summary.PreflightSummaryError, match="pinned source"):
        build(result, manifest)


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "unknown_task", "unknown_variant", "missing_variant"])
def test_rejects_incomplete_or_duplicate_file_panel(mutation):
    result, manifest = fixture()
    if mutation == "missing":
        result["file_records"].pop()
    elif mutation == "duplicate":
        result["file_records"][1] = copy.deepcopy(result["file_records"][0])
    elif mutation == "unknown_task":
        result["file_records"][0]["task_id"] = "999"
    elif mutation == "unknown_variant":
        result["file_records"][0]["variant"] = "candidate"
    else:
        result["file_records"][1]["variant"] = "ground_truth"
    with pytest.raises(summary.PreflightSummaryError):
        build(result, manifest)


@pytest.mark.parametrize("field", ["source_sha256_before", "source_sha256_after", "output_sha256"])
@pytest.mark.parametrize("value", ["bad", "a" * 64, True, None])
def test_source_and_output_hash_validation(field, value):
    result, manifest = fixture()
    result["file_records"][0][field] = value
    if field == "output_sha256" and value == "a" * 64:
        assert build(result, manifest)["denominators"]["paired_files"] == 4
    else:
        with pytest.raises(summary.PreflightSummaryError):
            build(result, manifest)


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "unknown", "status", "elapsed", "group", "label", "comparison"])
def test_task_results_must_match_complete_file_records_and_manifest(mutation):
    result, manifest = fixture()
    task = result["tasks"][0]
    if mutation == "missing":
        result["tasks"].pop()
    elif mutation == "duplicate":
        result["tasks"][1] = copy.deepcopy(task)
    elif mutation == "unknown":
        task["task_id"] = "999"
    elif mutation == "status":
        task["observed_ground_truth_status"] = "TIMEOUT"
    elif mutation == "elapsed":
        task["ground_truth_elapsed_seconds"] = 8
    elif mutation == "group":
        task["provisional_group"] = "another"
    elif mutation == "label":
        task["upstream_verifies_without_hints"] = True
    else:
        task["upstream_label_matches_observed"] = 1
    with pytest.raises(summary.PreflightSummaryError):
        build(result, manifest)


@pytest.mark.parametrize("field", ["panel_tasks", "paired_files", "eligible_upstream_labeled_nonverifying", "upstream_label_comparison_tasks"])
@pytest.mark.parametrize("value", [0, 999, True, 2.0])
def test_denominators_are_exact_and_integer_typed(field, value):
    result, manifest = fixture()
    result["denominators"][field] = value
    with pytest.raises(summary.PreflightSummaryError):
        build(result, manifest)


@pytest.mark.parametrize("mutation", ["variant_count", "missing_category", "extra_category", "boolean", "concordant", "comparison_denominator"])
def test_rejects_inconsistent_aggregate_counts(mutation):
    result, manifest = fixture()
    if mutation == "variant_count":
        result["outcome_counts"]["ground_truth"]["VERIFIED"] = 1
    elif mutation == "missing_category":
        del result["outcome_counts"]["ground_truth"]["TIMEOUT"]
    elif mutation == "extra_category":
        result["outcome_counts"]["ground_truth"]["OTHER"] = 0
    elif mutation == "boolean":
        result["outcome_counts"]["hints_removed"]["VERIFICATION_FAILED"] = True
    elif mutation == "concordant":
        result["outcome_counts"]["upstream_label_concordant"] = 0
    else:
        result["outcome_counts"]["upstream_label_comparison_denominator"] = 2
    with pytest.raises(summary.PreflightSummaryError):
        build(result, manifest)


@pytest.mark.parametrize("field,value", [
    ("summary_count", True), ("summary_count", -1), ("verified_obligations", None),
    ("verified_obligations", -1), ("verification_errors", 0.0),
    ("warning_messages", False), ("external_timeout", 0),
    ("inconclusive_reported", "False"), ("unrecognized_summary_suffix", None),
])
def test_diagnostics_require_exact_types(field, value):
    result, manifest = fixture()
    result["file_records"][0]["diagnostics"][field] = value
    with pytest.raises(summary.PreflightSummaryError):
        build(result, manifest)


@pytest.mark.parametrize("mutation", ["missing", "unknown", "summary_absent_with_counts", "multiple_with_counts", "timeout_suffix"])
def test_rejects_malformed_or_inconsistent_diagnostic_shapes(mutation):
    result, manifest = fixture()
    diagnostic = result["file_records"][0]["diagnostics"]
    if mutation == "missing":
        del diagnostic["warning_messages"]
    elif mutation == "unknown":
        diagnostic["raw_message"] = "DROP_THIS_PRIVATE_VALUE"
    elif mutation == "summary_absent_with_counts":
        diagnostic["summary_count"] = 0
    elif mutation == "multiple_with_counts":
        diagnostic["summary_count"] = 2
    else:
        diagnostic["verifier_timeout_reported"] = True
        diagnostic["unrecognized_summary_suffix"] = True
    with pytest.raises(summary.PreflightSummaryError):
        build(result, manifest)


@pytest.mark.parametrize("status,code,diagnostic", [
    ("VERIFIED", 0, diagnostics(verified_obligations=0)),
    ("VERIFIED", 0, diagnostics(verification_errors=1)),
    ("VERIFIED", -9, diagnostics()),
    ("VERIFIED", 0, diagnostics(external_timeout=True)),
    ("VERIFIED", 0, diagnostics(verifier_timeout_reported=True)),
    ("VERIFIED", 0, diagnostics(inconclusive_reported=True)),
    ("TIMEOUT", 4, diagnostics()),
    ("NO_OBLIGATIONS", 0, diagnostics()),
    ("VERIFICATION_FAILED", 0, diagnostics(verification_errors=1)),
    ("WARNING_AS_ERROR", 2, diagnostics()),
    ("SOURCE_CHANGED", 0, diagnostics()),
    ("UNKNOWN", 0, diagnostics()),
])
def test_rejects_status_diagnostic_contradictions(status, code, diagnostic):
    result, manifest = fixture()
    result["file_records"][0].update(status=status, exit_code=code, diagnostics=diagnostic)
    recount(result)
    with pytest.raises(summary.PreflightSummaryError):
        build(result, manifest)


@pytest.mark.parametrize("status,code,diagnostic", [
    ("VERIFIED", 0, diagnostics(warning_messages=1)),
    ("NO_OBLIGATIONS", 0, diagnostics(verified_obligations=0)),
    ("TIMEOUT", -9, diagnostics(external_timeout=True)),
    ("TIMEOUT", 4, diagnostics(verifier_timeout_reported=True)),
    ("INCONCLUSIVE", 4, diagnostics(inconclusive_reported=True)),
    ("WARNING_AS_ERROR", 2, diagnostics(warning_messages=2, warnings_as_errors_reported=True)),
    ("TOOL_ERROR", -9, diagnostics()),
    ("TOOL_ERROR", None, diagnostics()),
    ("UNCLASSIFIED", 0, diagnostics(unrecognized_summary_suffix=True)),
    ("UNCLASSIFIED", 0, diagnostics(summary_count=0, verified_obligations=None, verification_errors=None)),
    ("TOOL_ERROR", 0, diagnostics(summary_count=2, verified_obligations=None, verification_errors=None)),
    ("SOURCE_ERROR", 2, diagnostics(summary_count=0, verified_obligations=None, verification_errors=None)),
])
def test_accepts_supported_non_success_outcomes_without_promoting_them(status, code, diagnostic):
    result, manifest = fixture()
    result["file_records"][0].update(status=status, exit_code=code, diagnostics=diagnostic)
    recount(result)
    actual = build(result, manifest)
    assert actual["outcome_counts"]["ground_truth"][status] >= 1
    assert actual["denominators"]["panel_tasks"] == 2


def test_diagnostic_counts_distinguish_timeout_flags_and_partial_reported_counts():
    result, manifest = fixture()
    result["file_records"][0].update(status="TIMEOUT", exit_code=-9, diagnostics=diagnostics(
        external_timeout=True, verifier_timeout_reported=True, warning_messages=2))
    result["file_records"][2].update(status="WARNING_AS_ERROR", exit_code=2,
                                    diagnostics=diagnostics(warning_messages=3, warnings_as_errors_reported=True))
    recount(result)
    totals = build(result, manifest)["diagnostic_counts"]["all_files"]
    assert totals["files_with_external_timeout"] == 1
    assert totals["files_with_verifier_timeout_reported"] == 1
    assert totals["files_with_any_timeout_reported"] == 1
    assert totals["warning_messages"] == 5
    assert totals["files_with_warning_messages"] == 2
    assert totals["files_with_warnings_as_errors_reported"] == 1
    assert totals["reported_verified_count"] == 5


def test_verified_no_hints_file_disagrees_with_upstream_label():
    result, manifest = fixture()
    result["file_records"][1].update(status="VERIFIED", exit_code=0, diagnostics=diagnostics())
    recount(result)
    actual = build(result, manifest)
    assert actual["outcome_counts"]["upstream_label_concordant"] == 0
    assert actual["denominators"]["upstream_label_comparison_tasks"] == 1
    assert actual["outcome_counts"]["hints_removed"]["VERIFIED"] == 1


def test_zero_reported_verified_count_uses_current_schema_without_overclaiming():
    result, manifest = fixture()
    result["file_records"][0].update(status="NO_OBLIGATIONS", exit_code=0,
                                    diagnostics=diagnostics(verified_obligations=0))
    recount(result)
    actual = build(result, manifest)
    assert actual["outcome_counts"]["ground_truth"]["NO_OBLIGATIONS"] == 1
    totals = actual["diagnostic_counts"]["ground_truth"]
    assert totals["files_with_zero_reported_verified_count"] == 1
    assert totals["reported_verified_count"] == 2
    assert "verified_obligations" not in json.dumps(actual)


def test_unknown_fields_are_not_forwarded_at_any_allowlisted_level():
    result, manifest = fixture()
    marker = "DROP_THIS_PRIVATE_VALUE"
    for item in [result, result["toolchain"], result["execution"], result["reproducibility"],
                 *result["tasks"], *result["file_records"], manifest, manifest["source"],
                 manifest["selection"], manifest["source"]["pairing_audit"], *manifest["tasks"]]:
        item["unknown_private_text"] = marker
    result["interpretation_limit"] = marker
    rebind(result, manifest)
    actual = build(result, manifest)
    encoded = json.dumps(actual)
    assert marker not in encoded
    assert "unknown_private_text" not in encoded
    assert "file_records" not in actual and "tasks" not in actual
    for task in manifest["tasks"]:
        assert task["ground_truth_path"] not in encoded


@pytest.mark.parametrize("section,field,value", [
    ("execution", "model_api_calls", 1), ("execution", "model_api_calls", False),
    ("execution", "shell", True), ("execution", "source_text_or_output_stored", True),
    ("execution", "workers", True), ("execution", "workers", 0),
    ("execution", "cores_per_verifier", 2), ("execution", "timeout_seconds_per_file", 0),
    ("execution", "timeout_seconds_per_file", True), ("execution", "invocation", "unknown command"),
    ("toolchain", "dafny", "DROP_THIS_PRIVATE_VALUE"), ("toolchain", "z3", "5.5.0\nprivate text"),
    ("reproducibility", "runner_sha256", "invalid"),
    ("reproducibility", "logical_cpu_count", True),
    ("reproducibility", "started_utc", "2026-12-27T16:00:00"),
    ("reproducibility", "completed_utc", "2026-12-26T16:00:00+00:00"),
    ("reproducibility", "operating_system_release", "/private/path"),
])
def test_execution_and_provenance_are_validated(section, field, value):
    result, manifest = fixture()
    result[section][field] = value
    with pytest.raises(summary.PreflightSummaryError):
        build(result, manifest)


@pytest.mark.parametrize("mutation", ["duplicate_id", "duplicate_path", "panel_count", "panel_limit", "eligible_count", "label", "hash", "path", "seed"])
def test_rejects_corrupted_manifest_even_when_rebound(mutation):
    result, manifest = fixture()
    if mutation == "duplicate_id":
        manifest["tasks"][1]["task_id"] = "000"
    elif mutation == "duplicate_path":
        manifest["tasks"][1]["ground_truth_path"] = manifest["tasks"][0]["ground_truth_path"]
    elif mutation in {"panel_count", "panel_limit", "eligible_count"}:
        manifest["selection"][mutation] = 0
    elif mutation == "label":
        manifest["tasks"][0]["upstream_verifies_without_hints"] = 0
    elif mutation == "hash":
        manifest["tasks"][0]["ground_truth_sha256"] = "bad"
    elif mutation == "path":
        manifest["tasks"][0]["ground_truth_path"] = "../outside.dfy"
    else:
        manifest["selection"]["seed"] = "another-seed"
    rebind(result, manifest)
    with pytest.raises(summary.PreflightSummaryError):
        build(result, manifest)


@pytest.mark.parametrize("raw", [b"{}", b"[]", b"null", b"{", b"\xff", b'{"x":1,"x":2}', b'{"x":NaN}', b'{"x":Infinity}'])
def test_rejects_invalid_json_shapes_and_ambiguous_json(raw):
    _, manifest = fixture()
    with pytest.raises(summary.PreflightSummaryError):
        summary.build_summary(raw, encode(manifest))


@pytest.mark.parametrize("field,value", [("elapsed_seconds", True), ("elapsed_seconds", -1), ("exit_code", True), ("exit_code", 0.0)])
def test_file_execution_types_are_strict(field, value):
    result, manifest = fixture()
    result["file_records"][0][field] = value
    with pytest.raises(summary.PreflightSummaryError):
        build(result, manifest)


def test_order_does_not_affect_aggregate_counts():
    result, manifest = fixture()
    first = build(result, manifest)
    result["tasks"].reverse()
    result["file_records"].reverse()
    second = build(result, manifest)
    first.pop("preflight_result_sha256")
    second.pop("preflight_result_sha256")
    assert first == second


def test_input_size_limits_are_enforced_before_parsing(monkeypatch):
    result, manifest = fixture()
    monkeypatch.setattr(summary, "MAX_RESULT_BYTES", 4)
    with pytest.raises(summary.PreflightSummaryError, match="size limit"):
        build(result, manifest)


def test_real_runner_schema_is_accepted_with_mocked_verifier_only(tmp_path, monkeypatch):
    import run_dafnybench_preflight as runner

    _, manifest = fixture()
    source_root = tmp_path / "source"
    for task in manifest["tasks"]:
        for variant in summary.VARIANTS:
            file_path = source_root / task[f"{variant}_path"]
            file_path.parent.mkdir(parents=True, exist_ok=True)
            file_path.write_text(f"synthetic-source-{task['task_id']}-{variant}")
    manifest_path = tmp_path / "panel.json"
    manifest_path.write_bytes(encode(manifest))
    dafny, z3 = tmp_path / "fake-dafny", tmp_path / "fake-z3"
    dafny.write_text("synthetic executable identity only")
    z3.write_text("synthetic executable identity only")

    def tool_version(executable, **kwargs):
        return "Dafny 4.11.0-test" if Path(executable).name == "fake-dafny" else "Z3 version 5.5.0"

    def run_process(command, **kwargs):
        assert command[1:8] == ["verify", "--solver-path", str(z3), "--cores", "1", "--show-snippets", "false"]
        if "hints_removed" in command[-1]:
            return 4, "Dafny program verifier finished with 1 verified, 1 error", 0.01, False
        return 0, "Dafny program verifier finished with 2 verified, 0 errors", 0.01, False

    monkeypatch.setattr(runner, "_tool_version", tool_version)
    monkeypatch.setattr(runner, "_run_process", run_process)
    result = runner.run_preflight(manifest_path, source_root, dafny_executable=str(dafny),
                                  z3_executable=str(z3), timeout_seconds=60, workers=2)
    actual = build(result, manifest)
    assert actual["outcome_counts"]["ground_truth"]["VERIFIED"] == 2
    assert actual["outcome_counts"]["hints_removed"]["VERIFICATION_FAILED"] == 2
    assert actual["pair_transition_counts"] == [
        {"ground_truth_status": "VERIFIED", "hints_removed_status": "VERIFICATION_FAILED", "tasks": 2}
    ]


@pytest.mark.parametrize("field", ["benchmark_id", "source_commit", "panel_manifest_sha256", "panel_manifest_version", "toolchain",
                                   "reproducibility", "execution", "denominators", "outcome_counts",
                                   "tasks", "file_records", "interpretation_limit"])
def test_missing_schema_two_evidence_is_rejected(field):
    result, manifest = fixture()
    del result[field]
    with pytest.raises(summary.PreflightSummaryError):
        build(result, manifest)


@pytest.mark.parametrize("section,field", [("file_records", "elapsed_seconds"),
                                          ("execution", "timeout_seconds_per_file"),
                                          ("reproducibility", "elapsed_wall_seconds")])
@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e999"])
def test_nonfinite_numbers_never_reach_summary(section, field, number):
    result, manifest = fixture()
    target = result[section][0] if section == "file_records" else result[section]
    target[field] = "REPLACE_WITH_NONFINITE_NUMBER"
    raw = encode(result).replace(b'"REPLACE_WITH_NONFINITE_NUMBER"', number.encode())
    with pytest.raises(summary.PreflightSummaryError):
        summary.build_summary(raw, encode(manifest))


def test_json_nesting_is_bounded_by_parser_and_wrapped_as_validation_error():
    _, manifest = fixture()
    raw = b'{"unknown":' + b"[" * 2000 + b"0" + b"]" * 2000 + b"}"
    with pytest.raises(summary.PreflightSummaryError):
        summary.build_summary(raw, encode(manifest))


def test_bounded_reader_does_not_accept_oversized_files(tmp_path, monkeypatch):
    result, manifest = fixture()
    result_path, manifest_path = tmp_path / "result.json", tmp_path / "manifest.json"
    result_path.write_bytes(encode(result))
    manifest_path.write_bytes(encode(manifest))
    monkeypatch.setattr(summary, "MAX_MANIFEST_BYTES", 8)
    with pytest.raises(summary.PreflightSummaryError, match="size limit"):
        summary.summarize_preflight(result_path, manifest_path)


def test_reader_and_cli_write_only_explicit_summary_output(tmp_path, capsys):
    result, manifest = fixture()
    result_path = tmp_path / "result.json"
    manifest_path = tmp_path / "manifest.json"
    output = tmp_path / "aggregate.json"
    result_path.write_bytes(encode(result))
    manifest_path.write_bytes(encode(manifest))
    expected = build(result, manifest)
    assert summary.summarize_preflight(result_path, manifest_path) == expected
    assert summary.main(["--result", str(result_path), "--manifest", str(manifest_path),
                         "--output", str(output)]) == 0
    assert json.loads(output.read_text()) == expected
    assert json.loads(capsys.readouterr().out) == {"panel_tasks": 2, "paired_files": 4}
    assert result_path.read_bytes() == encode(result)
    assert manifest_path.read_bytes() == encode(manifest)


def test_cli_rejects_invalid_result_before_creating_output(tmp_path, capsys):
    result, manifest = fixture()
    result["result_schema_version"] = 1
    result_path, manifest_path, output = [tmp_path / name for name in ("result.json", "manifest.json", "aggregate.json")]
    result_path.write_bytes(encode(result))
    manifest_path.write_bytes(encode(manifest))
    assert summary.main(["--result", str(result_path), "--manifest", str(manifest_path), "--output", str(output)]) == 2
    assert not output.exists()
    assert "schema 2" in capsys.readouterr().err


def test_cli_refuses_to_overwrite_either_input(tmp_path):
    result, manifest = fixture()
    result_path, manifest_path = tmp_path / "result.json", tmp_path / "manifest.json"
    result_path.write_bytes(encode(result))
    manifest_path.write_bytes(encode(manifest))
    for output in (result_path, manifest_path):
        assert summary.main(["--result", str(result_path), "--manifest", str(manifest_path), "--output", str(output)]) == 2
    assert result_path.read_bytes() == encode(result)
    assert manifest_path.read_bytes() == encode(manifest)


def test_cli_refuses_to_overwrite_input_through_hardlink(tmp_path):
    result, manifest = fixture()
    result_path, manifest_path = tmp_path / "result.json", tmp_path / "manifest.json"
    result_path.write_bytes(encode(result))
    manifest_path.write_bytes(encode(manifest))
    output = tmp_path / "alias.json"
    output.hardlink_to(result_path)
    assert summary.main(["--result", str(result_path), "--manifest", str(manifest_path),
                         "--output", str(output)]) == 2
    assert result_path.read_bytes() == encode(result)
