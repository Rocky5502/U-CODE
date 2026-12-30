import hashlib
import json
import os
import sys
from pathlib import Path

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_dafnybench_preflight as runner


COMMIT = "0cd28feed9cd0179b07fdb9d002f8c39063658e4"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_fixture(tmp_path: Path, *, error_mode="none", tamper=False):
    source_root = tmp_path / f"DafnyBench-{COMMIT}"
    work = source_root / "DafnyBench"
    tasks = []
    for task_id in ("000", "001"):
        truth_name = f"family{task_id}.dfy"
        hints_name = f"family{task_id}_no_hints.dfy"
        truth = f"method M{task_id}() {{ assert true; }}\n".encode()
        hint = f"method M{task_id}() {{ assert true; }}\n// removed\n".encode()
        truth_path = work / "dataset" / "ground_truth" / truth_name
        hint_path = work / "dataset" / "hints_removed" / hints_name
        truth_path.parent.mkdir(parents=True, exist_ok=True)
        hint_path.parent.mkdir(parents=True, exist_ok=True)
        truth_path.write_bytes(truth)
        hint_path.write_bytes(hint)
        tasks.append({
            "task_id": task_id,
            "ground_truth_task_id": task_id,
            "provisional_group": f"family{task_id}",
            "upstream_verifies_without_hints": False,
            "ground_truth_path": f"DafnyBench/dataset/ground_truth/{truth_name}",
            "ground_truth_sha256": sha(truth),
            "hints_removed_path": f"DafnyBench/dataset/hints_removed/{hints_name}",
            "hints_removed_sha256": sha(hint),
        })
    if tamper:
        (work / tasks[0]["hints_removed_path"].removeprefix("DafnyBench/")).write_text("tampered")
    manifest_path = tmp_path / "panel.json"
    manifest_path.write_text(json.dumps({"manifest_version": 2, "source": {"commit": COMMIT}, "tasks": tasks}))

    dafny = tmp_path / "fake-dafny"
    dafny.write_text(
        f"#!{sys.executable}\n"
        "import sys,time\n"
        "if '--version' in sys.argv: print('Dafny 4.11.0-test'); raise SystemExit(0)\n"
        f"mode={error_mode!r}\n"
        "if mode == 'timeout': time.sleep(3)\n"
        "if mode == 'cli': print('CLI: Error: synthetic tool failure'); raise SystemExit(2)\n"
        "if mode == 'parse' and sys.argv[-1].endswith('no_hints.dfy'): print('1 parse errors detected'); raise SystemExit(2)\n"
        "if mode == 'failed' and sys.argv[-1].endswith('no_hints.dfy'): print('Dafny program verifier finished with 0 verified, 1 errors'); raise SystemExit(4)\n"
        "print('Dafny program verifier finished with 2 verified, 0 errors')\n"
    )
    dafny.chmod(0o755)
    z3 = tmp_path / "fake-z3"
    z3.write_text(f"#!{sys.executable}\nprint('Z3 version 4.12.1-test')\n")
    z3.chmod(0o755)
    return manifest_path, source_root, str(dafny), str(z3)


def run_fixture(fixture, **kwargs):
    manifest, root, dafny, z3 = fixture
    return runner.run_preflight(
        manifest,
        root,
        dafny_executable=dafny,
        z3_executable=z3,
        workers=2,
        **kwargs,
    )


def test_paired_preflight_records_verified_reference_and_baseline_status(tmp_path):
    result = run_fixture(make_fixture(tmp_path))
    assert result["toolchain"] == {"dafny": "Dafny 4.11.0-test", "z3": "Z3 version 4.12.1-test"}
    assert result["denominators"] == {
        "panel_tasks": 2,
        "paired_files": 4,
        "eligible_upstream_labeled_nonverifying": 2,
        "upstream_label_comparison_tasks": 2,
    }
    assert result["outcome_counts"]["ground_truth"]["VERIFIED"] == 2
    assert result["outcome_counts"]["hints_removed"]["VERIFIED"] == 2
    assert result["execution"]["model_api_calls"] == 0
    assert result["execution"]["shell"] is False
    assert result["execution"]["cores_per_verifier"] == 1
    assert result["result_schema_version"] == 2
    assert len(result["file_records"]) == 4
    for record in result["file_records"]:
        assert record["exit_code"] == 0
        assert len(record["output_sha256"]) == 64
        assert record["source_sha256_before"] == record["source_sha256_after"]
        assert record["diagnostics"]["verified_obligations"] == 2
        assert record["diagnostics"]["verification_errors"] == 0
    assert sum(result["outcome_counts"]["ground_truth"].values()) == 2
    assert sum(result["outcome_counts"]["hints_removed"].values()) == 2
    assert "Dafny source" not in json.dumps(result)


@pytest.mark.parametrize(
    "mode, expected",
    [
        ("failed", "VERIFICATION_FAILED"),
        ("parse", "SOURCE_ERROR"),
        ("cli", "TOOL_ERROR"),
        ("timeout", "TIMEOUT"),
    ],
)
def test_nonverified_states_are_classified_separately(tmp_path, mode, expected):
    result = run_fixture(make_fixture(tmp_path, error_mode=mode), timeout_seconds=0.15)
    assert result["outcome_counts"]["hints_removed"][expected] == 2


def test_source_hash_mismatch_fails_before_invocation(tmp_path):
    fixture = make_fixture(tmp_path, tamper=True)
    with pytest.raises(runner.PreflightRunError, match="digest mismatch"):
        run_fixture(fixture)


def test_minimal_environment_does_not_forward_provider_credentials(monkeypatch):
    monkeypatch.setenv("CLOUDROUTER_API_KEY", "synthetic-test-secret")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-test-secret")
    env = runner._minimal_environment()
    assert "CLOUDROUTER_API_KEY" not in env
    assert "OPENAI_API_KEY" not in env


def test_output_classification_does_not_promote_tool_errors():
    assert runner.classify_output(2, "CLI: Error: Z3 is not found", False) == "TOOL_ERROR"
    assert runner.classify_output(4, "Dafny program verifier finished with 1 verified, 1 errors", False) == "VERIFICATION_FAILED"
    assert runner.classify_output(0, "Dafny program verifier finished with 1 verified, 0 errors", False) == "VERIFIED"


def test_legacy_same_id_manifest_is_rejected(tmp_path):
    fixture = make_fixture(tmp_path)
    manifest = json.loads(fixture[0].read_text())
    manifest["manifest_version"] = 1
    fixture[0].write_text(json.dumps(manifest))
    with pytest.raises(runner.PreflightRunError, match="filename-paired"):
        run_fixture(fixture)


def test_manifest_rejects_cross_variant_filename_mismatch(tmp_path):
    fixture = make_fixture(tmp_path)
    manifest = json.loads(fixture[0].read_text())
    first, second = manifest["tasks"]
    first["ground_truth_path"] = second["ground_truth_path"]
    first["ground_truth_sha256"] = second["ground_truth_sha256"]
    fixture[0].write_text(json.dumps(manifest))
    with pytest.raises(runner.PreflightRunError, match="filename"):
        run_fixture(fixture)


@pytest.mark.parametrize(
    "exit_code, output, expected",
    [
        (4, "Dafny program verifier finished with 2 verified, 1 error", "VERIFICATION_FAILED"),
        (0, "Dafny program verifier finished with 0 verified, 0 errors", "NO_OBLIGATIONS"),
        (4, "Dafny program verifier finished with 2 verified, 0 errors, 1 time out", "TIMEOUT"),
        (4, "Error: verification timed out\nDafny program verifier finished with 0 verified, 0 errors", "TIMEOUT"),
        (4, "Dafny program verifier finished with 0 verified, 0 errors, 1 inconclusive", "INCONCLUSIVE"),
        (2, "Dafny program verifier finished with 4 verified, 0 errors\nCompilation failed because warnings were found and --allow-warnings is false", "WARNING_AS_ERROR"),
        (-9, "Dafny program verifier finished with 4 verified, 0 errors", "TOOL_ERROR"),
        (-9, "Dafny program verifier finished with 4 verified, 1 error", "TOOL_ERROR"),
        (0, "Dafny program verifier finished with 4 verified, 1 error", "TOOL_ERROR"),
        (0, "Dafny program verifier finished with 4 verified, 0 errors, 1 unknown result", "UNCLASSIFIED"),
        (0, "Dafny program verifier finished with 1 verified, 0 errors\nDafny program verifier finished with 1 verified, 0 errors", "TOOL_ERROR"),
        (2, "1 resolution/type errors detected in fixture.dfy", "SOURCE_ERROR"),
        (2, "1 parse error detected in fixture.dfy", "SOURCE_ERROR"),
    ],
)
def test_captured_output_shapes_are_classified_conservatively(exit_code, output, expected):
    assert runner.classify_output(exit_code, output, False) == expected


def test_diagnostics_store_counts_without_message_text():
    output = (
        "fixture.dfy(3,4): Warning: private source fragment\n"
        "Dafny program verifier finished with 4 verified, 0 errors\n"
        "Compilation failed because warnings were found and --allow-warnings is false"
    )
    diagnostics = runner.output_diagnostics(output, False)
    assert diagnostics["verified_obligations"] == 4
    assert diagnostics["warning_messages"] == 1
    assert diagnostics["warnings_as_errors_reported"] is True
    assert "source fragment" not in json.dumps(diagnostics)
    assert "fixture.dfy" not in json.dumps(diagnostics)


@pytest.mark.parametrize("label", [True, None, 0, "False"])
def test_manifest_requires_explicit_upstream_nonverifying_label(tmp_path, label):
    fixture = make_fixture(tmp_path)
    manifest = json.loads(fixture[0].read_text())
    manifest["tasks"][0]["upstream_verifies_without_hints"] = label
    fixture[0].write_text(json.dumps(manifest))
    with pytest.raises(runner.PreflightRunError, match="upstream nonverifying label"):
        run_fixture(fixture)


@pytest.mark.parametrize("malformation", ["duplicate_id", "duplicate_path", "panel_count", "numeric_id", "source_type", "selection_type"])
def test_manifest_rejects_invalid_accounting_before_tool_invocation(tmp_path, malformation):
    fixture = make_fixture(tmp_path)
    manifest = json.loads(fixture[0].read_text())
    if malformation == "duplicate_id":
        manifest["tasks"][1]["task_id"] = manifest["tasks"][0]["task_id"]
    elif malformation == "duplicate_path":
        for suffix in ("path", "sha256"):
            manifest["tasks"][1]["ground_truth_" + suffix] = manifest["tasks"][0]["ground_truth_" + suffix]
    elif malformation == "panel_count":
        manifest["selection"] = {"panel_count": 99}
    elif malformation == "numeric_id":
        manifest["tasks"][0]["task_id"] = 100
    elif malformation == "source_type":
        manifest["source"] = []
    else:
        manifest["selection"] = []
    fixture[0].write_text(json.dumps(manifest))
    with pytest.raises(runner.PreflightRunError):
        run_fixture(fixture)


@pytest.mark.parametrize("timeout, workers", [(float("nan"), 1), (float("inf"), 1), (True, 1), (1, True), (1, 0), (0, 1)])
def test_invalid_execution_limits_are_rejected(tmp_path, timeout, workers):
    manifest, root, dafny, z3 = make_fixture(tmp_path)
    with pytest.raises(runner.PreflightRunError, match="positive"):
        runner.run_preflight(manifest, root, dafny_executable=dafny, z3_executable=z3,
                             timeout_seconds=timeout, workers=workers)


@pytest.mark.skipif(os.environ.get("UCODE_RUN_DAFNY_SMOKE") != "1", reason="explicit local Dafny integration opt-in")
@pytest.mark.parametrize(
    "source, expected",
    [
        ("method Check(x: int) returns (y: int) ensures y == x + 1 { y := x + 1; }", "VERIFIED"),
        ("method Check(x: int) returns (y: int) ensures y == x + 2 { y := x + 1; }", "VERIFICATION_FAILED"),
        ("method Check( {", "SOURCE_ERROR"),
        ("// Empty fixture with no obligations\n", "NO_OBLIGATIONS"),
    ],
)
def test_real_pinned_dafny_output_shapes(tmp_path, monkeypatch, source, expected):
    root = Path(__file__).resolve().parents[1]
    tool_root = root / "runs" / "dafnybench"
    dafny = tool_root / "tools" / "dafny"
    z3 = Path("/opt/homebrew/bin/z3")
    assert dafny.is_file() and z3.is_file(), "local pinned toolchain must be installed for integration opt-in"
    monkeypatch.setenv("DOTNET_ROOT", str(tool_root / "dotnet"))
    path = tmp_path / "fixture.dfy"
    path.write_text(source)
    code, output, _, timed_out = runner._run_process(
        [str(dafny), "verify", "--solver-path", str(z3), "--cores", "1", "--show-snippets", "false", str(path)],
        cwd=tmp_path, timeout_seconds=30,
    )
    assert runner.classify_output(code, output, timed_out) == expected
