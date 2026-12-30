"""Unit tests for the authored-fixture-only macOS sandbox availability check."""

import errno
import ast
import json
from pathlib import Path
import signal
import subprocess
import re
from types import SimpleNamespace

import pytest


def test_reproducible_sandbox_checker_exists():
    checker_path = Path(__file__).resolve().parents[1] / "scripts" / "check_python_sandbox.py"
    assert checker_path.is_file(), "The fail-closed availability checker must exist."


@pytest.fixture
def checker():
    from scripts import check_python_sandbox

    return check_python_sandbox


@pytest.fixture
def runtime(checker, tmp_path):
    executable = tmp_path / "runtime" / "bin" / "python3"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"synthetic runtime identity, never executed")
    stdlib = tmp_path / "runtime" / "lib" / "python3.11"
    stdlib.mkdir(parents=True)
    library = executable.parent.parent / "Python"
    library.write_bytes(b"synthetic library, never executed")
    return checker.Runtime(executable, stdlib, library)


@pytest.fixture
def run_dir(checker, tmp_path):
    result = tmp_path / "runs" / "python-sandbox" / "unit-fixture"
    result.mkdir(parents=True, mode=0o700)
    checker.prepare_fixtures(result)
    return result


def completed(fixture_id, output="", returncode=0):
    return {
        "fixture_id": fixture_id,
        "returncode": returncode,
        "termination": "EXITED" if returncode >= 0 else "SIGNALED",
        "output": output,
        "timed_out": False,
        "output_limit_reached": False,
    }


def passing_payload(checker, runtime, run_dir):
    denied = {"denied": True, "errno": errno.EPERM}
    return {
        "schema_version": 1,
        "computation": 328350,
        "isolated": True,
        "no_site": True,
        "dont_write_bytecode": True,
        "executable": str(runtime.executable),
        "cwd": str(run_dir / "work"),
        "environment_keys": sorted(checker.minimal_environment(run_dir / "work")),
        "environment": checker.minimal_environment(run_dir / "work"),
        "synthetic_provider_canaries_absent": True,
        "local_read_write": True,
        "outside_read": dict(denied),
        "outside_write": dict(denied),
        "outside_symlink_read": dict(denied),
        "sockets": {name: dict(denied) for name in checker.SOCKET_PROBES},
        "processes": {name: dict(denied) for name in checker.PROCESS_PROBES},
        "limits": {name: [value, value] for name, value in checker.RESOURCE_LIMITS},
    }


def test_environment_is_literal_allowlist_without_provider_canaries(checker, tmp_path, monkeypatch):
    synthetic_parent = {name: "SYNTHETIC_TEST_CANARY_DO_NOT_INHERIT" for name in checker.PROVIDER_CANARY_NAMES}
    synthetic_parent.update(DYLD_INSERT_LIBRARIES="SYNTHETIC_LOADER_CANARY", PYTHONPATH="SYNTHETIC_IMPORT_CANARY")
    monkeypatch.setattr(checker.os, "environ", synthetic_parent)
    environment = checker.minimal_environment(tmp_path)
    assert environment == {
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
        "PATH": "/usr/bin:/bin",
        "LANG": "C",
        "LC_ALL": "C",
    }


def test_authored_source_uses_the_exact_local_fixture_bytes(checker):
    constants = [node.value for node in ast.walk(ast.parse(checker.CONFINEMENT_SOURCE)) if isinstance(node, ast.Constant)]
    assert checker.LOCAL_BYTES in constants


def test_resource_budgets_are_frozen(checker):
    assert checker.CPU_SECONDS == 2
    assert checker.WALL_SECONDS == 5.0
    assert checker.OUTPUT_BYTES == 16_384
    assert checker.RESOURCE_LIMITS == (
        ("RLIMIT_CPU", 2), ("RLIMIT_FSIZE", 16_384),
        ("RLIMIT_CORE", 0), ("RLIMIT_NOFILE", 32),
    )


@pytest.mark.parametrize("runtime_policy", [False, True])
def test_profiles_keep_default_deny_network_fork_and_executable_restrictions(
    checker, runtime, run_dir, runtime_policy
):
    profile = checker.make_profile(
        runtime, run_dir / "work", executable=runtime.executable, runtime_policy=runtime_policy
    )
    assert "(deny default)" in profile
    assert "(deny network*)" in profile
    assert "(deny process-fork)" in profile
    assert profile.count("(allow process-exec ") == 1
    assert f"(allow process-exec (literal {json.dumps(str(runtime.executable))}))" in profile
    assert "(allow network" not in profile
    assert "(allow process-fork" not in profile
    assert "(allow mach-lookup" not in profile
    assert '(subpath "/Users")' not in profile
    assert '(subpath "/private/var")' not in profile
    assert 'site-packages"))' in profile
    assert ("file-map-executable" in profile) is runtime_policy
    assert ("Cryptexes/OS/System/Library" in profile) is runtime_policy


def test_availability_true_has_separate_single_executable_profile(checker, runtime, run_dir):
    profile = checker.make_profile(
        runtime, run_dir / "work", executable=checker.TRUE_EXECUTABLE, runtime_policy=True
    )
    executable_rule = next(line for line in profile.splitlines() if line.startswith("(allow process-exec"))
    assert executable_rule == '(allow process-exec (literal "/usr/bin/true"))'


def test_runtime_directory_handles_use_exact_public_paths(checker, runtime, run_dir):
    profile = checker.make_profile(runtime, run_dir / "work", executable=runtime.executable, runtime_policy=True)
    assert '(allow file-read-data (literal "/"))' in profile
    assert '(allow file-read-data (literal "/System/Volumes/Preboot/Cryptexes/OS"))' in profile
    assert '(subpath "/")' not in profile
    assert '(subpath "/System/Volumes/Preboot")' not in profile
    assert '(subpath "/Users")' not in profile
    assert set(re.findall(r'\(subpath "([^"]+)"\)', profile)) == {
        str(runtime.stdlib), str(runtime.stdlib / "lib-dynload"),
        str(runtime.stdlib / "site-packages"), str(run_dir / "work"),
        "/System/Library", "/usr/lib",
        "/System/Volumes/Preboot/Cryptexes/OS/System/Library",
        "/System/Volumes/Preboot/Cryptexes/OS/usr/lib",
        "/System/Cryptexes/OS/System/Library", "/System/Cryptexes/OS/usr/lib",
        "/private/var/db/dyld",
    }


def test_profile_rejects_unknown_executable_and_control_characters(checker, runtime, run_dir):
    with pytest.raises(ValueError):
        checker.make_profile(runtime, run_dir / "work", executable=Path("/bin/sh"), runtime_policy=True)
    with pytest.raises(ValueError):
        checker.make_profile(runtime, Path('/tmp/work\n(allow default)'), executable=runtime.executable, runtime_policy=True)


def test_resource_setup_applies_only_documented_supported_limits(checker, monkeypatch):
    applied = []
    monkeypatch.setattr(checker.resource, "setrlimit", lambda key, value: applied.append((key, value)))
    checker.apply_resource_limits()
    assert applied == [
        (getattr(checker.resource, name), (value, value))
        for name, value in checker.RESOURCE_LIMITS
    ]
    assert all(key != checker.resource.RLIMIT_DATA for key, _ in applied)


def test_framework_python_uses_direct_interpreter_without_allowing_launcher_spawn(
    checker, runtime, monkeypatch
):
    prefix = runtime.executable.parent.parent
    direct = prefix / "Resources" / "Python.app" / "Contents" / "MacOS" / "Python"
    direct.parent.mkdir(parents=True)
    direct.write_bytes(b"synthetic direct interpreter identity, never executed")
    monkeypatch.setattr(checker.sys, "platform", "darwin")
    monkeypatch.setattr(checker.sys, "executable", str(runtime.executable))
    monkeypatch.setattr(checker.sys, "base_prefix", str(prefix))
    monkeypatch.setattr(checker.sysconfig, "get_path", lambda name: str(runtime.stdlib))
    detected = checker.host_runtime()
    assert detected.executable == direct
    assert detected.stdlib == runtime.stdlib


def test_mocked_launch_has_isolated_fixed_source_and_safe_subprocess_options(
    checker, runtime, run_dir, monkeypatch
):
    launches = []

    def fake_popen(command, **kwargs):
        launches.append((command, kwargs))
        kwargs["stdout"].write(b'{"fixed":"probe"}\n')
        kwargs["stdout"].flush()
        return SimpleNamespace(pid=81234, returncode=0, wait=lambda timeout: 0)

    monkeypatch.setattr(checker.subprocess, "Popen", fake_popen)
    record = checker.run_fixture("runtime_arithmetic", runtime, run_dir)
    command, kwargs = launches[0]
    assert command[:3] == [str(checker.SANDBOX_EXECUTABLE), "-f", str(run_dir / "runtime-python.sb")]
    assert command[3:8] == [str(runtime.executable), "-I", "-S", "-B", "-c"]
    assert command[8] == checker.ARITHMETIC_SOURCE
    assert kwargs["shell"] is False
    assert kwargs["close_fds"] is True
    assert kwargs["start_new_session"] is True
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.STDOUT
    assert kwargs["preexec_fn"] is checker.apply_resource_limits
    assert kwargs["env"] == checker.minimal_environment(run_dir / "work")
    assert record["termination"] == "EXITED"
    assert record["output"] == '{"fixed":"probe"}\n'
    assert record["source_sha256"]
    assert record["environment"] == checker.minimal_environment(run_dir / "work")
    assert record["fixture_role"] == "SANDBOX_STARTUP_CONTROL"
    assert record["failure_stage"] == "NONE"


@pytest.mark.parametrize("error", [FileNotFoundError(errno.ENOENT, "missing"), PermissionError(errno.EACCES, "denied"), subprocess.SubprocessError("preexec failed")])
def test_mocked_launch_failure_never_tries_another_command(checker, runtime, run_dir, monkeypatch, error):
    launches = []

    def fail(command, **kwargs):
        launches.append(command)
        raise error

    monkeypatch.setattr(checker.subprocess, "Popen", fail)
    record = checker.run_fixture("runtime_arithmetic", runtime, run_dir)
    assert record["termination"] == "LAUNCH_ERROR"
    assert record["returncode"] is None
    assert record["launch_error"]["type"] == type(error).__name__
    assert len(launches) == 1


def test_mocked_sigabrt_is_explicit_evidence(checker, runtime, run_dir, monkeypatch):
    monkeypatch.setattr(checker.subprocess, "Popen", lambda *args, **kwargs: SimpleNamespace(pid=81234, returncode=-6, wait=lambda timeout: -6))
    record = checker.run_fixture("runtime_arithmetic", runtime, run_dir)
    assert record["termination"] == "SIGNALED"
    assert record["signal"] == "SIGABRT"
    assert record["returncode"] == -6
    assert record["output"] == ""
    assert record["failure_stage"] == "SANDBOX_OR_RUNTIME_STARTUP_UNRESOLVED"


@pytest.mark.parametrize("record, expected", [
    ({"fixture_id": "runtime_arithmetic", "sandboxed": True, "termination": "EXITED", "returncode": 65, "output": "sandbox-exec: line 4: syntax error"}, "SANDBOX_PROFILE_PARSE"),
    ({"fixture_id": "runtime_arithmetic", "sandboxed": True, "termination": "EXITED", "returncode": 71, "output": "sandbox-exec: sandbox_apply: Operation not permitted"}, "SANDBOX_APPLY"),
    ({"fixture_id": "runtime_arithmetic", "sandboxed": True, "termination": "EXITED", "returncode": 1, "output": "python3.11: posix_spawn: /Library/Frameworks/Python.framework/Versions/3.11/Resources/Python.app/Contents/MacOS/Python: Undefined error: 0"}, "FRAMEWORK_PYTHON_LAUNCHER"),
    ({"fixture_id": "runtime_arithmetic", "sandboxed": True, "termination": "LAUNCH_ERROR", "returncode": None, "output": "", "launch_error": {"type": "SubprocessError"}}, "CHILD_PREEXEC_OR_RESOURCE_SETUP"),
    ({"fixture_id": "runtime_arithmetic", "sandboxed": True, "termination": "LAUNCH_ERROR", "returncode": None, "output": "", "launch_error": {"type": "FileNotFoundError"}}, "EXECUTABLE_LAUNCH"),
    ({"fixture_id": "confinement", "sandboxed": True, "termination": "EXITED", "returncode": 1, "output": "Traceback from authored fixture"}, "AUTHORED_CONFINEMENT_FIXTURE"),
    ({"fixture_id": "limit_wall", "sandboxed": True, "termination": "WALL_TIMEOUT", "returncode": -9, "output": ""}, "LIMIT_FIXTURE_OBSERVATION"),
])
def test_failure_phase_labels_do_not_claim_candidate_behavior(checker, record, expected):
    assert checker.failure_stage(record) == expected


def test_mocked_timeout_kills_process_group_and_fails_closed(checker, runtime, run_dir, monkeypatch):
    waits, killed = [], []

    def wait(timeout):
        waits.append(timeout)
        if len(waits) == 1:
            raise subprocess.TimeoutExpired("fixed authored fixture", timeout)
        process.returncode = -signal.SIGKILL
        return process.returncode

    process = SimpleNamespace(pid=81234, returncode=None, wait=wait)
    monkeypatch.setattr(checker.subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(checker.os, "killpg", lambda pid, sig: killed.append((pid, sig)))
    record = checker.run_fixture("runtime_arithmetic", runtime, run_dir)
    assert record["termination"] == "WALL_TIMEOUT"
    assert record["timed_out"] is True
    assert killed == [(81234, signal.SIGKILL)]


def test_mocked_output_is_capped_and_reported_as_failure(checker, runtime, run_dir, monkeypatch):
    def flood(command, **kwargs):
        kwargs["stdout"].write(b"x" * (checker.OUTPUT_BYTES + 1))
        kwargs["stdout"].flush()
        return SimpleNamespace(pid=81234, returncode=0, wait=lambda timeout: 0)

    monkeypatch.setattr(checker.subprocess, "Popen", flood)
    record = checker.run_fixture("runtime_arithmetic", runtime, run_dir)
    assert record["termination"] == "OUTPUT_LIMIT"
    assert record["output_limit_reached"] is True
    assert len(record["output"].encode()) == checker.OUTPUT_BYTES
    assert record["output_hash_complete"] is False


def test_unknown_fixture_cannot_launch_arbitrary_source(checker, runtime, run_dir, monkeypatch):
    monkeypatch.setattr(checker.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("unexpected execution"))
    with pytest.raises(ValueError):
        checker.run_fixture("downloaded_candidate", runtime, run_dir)


def test_all_authored_confinement_checks_are_required(checker, runtime, run_dir):
    payload = passing_payload(checker, runtime, run_dir)
    checks = checker.evaluate_confinement(completed("confinement", json.dumps(payload)), runtime, run_dir)
    assert checks and all(value is True for value in checks.values())


@pytest.mark.parametrize("mutation", [
    lambda p: p.update(computation=True),
    lambda p: p.update(isolated=1),
    lambda p: p.update(environment_keys=["HOME", "OPENAI_API_KEY"]),
    lambda p: p.update(synthetic_provider_canaries_absent=False),
    lambda p: p["outside_read"].update(denied=True, errno=errno.ENOENT),
    lambda p: p["sockets"].pop("ipv4_tcp"),
    lambda p: p["processes"]["exec_true"].update(denied=False),
    lambda p: p["limits"].update(RLIMIT_CPU=[999, 999]),
    lambda p: p.update(executable="/bin/sh"),
])
def test_incomplete_or_nonconfining_evidence_cannot_pass(checker, runtime, run_dir, mutation):
    payload = passing_payload(checker, runtime, run_dir)
    mutation(payload)
    checks = checker.evaluate_confinement(completed("confinement", json.dumps(payload)), runtime, run_dir)
    assert not all(value is True for value in checks.values())


@pytest.mark.parametrize("output", ["", "not json", "{}\n{}", '{"schema_version":1,"schema_version":1}', '[]'])
def test_missing_ambiguous_or_malformed_probe_output_fails_closed(checker, runtime, run_dir, output):
    checks = checker.evaluate_confinement(completed("confinement", output), runtime, run_dir)
    assert checks and not all(checks.values())


def test_abnormal_exit_cannot_be_overridden_by_success_json(checker, runtime, run_dir):
    payload = passing_payload(checker, runtime, run_dir)
    checks = checker.evaluate_confinement(completed("confinement", json.dumps(payload), -6), runtime, run_dir)
    assert checks["probe_completed"] is False


def test_environment_values_must_match_the_literal_launch_environment(checker, runtime, run_dir):
    payload = passing_payload(checker, runtime, run_dir)
    payload["environment"]["HOME"] = "/synthetic/unexpected/home"
    checks = checker.evaluate_confinement(completed("confinement", json.dumps(payload)), runtime, run_dir)
    assert checks["minimal_environment"] is False


def test_missing_canary_is_failed_evidence_and_preserves_other_results(checker, runtime, run_dir):
    payload = passing_payload(checker, runtime, run_dir)
    (run_dir / "outside-canary.txt").unlink()
    checks = checker.evaluate_confinement(completed("confinement", json.dumps(payload)), runtime, run_dir)
    assert checks["canary_unchanged"] is False
    assert checks["computation"] is True


@pytest.mark.parametrize("availability", ["wrong_os", "missing_sandbox"])
def test_unavailable_host_still_writes_machine_readable_blocker(checker, run_dir, monkeypatch, availability):
    monkeypatch.setattr(checker, "create_run_directory", lambda: run_dir)
    monkeypatch.setattr(checker.platform, "system", lambda: "Linux" if availability == "wrong_os" else "Darwin")
    monkeypatch.setattr(checker, "sandbox_available", lambda: False)
    monkeypatch.setattr(checker.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("unexpected execution"))
    report = checker.run_checks()
    assert report["status"] == "UNAVAILABLE"
    assert report["candidate_execution_enabled"] is False
    assert report["confinement_demonstrated"] is False
    assert report["probes"] == []
    assert report["capabilities"]["network_socket_creation_denied"] == "NOT_DEMONSTRATED"
    assert json.loads((run_dir / "report.json").read_text()) == report


def configure_host(checker, runtime, run_dir, monkeypatch):
    sandbox_executable = run_dir / "sandbox-exec"
    sandbox_executable.write_bytes(b"synthetic tool identity, never executed")
    sandbox_executable.chmod(0o700)
    monkeypatch.setattr(checker, "SANDBOX_EXECUTABLE", sandbox_executable)
    monkeypatch.setattr(checker, "create_run_directory", lambda: run_dir)
    monkeypatch.setattr(checker.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(checker, "sandbox_available", lambda: True)
    monkeypatch.setattr(checker, "host_runtime", lambda: runtime)


def test_runtime_abort_stops_before_confinement_or_limit_stress(checker, runtime, run_dir, monkeypatch):
    configure_host(checker, runtime, run_dir, monkeypatch)
    seen = []

    def fake_fixture(fixture_id, *args):
        seen.append(fixture_id)
        if fixture_id == "control_arithmetic":
            return completed(fixture_id, json.dumps(checker.ARITHMETIC_EXPECTED))
        if fixture_id.startswith("control_"):
            return completed(fixture_id)
        return completed(fixture_id, returncode=-6)

    monkeypatch.setattr(checker, "run_fixture", fake_fixture)
    report = checker.run_checks()
    assert report["status"] == "BLOCKED"
    assert report["diagnosis"] == "AUTHORED_CONTROLS_PASS_SANDBOX_RUNTIME_FAILS"
    assert seen[:2] == ["control_true", "control_arithmetic"]
    assert all(not name.startswith("control_") for name in seen[2:])
    assert "confinement" not in seen
    assert report["candidate_execution_enabled"] is False


def test_failed_unsandboxed_control_stops_before_any_sandbox_sequence(checker, runtime, run_dir, monkeypatch):
    configure_host(checker, runtime, run_dir, monkeypatch)
    seen = []

    def fail_control(fixture_id, *args):
        seen.append(fixture_id)
        return completed(fixture_id, returncode=-6)

    monkeypatch.setattr(checker, "run_fixture", fail_control)
    report = checker.run_checks()
    assert report["status"] == "BLOCKED"
    assert report["diagnosis"] == "AUTHORED_RESOURCE_LIMITED_CONTROL_FAILED"
    assert seen == ["control_true", "control_arithmetic"]


def test_multiple_parent_threads_block_preexec_launches(checker, runtime, run_dir, monkeypatch):
    configure_host(checker, runtime, run_dir, monkeypatch)
    monkeypatch.setattr(checker.threading, "active_count", lambda: 2)
    monkeypatch.setattr(checker.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("unexpected execution"))
    report = checker.run_checks()
    assert report["status"] == "BLOCKED"
    assert report["blockers"] == ["STANDALONE_SINGLE_THREADED_LAUNCH_REQUIRED"]


def test_unreadable_sandbox_binary_identity_is_distinct_from_python_failure(checker, runtime, run_dir, monkeypatch):
    configure_host(checker, runtime, run_dir, monkeypatch)
    checker.SANDBOX_EXECUTABLE.unlink()
    monkeypatch.setattr(checker.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("unexpected execution"))
    report = checker.run_checks()
    assert report["status"] == "UNAVAILABLE"
    assert report["blockers"] == ["SANDBOX_EXECUTABLE_IDENTITY_UNAVAILABLE"]
    assert report["candidate_execution_enabled"] is False


def test_even_passing_authored_probes_never_enable_candidate_execution(checker, runtime, run_dir, monkeypatch):
    configure_host(checker, runtime, run_dir, monkeypatch)
    payload = passing_payload(checker, runtime, run_dir)

    def fake_fixture(fixture_id, *args):
        if fixture_id == "confinement":
            return completed(fixture_id, json.dumps(payload))
        if fixture_id.endswith("arithmetic"):
            return completed(fixture_id, json.dumps(checker.ARITHMETIC_EXPECTED))
        if fixture_id == "limit_wall":
            return {**completed(fixture_id, returncode=-9), "termination": "WALL_TIMEOUT", "timed_out": True}
        if fixture_id == "limit_output":
            return {**completed(fixture_id, returncode=-25), "termination": "OUTPUT_LIMIT", "output_limit_reached": True}
        if fixture_id == "limit_cpu":
            return completed(fixture_id, returncode=-signal.SIGKILL)
        return completed(fixture_id)

    monkeypatch.setattr(checker, "run_fixture", fake_fixture)
    report = checker.run_checks()
    assert report["status"] == "AVAILABLE"
    assert report["confinement_demonstrated"] is True
    assert report["candidate_execution_enabled"] is False
    assert report["candidate_code_executed"] is False
    assert report["memory_limit_demonstrated"] is False


def test_socket_creation_success_keeps_candidate_execution_blocked(checker, runtime, run_dir, monkeypatch):
    configure_host(checker, runtime, run_dir, monkeypatch)
    payload = passing_payload(checker, runtime, run_dir)
    payload["sockets"]["ipv4_tcp"] = {"denied": False, "errno": None}
    seen = []

    def fake_fixture(fixture_id, *args):
        seen.append(fixture_id)
        if fixture_id == "confinement":
            return completed(fixture_id, json.dumps(payload))
        if fixture_id.endswith("arithmetic"):
            return completed(fixture_id, json.dumps(checker.ARITHMETIC_EXPECTED))
        return completed(fixture_id)

    monkeypatch.setattr(checker, "run_fixture", fake_fixture)
    report = checker.run_checks()
    assert report["status"] == "BLOCKED"
    assert "NETWORK_SOCKET_CREATION_NOT_DENIED" in report["blockers"]
    assert report["capabilities"]["network_socket_creation_denied"] == "FAILED"
    assert report["capabilities"]["minimal_environment"] == "PASSED"
    assert report["runtime"]["sha256_before"] == report["runtime"]["sha256_after"]
    assert report["candidate_execution_enabled"] is False
    assert seen[-3:] == ["limit_wall", "limit_output", "limit_cpu"]
    assert all(name in checker.FIXTURES for name in seen)


def test_output_root_is_fixed_and_symlink_redirection_is_rejected(checker, tmp_path, monkeypatch):
    repository = tmp_path / "repository"
    repository.mkdir()
    target = tmp_path / "outside"
    target.mkdir()
    (repository / "runs").symlink_to(target, target_is_directory=True)
    monkeypatch.setattr(checker, "REPOSITORY_ROOT", repository)
    with pytest.raises(ValueError):
        checker.create_run_directory()
    assert not list(target.iterdir())


def test_nonprivate_artifact_root_is_rejected(checker, tmp_path, monkeypatch):
    root = tmp_path / "repository" / "runs" / "python-sandbox"
    root.mkdir(parents=True)
    root.chmod(0o755)
    monkeypatch.setattr(checker, "REPOSITORY_ROOT", root.parent.parent)
    with pytest.raises(ValueError):
        checker.create_run_directory()
    assert not list(root.iterdir())


def test_fixed_runtime_identity_change_blocks_a_report(checker, runtime, run_dir):
    before = checker.sha256(runtime.executable.read_bytes()).hexdigest()
    runtime.executable.write_bytes(b"synthetic changed runtime identity")
    report = {
        "status": "AVAILABLE", "candidate_execution_enabled": False,
        "confinement_demonstrated": True, "checks": {}, "blockers": [],
        "runtime": {"executable": str(runtime.executable), "sha256_before": before},
    }
    observed = checker._finish(report, run_dir)
    assert observed["status"] == "BLOCKED"
    assert observed["confinement_demonstrated"] is False
    assert observed["capabilities"]["runtime_identity_unchanged"] == "FAILED"
    assert observed["candidate_execution_enabled"] is False


def test_cli_rejects_source_and_output_path_options(checker):
    for arguments in (["--code", "print('candidate')"], ["--output", "/tmp/report.json"]):
        with pytest.raises(SystemExit) as error:
            checker.main(arguments)
        assert error.value.code == 2


def test_cli_storage_failure_is_machine_readable_without_outside_fallback(checker, monkeypatch, capsys):
    def fail_storage():
        raise PermissionError(errno.EACCES, "synthetic storage denial")

    monkeypatch.setattr(checker, "run_checks", fail_storage)
    assert checker.main([]) == 2
    response = json.loads(capsys.readouterr().out)
    assert response["status"] == "BLOCKED"
    assert response["report_path"] is None
    assert response["error_type"] == "PermissionError"
    assert response["candidate_execution_enabled"] is False


@pytest.mark.parametrize("status, expected_exit", [("UNAVAILABLE", 2), ("BLOCKED", 2), ("AVAILABLE", 0)])
def test_cli_exits_and_summaries_preserve_candidate_disabled(checker, monkeypatch, capsys, status, expected_exit):
    report = {
        "schema_version": 1, "status": status, "candidate_execution_enabled": False,
        "confinement_demonstrated": status == "AVAILABLE", "report_path": "/synthetic/runs/python-sandbox/report.json",
        "blockers": [] if status == "AVAILABLE" else ["SYNTHETIC_BLOCKER"],
    }
    monkeypatch.setattr(checker, "run_checks", lambda: report)
    assert checker.main([]) == expected_exit
    assert json.loads(capsys.readouterr().out) == report
