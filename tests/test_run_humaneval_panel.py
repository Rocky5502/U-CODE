"""Offline and mocked-gateway tests for the original-prompt HumanEval panel."""

from collections import Counter
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import random
import socket
import stat
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from ucode.cloudrouter import CloudRouterGateway
from ucode.provider_clients import ProviderAPIError, ProviderClient
from ucode.provider_registry import GATEWAY_PROVIDER_SPECS, ProviderResponseRecord


def test_humaneval_collector_exists():
    script = Path(__file__).resolve().parents[1] / "scripts" / "run_humaneval_panel.py"
    assert script.is_file(), "The original-prompt collector must be reproducible."


@pytest.fixture
def runner():
    from scripts import run_humaneval_panel

    return run_humaneval_panel


@pytest.fixture
def panel(runner):
    tasks = tuple({
        "task_id": f"HumanEval/{number}",
        "entry_point": f"function_{number}",
        "prompt": f'def function_{number}(value):\n    """ORIGINAL_PROMPT_{number}.\n    >>> function_{number}(0)\n    0\n    """\n',
    } for number in runner.TASK_NUMBERS)
    return runner.Panel(
        tasks=tasks,
        source={"repository": "openai/human-eval", "commit": runner.SOURCE_COMMIT,
                "compressed_sha256": "a" * 64, "source_manifest_sha256": "b" * 64},
        pool_sha256="c" * 64,
        public_configuration_sha256="d" * 64,
        visible_examples=45, additional_inputs=2274,
        model_env_by_route={spec.provider_id: spec.model_env_var for spec in GATEWAY_PROVIDER_SPECS},
    )


@pytest.fixture
def scoped_root(runner, tmp_path, monkeypatch):
    repository = tmp_path / "repository"
    repository.mkdir()
    monkeypatch.setattr(runner, "ROOT", repository)
    return repository / "runs" / "humaneval-api-panel"


def fake_gateway(callback=None):
    aliases = {spec.provider_id: f"mock/{spec.provider_id}-model" for spec in GATEWAY_PROVIDER_SPECS}
    keys = tuple(f"SYNTHETIC_{route}_KEY_ONLY" for route in aliases)
    calls = []

    def transport(url, headers, payload, timeout):
        calls.append({"url": url, "headers": headers, "payload": payload, "timeout": timeout})
        if callback is not None:
            return callback(len(calls), url, headers, payload, timeout)
        return {
            "model": payload["model"],
            "choices": [{"message": {"content": "RAW_GENERATED_TEXT_NEVER_EXECUTED"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 8},
        }

    clients = {
        spec.provider_id: ProviderClient(
            spec, aliases[spec.provider_id], keys[index],
            endpoint="https://console.cloudrouter.online/v1", transport=transport,
        )
        for index, spec in enumerate(GATEWAY_PROVIDER_SPECS)
    }
    return CloudRouterGateway(clients, aliases, keys), calls


def receipt_events(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_plan_has_324_unique_slots_six_routes_and_exact_original_prompt_digests(runner, panel):
    plan = runner.make_plan(panel, "unit-panel")
    assert len(plan["slots"]) == 324
    assert plan["seed"] == 20271227
    assert plan["draws_per_task_route"] == 3
    assert plan["max_output_tokens"] == 2048
    assert plan["generation_settings"] == {
        "temperature": 0.7,
        "other_parameters": "gateway defaults; no model-side seed",
    }
    assert plan["input_frame_version"] == "v1"
    assert tuple(plan["route_ids"]) == runner.ROUTE_IDS
    assert "qwen" in plan["route_ids"] and "glm" not in plan["route_ids"]
    assert len({slot["request_id"] for slot in plan["slots"]}) == 324
    counts = Counter((slot["task_id"], slot["route_id"]) for slot in plan["slots"])
    assert len(counts) == 108 and set(counts.values()) == {3}
    prompts = {task["task_id"]: task["prompt"] for task in panel.tasks}
    assert all(slot["prompt_sha256"] == sha256(prompts[slot["task_id"]].encode()).hexdigest() for slot in plan["slots"])
    assert "ORIGINAL_PROMPT" not in json.dumps(plan)


def test_request_order_is_deterministic_and_uses_private_random_generator(runner, panel):
    state = random.getstate()
    first = runner.make_plan(panel, "unit-panel")
    second = runner.make_plan(panel, "unit-panel")
    assert first == second
    assert random.getstate() == state
    assert [slot["request_id"] for slot in first["slots"]] != sorted(slot["request_id"] for slot in first["slots"])
    unhashed = {key: value for key, value in first.items() if key != "plan_sha256"}
    assert first["plan_sha256"] == runner.digest(unhashed)


def test_changing_original_prompt_changes_prompt_and_plan_digests(runner, panel):
    tasks = [dict(task) for task in panel.tasks]
    tasks[0]["prompt"] += "\n"
    changed = replace(panel, tasks=tuple(tasks))
    assert runner.make_plan(changed, "unit-panel")["plan_sha256"] != runner.make_plan(panel, "unit-panel")["plan_sha256"]


def test_missing_source_prevents_panel_construction(runner, monkeypatch):
    from scripts import build_humaneval_query_pool as builder

    def missing():
        raise FileNotFoundError("local cache absent")

    monkeypatch.setattr(builder, "load_pinned_records", missing)
    with pytest.raises(runner.PanelError) as error:
        runner.load_panel("v2.1")
    assert error.value.code == "SOURCE_CACHE_UNAVAILABLE"


def test_v2_1_panel_is_pinned_and_keeps_query_inputs_out_of_model_plan(runner):
    if not runner.POOL_V2_1_PATH.is_file():
        pytest.skip("optional pinned HumanEval query pool is absent")
    loaded = runner.load_panel("v2.1")
    plan = runner.make_plan(loaded, runner.V2_1_DEFAULT_STUDY)
    assert loaded.input_frame_version == "v2.1"
    assert loaded.visible_examples == 45
    assert loaded.additional_inputs == 2282
    assert loaded.pool_sha256 == runner.EXPECTED_POOL_V2_1_SHA256
    assert plan["input_frame_version"] == "v2.1"
    assert plan["additional_unlabeled_inputs"] == 2282
    assert len(plan["slots"]) == 324
    assert "query_inputs" not in json.dumps(plan)
    assert "canonical_solution" not in json.dumps(plan)
    assert "hidden_tests" not in json.dumps(plan)


@pytest.mark.parametrize("study", ["", "../escape", "/tmp/study", "a/b", "A study", "x\nsecret", "a" * 65])
def test_invalid_study_ids_are_rejected_without_echo(runner, panel, study):
    with pytest.raises(runner.PanelError) as error:
        runner.make_plan(panel, study)
    assert error.value.code == "INVALID_STUDY_ID"


def test_preview_never_builds_gateway_reads_private_files_or_opens_network(runner, panel, scoped_root, monkeypatch, capsys):
    monkeypatch.setattr(runner, "load_panel", lambda: panel)
    monkeypatch.setattr(runner, "build_live_gateway", lambda: pytest.fail("preview requested gateway"))
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: pytest.fail("preview requested network"))
    real_open = Path.open

    def reject_private(path, *args, **kwargs):
        assert "Private-API" not in str(path)
        assert path.name not in {"Models.txt", "CloudRouter.txt"}
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", reject_private)
    assert runner.main(["--study", "preview-only"]) == 0
    response = json.loads(capsys.readouterr().out)
    assert response["mode"] == "preview" and response["api_attempts"] == 0
    assert response["planned_slots"] == 324
    assert not scoped_root.exists()
    assert "ORIGINAL_PROMPT" not in json.dumps(response)
    assert "model_aliases" not in response


def test_live_flag_without_rotation_confirmation_cannot_load_private_configuration(runner, monkeypatch, capsys):
    monkeypatch.setattr(runner, "build_live_gateway", lambda: pytest.fail("unconfirmed private read"))
    monkeypatch.setattr(runner, "load_panel", lambda: pytest.fail("unconfirmed live run"))
    assert runner.main(["--study", "rotation-blocked", "--live-api"]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["error_code"] == "CREDENTIAL_ROTATION_UNCONFIRMED"
    assert result["api_attempts"] == 0


def test_live_collection_freezes_manifest_and_all_receipts_before_first_call(runner, panel, scoped_root, monkeypatch, capsys):
    study = "mocked-all-routes"
    directory = scoped_root / study
    seen = []

    def response(index, url, headers, payload, timeout):
        assert (directory / "manifest.json").is_file()
        assert len(list((directory / "receipts").glob("*.jsonl"))) == 324
        manifest = json.loads((directory / "manifest.json").read_text())
        assert manifest["plan_sha256"]
        assert all(item["model_alias"] for item in manifest["routes"])
        assert manifest["request_policy"]["automatic_retry"] is False
        seen.append(payload)
        print("RAW_PROVIDER_PRINT_MUST_NOT_ESCAPE")
        return {"model": payload["model"], "choices": [{"message": {"content": "RAW_CANDIDATE_MUST_NOT_PRINT"}, "finish_reason": "stop"}]}

    gateway, calls = fake_gateway(response)
    monkeypatch.setattr(runner, "load_panel", lambda: panel)
    monkeypatch.setattr(runner, "build_live_gateway", lambda: gateway)
    assert runner.main(["--study", study, "--live-api", "--credentials-rotated"]) == 0
    output = capsys.readouterr()
    summary = json.loads(output.out)
    assert not output.err
    assert "RAW_" not in output.out
    assert summary["api_attempts"] == 324 and summary["statuses"]["completed"] == 324
    assert len(calls) == 324
    plan = json.loads((directory / "plan.json").read_text())
    prompt_by_task = {task["task_id"]: task["prompt"] for task in panel.tasks}
    for slot, payload in zip(plan["slots"], seen):
        assert payload["messages"] == [{"role": "user", "content": prompt_by_task[slot["task_id"]]}]
        assert payload["max_tokens"] == 2048
        assert payload["temperature"] == 0.7
        assert payload["model"] == gateway.model_ids[slot["route_id"]]
        events = receipt_events(directory / "receipts" / (slot["request_id"] + ".jsonl"))
        assert [event["event"] for event in events] == ["reserved", "attempt_started", "final"]
        assert events[-1]["status"] == "completed"
        assert events[-1]["response"]["response_text"] == "RAW_CANDIDATE_MUST_NOT_PRINT"
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE((directory / "manifest.json").stat().st_mode) == 0o600
    assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in (directory / "receipts").iterdir())


def test_existing_study_cannot_be_reused_and_gateway_is_not_built(runner, panel, scoped_root, monkeypatch):
    monkeypatch.setattr(runner, "load_panel", lambda: panel)
    gateway, calls = fake_gateway()
    monkeypatch.setattr(runner, "build_live_gateway", lambda: gateway)
    runner.run_study("exclusive-study", live_api=True, credentials_rotated=True)
    assert len(calls) == 324
    monkeypatch.setattr(runner, "build_live_gateway", lambda: pytest.fail("existing study loaded private config"))
    with pytest.raises(runner.PanelError) as error:
        runner.run_study("exclusive-study", live_api=True, credentials_rotated=True)
    assert error.value.code == "STUDY_ALREADY_EXISTS"
    assert len(calls) == 324


def test_gateway_errors_are_redacted_and_never_retried(runner, panel, scoped_root, monkeypatch, capsys):
    sentinel = "RAW_ERROR_BODY_SECRET_SENTINEL"

    def response(index, *args):
        print(sentinel)
        raise ProviderAPIError(sentinel, input_tokens=3, output_tokens=0)

    gateway, calls = fake_gateway(response)
    monkeypatch.setattr(runner, "load_panel", lambda: panel)
    monkeypatch.setattr(runner, "build_live_gateway", lambda: gateway)
    assert runner.main(["--study", "mocked-failures", "--live-api", "--credentials-rotated"]) == 2
    output = capsys.readouterr()
    assert sentinel not in output.out + output.err
    summary = json.loads(output.out)
    assert summary["statuses"]["failed"] == 324 and summary["api_attempts"] == 324
    assert len(calls) == 324
    for path in (scoped_root / "mocked-failures").rglob("*.json*"):
        assert sentinel not in path.read_text()


def test_configuration_failure_accounts_for_all_unattempted_slots_without_echo(runner, panel, scoped_root, monkeypatch, capsys):
    def fail():
        print("RAW_CONFIG_SENTINEL")
        raise ValueError("RAW_CONFIG_EXCEPTION_SENTINEL")

    monkeypatch.setattr(runner, "load_panel", lambda: panel)
    monkeypatch.setattr(runner, "build_live_gateway", fail)
    assert runner.main(["--study", "mocked-config-fail", "--live-api", "--credentials-rotated"]) == 2
    output = capsys.readouterr()
    assert "RAW_" not in output.out + output.err
    summary = json.loads(output.out)
    assert summary["api_attempts"] == 0 and summary["statuses"]["not_attempted"] == 324
    assert (scoped_root / "mocked-config-fail" / "manifest.json").is_file()
    for path in (scoped_root / "mocked-config-fail").rglob("*.json*"):
        assert "RAW_" not in path.read_text()


def test_interrupt_preserves_ambiguous_attempt_and_unattempted_denominator(runner, panel, scoped_root, monkeypatch):
    def response(index, url, headers, payload, timeout):
        if index == 2:
            raise KeyboardInterrupt()
        return {"choices": [{"message": {"content": "inert"}, "finish_reason": "stop"}]}

    gateway, calls = fake_gateway(response)
    monkeypatch.setattr(runner, "load_panel", lambda: panel)
    monkeypatch.setattr(runner, "build_live_gateway", lambda: gateway)
    summary = runner.run_study("mocked-interrupt", live_api=True, credentials_rotated=True)
    assert len(calls) == 2
    assert summary["api_attempts"] == 2
    assert summary["statuses"] == {"completed": 1, "failed": 0, "interrupted": 1, "not_attempted": 322, "receipt_write_failed": 0}
    assert sum(summary["statuses"].values()) == 324
    assert summary["candidate_code_executed"] is False


def test_response_binding_mismatch_is_a_failed_slot_without_raw_text(runner, panel, scoped_root, monkeypatch):
    aliases = {route: f"mock/{route}" for route in runner.ROUTE_IDS}
    calls = []

    def complete(route, prompt, *, request_id, max_output_tokens, temperature):
        assert temperature == 0.7
        calls.append(request_id)
        return ProviderResponseRecord(
            request_id="wrong-request", provider_id=route, model_id=aliases[route],
            prompt_sha256=sha256(prompt.encode()).hexdigest(),
            response_text="RAW_WRONG_BINDING", finish_reason="stop",
        )

    monkeypatch.setattr(runner, "load_panel", lambda: panel)
    monkeypatch.setattr(runner, "build_live_gateway", lambda: SimpleNamespace(model_ids=aliases, complete=complete))
    summary = runner.run_study("mocked-binding", live_api=True, credentials_rotated=True)
    assert summary["statuses"]["failed"] == 324 and len(calls) == 324
    assert all("RAW_WRONG_BINDING" not in path.read_text() for path in (scoped_root / "mocked-binding").rglob("*.json*"))


def test_artifact_root_symlink_is_rejected_before_gateway(runner, panel, scoped_root, monkeypatch, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (scoped_root.parent.parent / "runs").symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(runner, "load_panel", lambda: panel)
    monkeypatch.setattr(runner, "build_live_gateway", lambda: pytest.fail("redirected output read private config"))
    with pytest.raises(runner.PanelError) as error:
        runner.run_study("symlink-root", live_api=True, credentials_rotated=True)
    assert error.value.code == "UNSAFE_ARTIFACT_PATH"
    assert not list(outside.iterdir())


def test_pinned_loader_keeps_original_prompts_and_rejects_modified_pool(runner, monkeypatch, tmp_path):
    from scripts import build_humaneval_query_pool as builder
    from scripts import prepare_humaneval_panel as preparation

    records = {f"HumanEval/{number}": {
        "task_id": f"HumanEval/{number}", "entry_point": f"entry_{number}",
        "prompt": f"ORIGINAL_{number}\n", "canonical_solution": "DO_NOT_SEND_SOLUTION",
        "test": "DO_NOT_SEND_HIDDEN_TEST",
    } for number in runner.TASK_NUMBERS}
    expected_pool = {"tasks": [{"task_id": task_id, "visible_examples": [{"args": []}], "query_input_count": 1} for task_id in records]}
    pool_raw = builder.serialize_pool(expected_pool)
    pool_path = tmp_path / "pool.json"
    pool_path.write_bytes(pool_raw)
    config_path = tmp_path / "public.json"
    config_path.write_text(json.dumps({
        "cloudrouter": {"provider_ids": list(runner.ROUTE_IDS)},
        "providers": [{"provider_id": spec.provider_id, "model_env_var": spec.model_env_var} for spec in GATEWAY_PROVIDER_SPECS],
    }))
    monkeypatch.setattr(runner, "POOL_PATH", pool_path)
    monkeypatch.setattr(runner, "PUBLIC_CONFIG_PATH", config_path)
    monkeypatch.setattr(runner, "EXPECTED_POOL_SHA256", sha256(pool_raw).hexdigest())
    monkeypatch.setattr(runner, "EXPECTED_VISIBLE_EXAMPLES", 18)
    monkeypatch.setattr(runner, "EXPECTED_ADDITIONAL_INPUTS", 18)
    monkeypatch.setattr(builder, "load_pinned_records", lambda: (records, runner.EXPECTED_SOURCE_MANIFEST_SHA256))
    monkeypatch.setattr(builder, "build_pool", lambda *args, **kwargs: expected_pool)
    loaded = runner.load_panel()
    assert loaded.tasks[0]["prompt"] == records[loaded.tasks[0]["task_id"]]["prompt"]
    assert "canonical_solution" not in json.dumps(loaded.tasks)
    assert "DO_NOT_SEND" not in json.dumps(runner.make_plan(loaded, "inert-loader"))
    pool_path.write_bytes(pool_raw + b"\n")
    with pytest.raises(runner.PanelError) as error:
        runner.load_panel()
    assert error.value.code == "PINNED_POOL_MISMATCH"
