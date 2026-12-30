#!/usr/bin/env python3
"""Preview or collect a pinned original-prompt HumanEval API panel.

Preview is the default and reads public metadata and the pinned local cache
only. Live collection additionally requires an explicit credential-rotation
confirmation. This collector never imports, compiles or executes benchmark
source or generated responses. All live artifacts remain in ignored runs/.
"""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
import random
import re
import stat
import sys
import time
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT, ROOT / "src"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

SOURCE_COMMIT = "b9453e8f1865df0a0057a1383767caa400acfbcf"
EXPECTED_SOURCE_MANIFEST_SHA256 = "f01f3b326a55cb0b5c0e192a1fcba70f381718c2fae241d79c0b068d946da383"
EXPECTED_POOL_SHA256 = "3c03fe637ae2f5b13d34e45758c3031d2662a89d1ac3639b281a34d0b6e7d2d0"
POOL_PATH = ROOT / "data/external_control/humaneval_query_pool.json"
POOL_V2_1_PATH = ROOT / "data/external_control/humaneval_query_pool_v2_1.json"
EXPECTED_POOL_V2_1_SHA256 = "2316c6765f9c1fb8ca2a6405633e4156e4b877cc139cc28c2f069a6e3e93c516"
PUBLIC_CONFIG_PATH = ROOT / "configs/formal_verification_api_providers.json"
ROUTE_IDS = ("openai", "anthropic", "google", "deepseek", "moonshot_kimi", "qwen")
TASK_NUMBERS = (5, 6, 7, 8, 12, 14, 15, 18, 26, 29, 33, 37, 40, 43, 48, 56, 58, 62)
SEED = 20271227
DRAWS = 3
MAX_OUTPUT_TOKENS = 2048
GENERATION_TEMPERATURE = 0.7
MAX_RESPONSE_BYTES = 256 * 1024
EXPECTED_VISIBLE_EXAMPLES = 45
EXPECTED_ADDITIONAL_INPUTS = 2274
DEFAULT_STUDY = "humaneval-original-v1-seed20271227"
V2_1_DEFAULT_STUDY = "humaneval-v2-1-seed20271228"
STATUSES = ("completed", "failed", "interrupted", "not_attempted", "receipt_write_failed")
SAFE_ERROR_CODES = frozenset({
    "INVALID_STUDY_ID", "INVALID_PANEL", "PUBLIC_CONFIGURATION_MISMATCH",
    "PINNED_SOURCE_MISMATCH", "PINNED_POOL_MISMATCH", "SOURCE_CACHE_UNAVAILABLE",
    "CREDENTIAL_ROTATION_UNCONFIRMED", "STUDY_ALREADY_EXISTS", "UNSAFE_ARTIFACT_PATH",
    "ARTIFACT_WRITE_FAILED", "INVALID_PROVIDER_RECEIPT", "RECEIPT_BINDING_MISMATCH",
    "PROVIDER_REQUEST_FAILED", "GATEWAY_CONFIGURATION_FAILED", "INVALID_MODEL_ALIASES",
    "COLLECTION_INTERRUPTED", "PRECALL_STORAGE_FAILED", "POSTCALL_STORAGE_FAILED",
    "PRIOR_SLOT_STORAGE_FAILED", "UNEXPECTED_SETUP_FAILURE",
})


class PanelError(ValueError):
    """A fixed diagnostic code with no provider text, paths or credential values."""

    def __init__(self, code: str):
        self.code = code if code in SAFE_ERROR_CODES else "UNEXPECTED_SETUP_FAILURE"
        super().__init__(self.code)


@dataclass(frozen=True)
class Panel:
    tasks: tuple[dict, ...]
    source: dict
    pool_sha256: str
    public_configuration_sha256: str
    visible_examples: int
    additional_inputs: int
    model_env_by_route: dict[str, str]
    input_frame_version: str = "v1"


def canonical_bytes(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def digest(value: Any) -> str:
    return sha256(canonical_bytes(value)).hexdigest()


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _read_public_json(path: Path, maximum: int) -> tuple[dict, bytes]:
    with path.open("rb") as stream:
        raw = stream.read(maximum + 1)
    if len(raw) > maximum:
        raise ValueError("Public JSON exceeds bound")
    value = json.loads(raw, object_pairs_hook=_unique_object)
    if type(value) is not dict:
        raise ValueError("Public JSON must be an object")
    return value, raw


def load_panel(input_frame_version: str = "v1") -> Panel:
    """Authenticate local public data and retain original prompts as inert text."""
    from scripts import build_humaneval_query_pool as builder
    from scripts import prepare_humaneval_panel as preparation

    try:
        records, source_manifest_digest = builder.load_pinned_records()
    except (OSError, ValueError):
        raise PanelError("SOURCE_CACHE_UNAVAILABLE") from None
    if source_manifest_digest != EXPECTED_SOURCE_MANIFEST_SHA256:
        raise PanelError("PINNED_SOURCE_MISMATCH")
    if input_frame_version == "v1":
        pool_path = POOL_PATH
        expected_pool_sha256 = EXPECTED_POOL_SHA256
    elif input_frame_version == "v2.1":
        pool_path = POOL_V2_1_PATH
        expected_pool_sha256 = EXPECTED_POOL_V2_1_SHA256
    else:
        raise PanelError("INVALID_PANEL")
    try:
        pool, pool_raw = _read_public_json(pool_path, 2 * 1024 * 1024)
        if input_frame_version == "v1":
            rebuilt = builder.build_pool(records, source_manifest_sha256=source_manifest_digest)
            expected_bytes = builder.serialize_pool(rebuilt)
            visible_count = sum(len(task["visible_examples"]) for task in pool["tasks"])
            expected_query_count = EXPECTED_ADDITIONAL_INPUTS
        else:
            from scripts import build_humaneval_query_pool_v2 as builder_v2

            rebuilt = builder_v2.build_pool(records, source_manifest_sha256=source_manifest_digest)
            expected_bytes = builder_v2.serialize_pool(rebuilt)
            visible_pool = builder.build_pool(records, source_manifest_sha256=source_manifest_digest)
            visible_count = sum(len(task["visible_examples"]) for task in visible_pool["tasks"])
            expected_query_count = 2282
        if sha256(pool_raw).hexdigest() != expected_pool_sha256 or pool_raw != expected_bytes:
            raise PanelError("PINNED_POOL_MISMATCH")
        query_count = sum(task["query_input_count"] for task in pool["tasks"])
        if visible_count != EXPECTED_VISIBLE_EXAMPLES or query_count != expected_query_count:
            raise PanelError("PINNED_POOL_MISMATCH")
    except PanelError:
        raise
    except (OSError, ValueError, TypeError, KeyError):
        raise PanelError("PINNED_POOL_MISMATCH") from None
    try:
        configuration, config_raw = _read_public_json(PUBLIC_CONFIG_PATH, 256 * 1024)
        if tuple(configuration["cloudrouter"]["provider_ids"]) != ROUTE_IDS:
            raise ValueError("Route roster differs")
        model_env = {row["provider_id"]: row["model_env_var"] for row in configuration["providers"] if row["provider_id"] in ROUTE_IDS}
        if set(model_env) != set(ROUTE_IDS) or any(not re.fullmatch(r"UCODE_[A-Z]+_MODEL", value) for value in model_env.values()):
            raise ValueError("Public alias metadata differs")
    except (OSError, ValueError, TypeError, KeyError):
        raise PanelError("PUBLIC_CONFIGURATION_MISMATCH") from None
    try:
        tasks = tuple({
            "task_id": f"HumanEval/{number}",
            "entry_point": records[f"HumanEval/{number}"]["entry_point"],
            "prompt": records[f"HumanEval/{number}"]["prompt"],
        } for number in TASK_NUMBERS)
    except (KeyError, TypeError):
        raise PanelError("INVALID_PANEL") from None
    return Panel(
        tasks=tasks,
        source={"repository": preparation.SOURCE_REPOSITORY, "commit": SOURCE_COMMIT,
                "compressed_sha256": preparation.EXPECTED_GZIP_SHA256,
                "source_manifest_sha256": source_manifest_digest},
        pool_sha256=sha256(pool_raw).hexdigest(), public_configuration_sha256=sha256(config_raw).hexdigest(),
        visible_examples=visible_count, additional_inputs=query_count, model_env_by_route=model_env,
        input_frame_version=input_frame_version,
    )


def _study_id(study: str) -> str:
    if type(study) is not str or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", study):
        raise PanelError("INVALID_STUDY_ID")
    return study


def make_plan(panel: Panel, study: str) -> dict:
    study = _study_id(study)
    if (
        tuple(task.get("task_id") for task in panel.tasks) != tuple(f"HumanEval/{number}" for number in TASK_NUMBERS)
        or any(type(task.get("prompt")) is not str or not task["prompt"] or len(task["prompt"].encode("utf-8")) > 128 * 1024 for task in panel.tasks)
        or set(panel.model_env_by_route) != set(ROUTE_IDS)
    ):
        raise PanelError("INVALID_PANEL")
    prompts = [{"task_id": task["task_id"], "entry_point": task["entry_point"],
                "prompt_sha256": sha256(task["prompt"].encode("utf-8")).hexdigest(),
                "prompt_utf8_bytes": len(task["prompt"].encode("utf-8"))} for task in panel.tasks]
    slots = []
    for task in prompts:
        number = int(task["task_id"].split("/")[1])
        for route in ROUTE_IDS:
            for draw in range(1, DRAWS + 1):
                slots.append({"request_id": f"{study}-he{number:03d}-draw{draw:02d}-{route}",
                              "task_id": task["task_id"], "route_id": route, "draw": draw,
                              "prompt_sha256": task["prompt_sha256"]})
    random.Random(SEED).shuffle(slots)
    for index, slot in enumerate(slots):
        slot["request_order"] = index
    result = {
        "schema_version": 1, "study": study, "seed": SEED, "draws_per_task_route": DRAWS,
        "input_frame_version": panel.input_frame_version,
        "task_count": len(prompts), "route_ids": list(ROUTE_IDS), "planned_slots": len(slots),
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "generation_settings": {
            "temperature": GENERATION_TEMPERATURE,
            "other_parameters": "gateway defaults; no model-side seed",
        },
        "source": dict(panel.source),
        "pool_sha256": panel.pool_sha256, "public_configuration_sha256": panel.public_configuration_sha256,
        "visible_examples": panel.visible_examples, "additional_unlabeled_inputs": panel.additional_inputs,
        "prompt_package": "exact_original_full_humaneval_prompt_no_wrapper",
        "prompts": prompts, "prompt_set_sha256": digest(prompts), "slots": slots,
        "routes": [{"route_id": route, "model_env_var": panel.model_env_by_route[route],
                    "model_alias": None, "model_alias_resolution": "live_configuration_only"} for route in ROUTE_IDS],
        "candidate_code_executed": False,
    }
    result["plan_sha256"] = digest(result)
    return result


@contextmanager
def quiet_gateway():
    """Discard incidental provider prints without retaining their text in memory."""
    with open(os.devnull, "w", encoding="utf-8") as sink:
        with redirect_stdout(sink), redirect_stderr(sink):
            yield


def build_live_gateway():
    """The sole private-configuration entry point, called only after opt-in."""
    from ucode.cloudrouter import build_cloudrouter_gateway

    return build_cloudrouter_gateway(ROUTE_IDS, live_api=True, timeout_seconds=90)


def _write_exclusive(path: Path, value: dict | list) -> None:
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(canonical_bytes(value) + b"\n")
        stream.flush()
        os.fsync(stream.fileno())


def _append_event(path: Path, event: dict) -> None:
    flags = os.O_RDWR | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "r+b", buffering=0) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600:
            raise PanelError("UNSAFE_ARTIFACT_PATH")
        header = json.loads(stream.readline(8192))
        if header.get("event") != "reserved" or header.get("request_id") != event["request_id"] or header.get("plan_sha256") != event["plan_sha256"]:
            raise PanelError("UNSAFE_ARTIFACT_PATH")
        stream.seek(0, os.SEEK_END)
        stream.write(canonical_bytes(event) + b"\n")
        os.fsync(stream.fileno())


def _reserve_study(plan: dict, panel: Panel) -> Path:
    root = ROOT.resolve(strict=True)
    parent = root / "runs"
    base = parent / "humaneval-api-panel"
    for directory in (parent, base):
        if directory.is_symlink():
            raise PanelError("UNSAFE_ARTIFACT_PATH")
        directory.mkdir(exist_ok=True, mode=0o700)
        info = directory.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or (directory == base and stat.S_IMODE(info.st_mode) & 0o077):
            raise PanelError("UNSAFE_ARTIFACT_PATH")
    directory = base / plan["study"]
    try:
        directory.mkdir(mode=0o700)
    except FileExistsError:
        raise PanelError("STUDY_ALREADY_EXISTS") from None
    receipt_root = directory / "receipts"
    receipt_root.mkdir(mode=0o700)
    _write_exclusive(directory / "plan.json", plan)
    _write_exclusive(directory / "prompts.json", [dict(task) for task in panel.tasks])
    for slot in plan["slots"]:
        _write_exclusive(receipt_root / f"{slot['request_id']}.jsonl", {
            **slot, "schema_version": 1, "event": "reserved", "plan_sha256": plan["plan_sha256"],
        })
    return directory


def _safe_model_alias(value) -> str:
    if (
        type(value) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9./_:@+-]{0,127}", value)
        or re.search(r"api[_-]?key|secret|token|password|credential|bearer|private[_-]?key", value, re.I)
        or value.startswith(("sk-", "sk_", "AIza", "gsk_", "xai-", "ya29."))
    ):
        raise PanelError("INVALID_MODEL_ALIASES")
    return value


def _aliases(gateway) -> dict[str, str]:
    aliases = dict(gateway.model_ids)
    if set(aliases) != set(ROUTE_IDS):
        raise PanelError("INVALID_MODEL_ALIASES")
    return {route: _safe_model_alias(aliases[route]) for route in ROUTE_IDS}


def _number(value, *, integer=False):
    if integer:
        return value if type(value) is int and value >= 0 else None
    return float(value) if type(value) in (int, float) and isfinite(value) and value >= 0 else None


def _response_payload(record, slot: dict, model_alias: str) -> dict:
    from ucode.provider_registry import ProviderResponseRecord

    if not isinstance(record, ProviderResponseRecord) or record.status != "completed":
        raise PanelError("INVALID_PROVIDER_RECEIPT")
    if (record.request_id != slot["request_id"] or record.provider_id != slot["route_id"]
            or record.model_id != model_alias or record.prompt_sha256 != slot["prompt_sha256"]):
        raise PanelError("RECEIPT_BINDING_MISMATCH")
    raw = record.response_text.encode("utf-8")
    if not raw or len(raw) > MAX_RESPONSE_BYTES or record.response_sha256 != sha256(raw).hexdigest():
        raise PanelError("INVALID_PROVIDER_RECEIPT")
    try:
        reported_model = _safe_model_alias(record.reported_model) if record.reported_model is not None else None
    except PanelError:
        reported_model = None
    known_reasons = {"stop", "length", "max_tokens", "end_turn", "unknown", "content_filter", "tool_calls"}
    return {
        "model_alias": model_alias, "reported_model": reported_model,
        "response_text": record.response_text, "response_sha256": record.response_sha256,
        "response_utf8_bytes": len(raw), "finish_reason": record.finish_reason if record.finish_reason in known_reasons else "other",
        "input_tokens": _number(record.input_tokens, integer=True), "output_tokens": _number(record.output_tokens, integer=True),
        "elapsed_seconds": _number(record.elapsed_seconds), "logprob_available": bool(record.logprob_available),
        "usage_metadata_retained": False,
    }


def _summary(plan: dict, rows: list[dict], *, status: str, mode="live", directory: Path | None = None) -> dict:
    counts = {name: sum(row["status"] == name for row in rows) for name in STATUSES}
    return {
        "schema_version": 1, "study": plan["study"], "mode": mode, "status": status,
        "planned_slots": plan["planned_slots"], "task_count": plan["task_count"], "route_ids": plan["route_ids"],
        "draws_per_task_route": DRAWS, "seed": SEED, "max_output_tokens": MAX_OUTPUT_TOKENS,
        "input_frame_version": plan["input_frame_version"],
        "api_attempts": sum(row["attempted"] for row in rows), "statuses": counts,
        "source_commit": SOURCE_COMMIT, "source_manifest_sha256": plan["source"]["source_manifest_sha256"],
        "pool_sha256": plan["pool_sha256"], "prompt_set_sha256": plan["prompt_set_sha256"], "plan_sha256": plan["plan_sha256"],
        "candidate_code_executed": False, "upstream_code_executed": False,
        "directory": str(directory) if directory is not None else None,
    }


def _collect(gateway, aliases: dict, plan: dict, panel: Panel, directory: Path, manifest_sha: str) -> dict:
    prompt_by_task = {task["task_id"]: task["prompt"] for task in panel.tasks}
    rows = [{**slot, "status": "not_attempted", "attempted": False, "reason": None, "receipt_recorded": False} for slot in plan["slots"]]
    stopped = None
    for row in rows:
        path = directory / "receipts" / f"{row['request_id']}.jsonl"
        base = {"schema_version": 1, "request_id": row["request_id"], "plan_sha256": plan["plan_sha256"], "manifest_sha256": manifest_sha}
        if stopped is None:
            try:
                _append_event(path, {**base, "event": "attempt_started", "attempt": 1})
            except (OSError, ValueError):
                stopped = "PRECALL_STORAGE_FAILED"
            else:
                row["attempted"] = True
                response = None
                started = time.monotonic()
                try:
                    with quiet_gateway():
                        receipt = gateway.complete(
                            row["route_id"], prompt_by_task[row["task_id"]],
                            request_id=row["request_id"], max_output_tokens=MAX_OUTPUT_TOKENS,
                            temperature=GENERATION_TEMPERATURE,
                        )
                        response = _response_payload(receipt, row, aliases[row["route_id"]])
                except (KeyboardInterrupt, SystemExit):
                    row.update(status="interrupted", reason="COLLECTION_INTERRUPTED")
                    stopped = "COLLECTION_INTERRUPTED"
                except PanelError as exc:
                    row.update(status="failed", reason=exc.code)
                except Exception:
                    row.update(status="failed", reason="PROVIDER_REQUEST_FAILED")
                else:
                    row.update(status="completed", reason=None)
                event = {**base, "event": "final", "status": row["status"], "attempted": True,
                         "error_code": row["reason"], "elapsed_seconds": round(time.monotonic() - started, 6), "response": response}
                try:
                    _append_event(path, event)
                    row["receipt_recorded"] = True
                except (OSError, ValueError):
                    row.update(status="receipt_write_failed", reason="POSTCALL_STORAGE_FAILED")
                    stopped = "PRIOR_SLOT_STORAGE_FAILED"
        if not row["attempted"]:
            row["reason"] = stopped or "GATEWAY_CONFIGURATION_FAILED"
            try:
                _append_event(path, {**base, "event": "final", "status": "not_attempted", "attempted": False, "error_code": row["reason"], "response": None})
                row["receipt_recorded"] = True
            except (OSError, ValueError):
                row["reason"] = "PRECALL_STORAGE_FAILED"
    if all(row["status"] == "completed" for row in rows):
        status = "completed"
    elif stopped is not None:
        status = "interrupted" if stopped == "COLLECTION_INTERRUPTED" else "storage_failed"
    else:
        status = "completed_with_failures"
    summary = _summary(plan, rows, status=status, directory=directory)
    summary.update({"slot_statuses": rows, "recorded_slots": sum(row["receipt_recorded"] for row in rows),
                    "manifest_sha256": manifest_sha, "finished_utc": datetime.now(timezone.utc).isoformat()})
    _write_exclusive(directory / "summary.json", summary)
    return summary


def _configuration_failure(plan: dict, directory: Path, manifest_sha: str) -> dict:
    rows = []
    for slot in plan["slots"]:
        recorded = True
        try:
            _append_event(directory / "receipts" / f"{slot['request_id']}.jsonl", {
                "schema_version": 1, "event": "final", "request_id": slot["request_id"],
                "plan_sha256": plan["plan_sha256"], "manifest_sha256": manifest_sha,
                "status": "not_attempted", "attempted": False,
                "error_code": "GATEWAY_CONFIGURATION_FAILED", "response": None,
            })
        except (OSError, ValueError):
            recorded = False
        rows.append({**slot, "status": "not_attempted", "attempted": False, "receipt_recorded": recorded,
                     "reason": "GATEWAY_CONFIGURATION_FAILED"})
    summary = _summary(plan, rows, status="configuration_failed", directory=directory)
    summary.update(slot_statuses=rows, recorded_slots=sum(row["receipt_recorded"] for row in rows), manifest_sha256=manifest_sha)
    _write_exclusive(directory / "summary.json", summary)
    return summary


def run_study(study: str, *, live_api=False, credentials_rotated=False, input_frame_version="v1") -> dict:
    _study_id(study)
    if live_api and not credentials_rotated:
        raise PanelError("CREDENTIAL_ROTATION_UNCONFIRMED")
    panel = load_panel() if input_frame_version == "v1" else load_panel(input_frame_version)
    plan = make_plan(panel, study)
    if not live_api:
        rows = [{"status": "not_attempted", "attempted": False} for _ in plan["slots"]]
        return _summary(plan, rows, status="preview_only", mode="preview")
    try:
        directory = _reserve_study(plan, panel)
    except PanelError:
        raise
    except OSError:
        raise PanelError("ARTIFACT_WRITE_FAILED") from None
    gateway = None
    aliases = None
    try:
        with quiet_gateway():
            gateway = build_live_gateway()
            aliases = _aliases(gateway)
    except (Exception, KeyboardInterrupt, SystemExit):
        gateway = None
    manifest = {
        "schema_version": 1, "study": study, "created_utc": datetime.now(timezone.utc).isoformat(),
        "plan_sha256": plan["plan_sha256"], "plan_file_sha256": sha256((directory / "plan.json").read_bytes()).hexdigest(),
        "source": plan["source"], "pool_sha256": plan["pool_sha256"],
        "prompt_set_sha256": plan["prompt_set_sha256"], "prompts": plan["prompts"],
        "prompts_file_sha256": sha256((directory / "prompts.json").read_bytes()).hexdigest(),
        "public_configuration_sha256": plan["public_configuration_sha256"],
        "planned_slots": plan["planned_slots"], "seed": SEED, "draws_per_task_route": DRAWS,
        "routes": [{**route, "model_alias": aliases[route["route_id"]] if aliases is not None else None,
                    "model_alias_resolution": "live_configuration_frozen" if aliases is not None else "configuration_failed"} for route in plan["routes"]],
        "credential_rotation_confirmed_by_invoker": True,
        "request_policy": {
            "maximum_attempts_per_slot": 1, "automatic_retry": False,
            "request_order": "serial_in_frozen_seeded_plan_order", "max_output_tokens": MAX_OUTPUT_TOKENS,
            "temperature": GENERATION_TEMPERATURE,
            "prompt_package": plan["prompt_package"], "system_message": None,
            "additional_query_inputs_sent": False, "reference_solutions_sent": False, "hidden_tests_sent": False,
            "sampling_parameters": "temperature_0_7; other_parameters_gateway_defaults_no_model_side_seed",
            "local_seed_controls": "request_order_only", "request_timeout_seconds": 90,
        },
        "scope": "exploratory_collection_only", "candidate_code_executed": False,
        "upstream_code_executed": False, "sandbox_admission_claim": False,
        "checker_source_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "python_version": sys.version,
    }
    _write_exclusive(directory / "manifest.json", manifest)
    manifest_sha = sha256((directory / "manifest.json").read_bytes()).hexdigest()
    if gateway is None or aliases is None:
        return _configuration_failure(plan, directory, manifest_sha)
    return _collect(gateway, aliases, plan, panel, directory, manifest_sha)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study")
    parser.add_argument("--input-frame-version", choices=("v1", "v2.1"), default="v1")
    parser.add_argument("--live-api", action="store_true", help="Opt into hosted collection after review")
    parser.add_argument("--credentials-rotated", action="store_true", help="Confirm all exposed provider credentials were revoked or rotated")
    arguments = parser.parse_args(argv)
    try:
        study = arguments.study or (
            DEFAULT_STUDY if arguments.input_frame_version == "v1" else V2_1_DEFAULT_STUDY
        )
        result = run_study(
            study, live_api=arguments.live_api,
            credentials_rotated=arguments.credentials_rotated,
            input_frame_version=arguments.input_frame_version,
        )
    except PanelError as exc:
        print(json.dumps({"schema_version": 1, "status": "blocked", "error_code": exc.code,
                          "api_attempts": 0, "candidate_code_executed": False}, sort_keys=True))
        return 2
    except (Exception, KeyboardInterrupt, SystemExit):
        print(json.dumps({"schema_version": 1, "status": "blocked", "error_code": "UNEXPECTED_SETUP_FAILURE",
                          "api_attempts": None, "candidate_code_executed": False}, sort_keys=True))
        return 2
    public_summary = {key: value for key, value in result.items() if key not in {"slot_statuses"}}
    print(json.dumps(public_summary, sort_keys=True, allow_nan=False))
    return 0 if result["status"] in {"preview_only", "completed"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
