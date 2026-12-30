"""Synthetic, source-free tests for the solver-status comparison."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import compare_dafnybench_preflights as comparison
from test_summarize_dafnybench_preflight import encode, fixture, recount


def inputs():
    left, manifest = fixture()
    right = deepcopy(left)
    right["toolchain"]["z3"] = "Z3 version 4.12.1 - 64 bit"
    right["reproducibility"]["z3_executable_sha256"] = "a" * 64
    right["reproducibility"]["started_utc"] = "2026-12-27T16:10:00+00:00"
    right["reproducibility"]["completed_utc"] = "2026-12-27T16:10:02+00:00"
    return left, right, manifest


def compare(left, right, manifest):
    return comparison.compare_results(encode(left), encode(right), encode(manifest))


def test_identical_statuses_preserve_both_solver_identities_and_hashes():
    left, right, manifest = inputs()
    report = compare(left, right, manifest)
    assert report["denominators"] == {"tasks": 2, "files": 4}
    assert report["overall"] == {"same_status_files": 4, "changed_status_files": 0,
                                 "tasks_with_any_status_change": 0}
    assert report["changed_files"] == []
    assert report["runs"]["left"]["result_sha256"] == hashlib.sha256(encode(left)).hexdigest()
    assert report["runs"]["right"]["z3"] == right["toolchain"]["z3"]
    assert report["same_non_solver_configuration"] is True
    assert "performance" in report["interpretation"]["timing"]


def test_all_file_status_transitions_are_counted_with_task_ids():
    left, right, manifest = inputs()
    row = right["file_records"][1]
    row["status"] = "VERIFIED"
    row["exit_code"] = 0
    row["diagnostics"]["verification_errors"] = 0
    recount(right)
    report = compare(left, right, manifest)
    assert report["overall"] == {"same_status_files": 3, "changed_status_files": 1,
                                 "tasks_with_any_status_change": 1}
    assert report["changed_files"] == [{"task_id": "000", "variant": "hints_removed",
                                       "left_status": "VERIFICATION_FAILED", "right_status": "VERIFIED"}]
    assert {tuple(row.values()) for row in report["status_transitions"]["hints_removed"]} == {
        ("VERIFICATION_FAILED", "VERIFIED", 1), ("SOURCE_ERROR", "SOURCE_ERROR", 1)}


@pytest.mark.parametrize("section,key,value", [
    ("toolchain", "dafny", "4.10.0"),
    ("reproducibility", "runner_sha256", "b" * 64),
    ("reproducibility", "dafny_executable_sha256", "b" * 64),
    ("reproducibility", "python_version", "3.12.0"),
    ("reproducibility", "operating_system_release", "26.0.0"),
    ("reproducibility", "architecture", "x86_64"),
    ("execution", "workers", 3),
    ("execution", "timeout_seconds_per_file", 90.0),
])
def test_unmatched_non_solver_configuration_is_rejected(section, key, value):
    left, right, manifest = inputs()
    right[section][key] = value
    with pytest.raises(comparison.ComparisonError, match="configuration"):
        compare(left, right, manifest)


@pytest.mark.parametrize("side", ["left", "right"])
def test_corrupted_run_is_rejected_before_comparison(side):
    left, right, manifest = inputs()
    target = left if side == "left" else right
    target["outcome_counts"]["ground_truth"]["VERIFIED"] = 999
    with pytest.raises(comparison.ComparisonError, match="validation"):
        compare(left, right, manifest)


def test_same_executable_is_allowed_as_repeatability_control():
    left, _, manifest = inputs()
    report = compare(left, deepcopy(left), manifest)
    assert report["solver_executable_changed"] is False
    assert report["overall"]["same_status_files"] == 4


def test_result_does_not_copy_untrusted_explanation_or_paths():
    left, right, manifest = inputs()
    left["interpretation_limit"] = "/private/credential-contents"
    left["ignored_secret"] = "SYNTHETIC_SECRET"
    report = json.dumps(compare(left, right, manifest))
    assert "SYNTHETIC_SECRET" not in report
    assert "/private/" not in report


def test_cli_refuses_to_overwrite_inputs(tmp_path, capsys):
    left, right, manifest = inputs()
    paths = [tmp_path / name for name in ("left.json", "right.json", "manifest.json")]
    for path, value in zip(paths, (left, right, manifest)):
        path.write_bytes(encode(value))
    with pytest.raises(SystemExit) as error:
        comparison.main(["--left", str(paths[0]), "--right", str(paths[1]),
                         "--manifest", str(paths[2]), "--output", str(paths[0])])
    assert error.value.code == 2
    assert "overwrite" in capsys.readouterr().err
    assert paths[0].read_bytes() == encode(left)


def test_cli_writes_only_validated_comparison(tmp_path):
    left, right, manifest = inputs()
    paths = [tmp_path / name for name in ("left.json", "right.json", "manifest.json")]
    for path, value in zip(paths, (left, right, manifest)):
        path.write_bytes(encode(value))
    output = tmp_path / "comparison.json"
    assert comparison.main(["--left", str(paths[0]), "--right", str(paths[1]),
                            "--manifest", str(paths[2]), "--output", str(output)]) == 0
    assert json.loads(output.read_text())["denominators"]["files"] == 4
