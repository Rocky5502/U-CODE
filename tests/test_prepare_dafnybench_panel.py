import json
import sys
import zipfile
from pathlib import Path

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import prepare_dafnybench_panel as panel


ROOT = f"DafnyBench-{panel.SOURCE_COMMIT}"
LICENSE = "Apache License\nVersion 2.0, January 2004\n"
README = "DafnyBench contains 782 Dafny programs."


def make_zip(
    path: Path,
    *,
    count=782,
    license_text=LICENSE,
    readme=README,
    missing_license=False,
    missing_metadata=False,
    missing_file=False,
    invalid_status=False,
    duplicate_id=False,
    traversal=None,
    upstream_verified=0,
    raw_extra_truth=3,
    truth_id_offset=0,
    tamper_test_json=False,
    missing_test_json=False,
):
    hints_rows = ["test_ID,test_file,verifies_without_hints"]
    truth_rows = ["test_ID,test_file,has_requires,has_ensures"]
    bundled = []
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        if not missing_license:
            archive.writestr(f"{ROOT}/LICENSE", license_text)
        archive.writestr(f"{ROOT}/README.md", readme)
        for index in range(count):
            task_id = f"{index:03d}"
            group = f"family{index:03d}"
            truth_name = f"{group}_tmp_tmpabc_task.dfy"
            hints_name = f"{group}_tmp_tmpabc_task_no_hints.dfy"
            status = "True" if index < upstream_verified else "False"
            if invalid_status and index == 0:
                status = "unknown"
            if duplicate_id and index == count - 1:
                task_id = "000"
            truth_id = f"{(index + truth_id_offset) % count:03d}"
            truth_rows.append(f"{truth_id},{truth_name},True,True")
            hints_rows.append(f"{task_id},{hints_name},{status}")
            truth_text = f"method M{index}() {{ assert true; }}\n// restored hint\n"
            hint_text = f"method M{index}() {{ assert true; }}\n"
            bundled.append({"test_ID": truth_id, "test_file": truth_name,
                            "ground_truth": truth_text,
                            "hints_removed": hint_text + ("// changed\n" if tamper_test_json and index == 0 else "")})
            if not (missing_file and index == count - 1):
                archive.writestr(
                    f"{ROOT}/DafnyBench/dataset/ground_truth/{truth_name}",
                    truth_text,
                )
            archive.writestr(
                f"{ROOT}/DafnyBench/dataset/hints_removed/{hints_name}",
                hint_text,
            )
        if raw_extra_truth:
            for index in range(raw_extra_truth):
                archive.writestr(
                    f"{ROOT}/DafnyBench/dataset/ground_truth/unreferenced{index}.dfy",
                    "method Extra() {}\n",
                )
        if not missing_metadata:
            archive.writestr(
                f"{ROOT}/DafnyBench/metadata/hints_removed_metadata.csv",
                "\n".join(hints_rows) + "\n",
            )
            archive.writestr(
                f"{ROOT}/DafnyBench/metadata/ground_truth_metadata.csv",
                "\n".join(truth_rows) + "\n",
            )
        if not missing_test_json:
            archive.writestr(f"{ROOT}/DafnyBench/test.json", json.dumps(bundled))
        if traversal:
            archive.writestr(traversal, b"outside")
    return path


def test_build_manifest_pairs_by_task_id_and_emits_metadata_only(tmp_path):
    source = make_zip(tmp_path / "source.zip", upstream_verified=208)
    manifest = panel.build_manifest(str(source))
    assert manifest["source"]["metadata_rows"] == {"ground_truth": 782, "hints_removed": 782}
    assert manifest["source"]["raw_dafny_files"] == {"ground_truth": 785, "hints_removed": 782}
    assert manifest["source"]["unreferenced_dafny_files"] == {"ground_truth": 3, "hints_removed": 0}
    assert manifest["selection"]["eligible_count"] == 574
    assert manifest["selection"]["panel_count"] == 60
    assert manifest["selection"]["group_label"].endswith("not authenticated independent lineages")
    assert "does not validate specification intent" in manifest["interpretation"]
    encoded = json.dumps(manifest)
    assert "assert true" not in encoded
    assert all(task["ground_truth_sha256"] and task["hints_removed_sha256"] for task in manifest["tasks"])
    assert all(not task["upstream_verifies_without_hints"] for task in manifest["tasks"])
    assert all(task["ground_truth_path"].endswith("task.dfy") for task in manifest["tasks"])
    assert all(task["hints_removed_path"].endswith("task_no_hints.dfy") for task in manifest["tasks"])


def test_panel_has_one_task_per_provisional_group_when_available(tmp_path):
    source = make_zip(tmp_path / "unique-groups.zip")
    manifest = panel.build_manifest(str(source), limit=60)
    groups = [task["provisional_group"] for task in manifest["tasks"]]
    assert len(groups) == len(set(groups)) == 60


def test_archive_traversal_is_rejected(tmp_path):
    source = make_zip(tmp_path / "traversal.zip", traversal=f"{ROOT}/../escape.dfy")
    with pytest.raises(panel.PreflightError, match="unsafe ZIP member path"):
        panel.build_manifest(str(source))


def test_mismatched_metadata_ids_are_rejected(tmp_path):
    source = make_zip(tmp_path / "duplicate-id.zip", duplicate_id=True)
    with pytest.raises(panel.PreflightError, match="duplicate hints_removed task ID"):
        panel.build_manifest(str(source))


def test_missing_license_is_rejected(tmp_path):
    source = make_zip(tmp_path / "no-license.zip", missing_license=True)
    with pytest.raises(panel.PreflightError, match="missing required metadata path: LICENSE"):
        panel.build_manifest(str(source))


def test_missing_metadata_is_rejected(tmp_path):
    source = make_zip(tmp_path / "no-metadata.zip", missing_metadata=True)
    with pytest.raises(panel.PreflightError, match="missing required metadata path"):
        panel.build_manifest(str(source))


def test_missing_pair_member_is_rejected(tmp_path):
    source = make_zip(tmp_path / "missing-file.zip", missing_file=True)
    with pytest.raises(panel.PreflightError, match="has a missing source file"):
        panel.build_manifest(str(source))


def test_invalid_upstream_status_is_rejected(tmp_path):
    source = make_zip(tmp_path / "invalid-status.zip", invalid_status=True)
    with pytest.raises(panel.PreflightError, match="invalid upstream no-hints status"):
        panel.build_manifest(str(source))


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"count": 781}, "hints_removed metadata has 781 rows"),
        ({"readme": "Some programs, count not stated."}, "README.md does not document"),
        ({"license_text": "MIT License"}, "does not identify Apache License 2.0"),
        ({"upstream_verified": 782}, "no upstream-labeled nonverifying"),
    ],
)
def test_invalid_metadata_and_counts_are_rejected(tmp_path, kwargs, message):
    source = make_zip(tmp_path / "invalid.zip", **kwargs)
    with pytest.raises(panel.PreflightError, match=message):
        panel.build_manifest(str(source))


def test_panel_is_deterministic_and_respects_limit(tmp_path):
    source = make_zip(tmp_path / "deterministic.zip")
    first = panel.build_manifest(str(source), limit=17)
    second = panel.build_manifest(str(source), limit=17)
    assert first == second
    assert len(first["tasks"]) == 17
    assert len({task["task_id"] for task in first["tasks"]}) == 17


def test_invalid_panel_limit_is_rejected(tmp_path):
    source = make_zip(tmp_path / "limit.zip")
    with pytest.raises(panel.PreflightError, match="panel limit"):
        panel.build_manifest(str(source), limit=0)


def test_all_eligible_census_keeps_every_eligible_pair_once(tmp_path):
    source = make_zip(tmp_path / "census.zip", upstream_verified=208)
    manifest = panel.build_manifest(str(source), all_eligible=True)
    assert manifest["selection"]["scope"] == "eligible_census"
    assert manifest["selection"]["panel_count"] == 574
    assert manifest["selection"]["eligible_count"] == 574
    assert manifest["selection"]["panel_limit"] == 574
    assert [task["task_id"] for task in manifest["tasks"]] == [f"{index:03d}" for index in range(208, 782)]
    assert "assert true" not in json.dumps(manifest)
    assert panel.build_manifest(str(source), all_eligible=True) == manifest


def test_census_does_not_silently_ignore_an_explicit_smaller_limit(tmp_path):
    source = make_zip(tmp_path / "census-limit.zip")
    with pytest.raises(panel.PreflightError, match="census.*limit"):
        panel.build_manifest(str(source), limit=17, all_eligible=True)


def test_census_cli_is_explicit_and_preserves_default_panel(tmp_path):
    source = make_zip(tmp_path / "census-cli.zip", upstream_verified=208)
    output = tmp_path / "census-manifest.json"
    assert panel.main(["--source-zip", str(source), "--all-eligible", "--output", str(output)]) == 0
    assert len(json.loads(output.read_text())["tasks"]) == 574
    assert len(panel.build_manifest(str(source))["tasks"]) == 60


def test_independently_assigned_csv_ids_are_not_used_to_pair_programs(tmp_path):
    source = make_zip(tmp_path / "permuted-ids.zip", truth_id_offset=1)
    manifest = panel.build_manifest(str(source), all_eligible=True)
    by_id = {task["task_id"]: task for task in manifest["tasks"]}
    assert manifest["manifest_version"] == 2
    assert by_id["000"]["ground_truth_task_id"] == "001"
    assert by_id["000"]["ground_truth_path"].endswith("family000_tmp_tmpabc_task.dfy")
    assert by_id["000"]["hints_removed_path"].endswith("family000_tmp_tmpabc_task_no_hints.dfy")
    assert manifest["source"]["pairing_audit"]["same_id_join_filename_mismatches"] == 782
    assert manifest["source"]["pairing_audit"]["bundled_source_pairs_checked"] == 782


@pytest.mark.parametrize("kwargs, message", [
    ({"tamper_test_json": True}, "bundled source content mismatch"),
    ({"missing_test_json": True}, "test.json"),
])
def test_bundled_source_crosscheck_is_required(tmp_path, kwargs, message):
    source = make_zip(tmp_path / "bundle-mismatch.zip", **kwargs)
    with pytest.raises(panel.PreflightError, match=message):
        panel.build_manifest(str(source))
