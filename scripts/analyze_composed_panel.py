"""Offline, privacy-preserving analysis of composed-panel receipt files.

The default mode requires a receipt for every slot in the fixed 240-request
plan. Use ``--partial`` to summarize an in-progress panel with absent or empty
receipt files. This module never prints receipt payloads or error messages.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
from typing import Any

from scripts.composed_panel import ROUTES, plan
from ucode.composed_contracts import build_composed_tasks
from ucode.contract_benchmark import digest, load_expression, replay, verify
from ucode.provider_registry import ProviderResponseRecord, prompt_digest


CONDITIONS = ("prose", "examples")
EXPECTED_SLOTS = 240
EXPECTED_PAIRS = 120


def _planned_jobs():
    """Return and sanity-check the complete fixed panel plan."""
    jobs = plan(ROUTES)
    if len(jobs) != EXPECTED_SLOTS:
        raise ValueError("composed panel plan must contain exactly 240 slots")
    request_ids = [request_id for request_id, _, _ in jobs]
    if len(set(request_ids)) != EXPECTED_SLOTS:
        raise ValueError("composed panel plan contains duplicate request IDs")

    counts = {(condition, route): 0 for condition in CONDITIONS for route in ROUTES}
    pair_keys = set()
    pair_conditions: dict[tuple[str, str], list[str]] = defaultdict(list)
    for request_id, route, _ in jobs:
        condition, rest = request_id.split("-", 1)
        if condition not in CONDITIONS or route not in ROUTES:
            raise ValueError("composed panel plan contains an unexpected slot")
        task_id = rest[: -(len(route) + 1)]
        if not task_id or not request_id.endswith("-" + route):
            raise ValueError("composed panel plan contains an invalid request ID")
        counts[condition, route] += 1
        pair_keys.add((task_id, route))
        pair_conditions[task_id, route].append(condition)
    if (
        len(pair_keys) != EXPECTED_PAIRS
        or any(value != 24 for value in counts.values())
        or any(sorted(value) != sorted(CONDITIONS) for value in pair_conditions.values())
    ):
        raise ValueError("composed panel plan does not cover the expected paired grid")
    if any(sum(counts[condition, route] for route in ROUTES) != 120 for condition in CONDITIONS):
        raise ValueError("composed panel plan condition totals are invalid")
    if any(sum(counts[condition, route] for condition in CONDITIONS) != 48 for route in ROUTES):
        raise ValueError("composed panel plan route totals are invalid")
    return jobs


def _slot_bucket(planned: int) -> dict[str, Any]:
    return {
        "planned": planned,
        "recorded": 0,
        "completed_responses": 0,
        "missing": 0,
        "incomplete": 0,
        "service_failure": 0,
        "syntax_failure": 0,
        "evaluation_failure": 0,
        "exact": 0,
        "sparse_only": 0,
        "neither": 0,
        "input_tokens_total": 0,
        "input_token_receipts": 0,
        "output_tokens_total": 0,
        "output_token_receipts": 0,
        "elapsed_seconds_total": 0.0,
        "elapsed_seconds_receipts": 0,
    }


def _pair_bucket(planned: int) -> dict[str, int]:
    return {
        "planned_pairs": planned,
        "fully_recorded_pairs": 0,
        "pairs_with_missing_slot": 0,
        "pairs_with_incomplete_slot": 0,
        "pairs_with_unrecorded_slot": 0,
        "paired_parseable_denominator": 0,
        "paired_evaluated_denominator": 0,
    }


def _transition_table() -> dict[str, dict[str, int]]:
    outcomes = ("exact", "sparse_only", "neither")
    return {prose: {examples: 0 for examples in outcomes} for prose in outcomes}


def _add_receipt_metrics(
    bucket: dict[str, Any], record: ProviderResponseRecord, payload: dict[str, Any]
) -> None:
    bucket["recorded"] += 1
    if record.status == "failed":
        bucket["service_failure"] += 1
    else:
        bucket["completed_responses"] += 1

    # Count only telemetry explicitly present and non-null in the receipt.
    for field, total_key, count_key in (
        ("input_tokens", "input_tokens_total", "input_token_receipts"),
        ("output_tokens", "output_tokens_total", "output_token_receipts"),
    ):
        value = payload.get(field) if field in payload else None
        if value is not None:
            bucket[total_key] += value
            bucket[count_key] += 1
    if "elapsed_seconds" in payload and payload["elapsed_seconds"] is not None:
        bucket["elapsed_seconds_total"] += float(record.elapsed_seconds)
        bucket["elapsed_seconds_receipts"] += 1


def _read_receipt(path: Path) -> tuple[ProviderResponseRecord, dict[str, Any]] | None:
    """Read exactly one valid JSON receipt without exposing its contents."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValueError("could not read a receipt file") from exc
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return None
    if len(lines) != 1:
        raise ValueError("each receipt file must contain exactly one record")
    try:
        payload = json.loads(lines[0])
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("receipt file contains invalid JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("receipt record must be a JSON object")
    try:
        record = ProviderResponseRecord(**payload)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("receipt record failed schema validation") from exc
    return record, payload


def analyze(receipts_dir: str | Path, *, partial: bool = False) -> dict[str, Any]:
    """Analyze a composed-panel directory without returning response contents.

    Missing files and zero-byte reservations are counted in partial mode. All
    present nonempty receipts must still validate against the frozen plan.
    Failed service receipts are recorded slots and contribute to service and
    telemetry totals, while completed responses are parsed and evaluated.
    """
    root = Path(receipts_dir)
    if not root.is_dir():
        raise ValueError("receipt directory does not exist")

    jobs = _planned_jobs()
    tasks = {task["task_id"]: task for task in build_composed_tasks()}
    sparse_tasks = {
        task_id: task for task_id, task in tasks.items() if task["variant"] == "sparse"
    }
    exact_tasks = {
        task_id: task for task_id, task in tasks.items() if task["variant"] == "exact"
    }

    expected: dict[str, tuple[str, str, str, str]] = {}
    pair_for_request: dict[str, tuple[str, str]] = {}
    for request_id, route, prompt in jobs:
        condition, rest = request_id.split("-", 1)
        task_id = rest[: -(len(route) + 1)]
        if task_id not in sparse_tasks or condition not in CONDITIONS:
            raise ValueError("composed panel plan references an unknown task")
        expected[request_id] = (condition, task_id, route, prompt)
        pair_for_request[request_id] = (task_id, route)

    expected_names = {request_id + ".jsonl" for request_id in expected}
    actual_names = {path.name for path in root.glob("*.jsonl")}
    if actual_names - expected_names:
        raise ValueError("receipt directory contains an unexpected JSONL file")

    totals = _slot_bucket(EXPECTED_SLOTS)
    by_condition = {
        condition: _slot_bucket(sum(1 for item in expected.values() if item[0] == condition))
        for condition in CONDITIONS
    }
    by_route = {
        route: _slot_bucket(sum(1 for item in expected.values() if item[2] == route))
        for route in ROUTES
    }
    by_condition_route = {
        condition: {
            route: _slot_bucket(sum(
                1 for item in expected.values() if item[0] == condition and item[2] == route
            ))
            for route in ROUTES
        }
        for condition in CONDITIONS
    }
    model_ids: dict[str, str] = {}
    slot_state: dict[str, dict[str, Any]] = {}

    for request_id, route, prompt in jobs:
        condition, task_id, _, _ = expected[request_id]
        path = root / (request_id + ".jsonl")
        if not path.exists():
            for bucket in (
                totals,
                by_condition[condition],
                by_route[route],
                by_condition_route[condition][route],
            ):
                bucket["missing"] += 1
            slot_state[request_id] = {"state": "missing", "parseable": False}
            continue

        receipt_pair = _read_receipt(path)
        if receipt_pair is None:
            for bucket in (
                totals,
                by_condition[condition],
                by_route[route],
                by_condition_route[condition][route],
            ):
                bucket["incomplete"] += 1
            slot_state[request_id] = {"state": "incomplete", "parseable": False}
            continue

        record, payload = receipt_pair
        if (record.request_id, record.provider_id, record.prompt_sha256) != (
            request_id, route, prompt_digest(prompt)
        ):
            raise ValueError("receipt does not match its planned slot")
        prior_model = model_ids.setdefault(route, record.model_id)
        if prior_model != record.model_id:
            raise ValueError("model ID changed within a provider route")

        buckets = (
            totals,
            by_condition[condition],
            by_route[route],
            by_condition_route[condition][route],
        )
        for bucket in buckets:
            _add_receipt_metrics(bucket, record, payload)

        parseable = False
        if record.status == "failed":
            slot_state[request_id] = {"state": "recorded", "parseable": False}
            continue
        try:
            candidate = load_expression(record.response_text)
            parseable = True
        except (ValueError, RecursionError):
            for bucket in buckets:
                bucket["syntax_failure"] += 1
            slot_state[request_id] = {"state": "recorded", "parseable": False}
            continue

        try:
            sparse = verify(sparse_tasks[task_id], candidate)
            exact_task_id = task_id.removesuffix("-sparse") + "-exact"
            exact = verify(exact_tasks[exact_task_id], candidate)
            if not replay(sparse_tasks[task_id], candidate, sparse):
                raise ValueError("sparse verification replay failed")
            if not replay(exact_tasks[exact_task_id], candidate, exact):
                raise ValueError("exact verification replay failed")
            outcome = (
                "exact" if exact["status"] == "proved" else
                "sparse_only" if sparse["status"] == "proved" else "neither"
            )
        except Exception:
            for bucket in buckets:
                bucket["evaluation_failure"] += 1
            slot_state[request_id] = {"state": "recorded", "parseable": parseable}
            continue
        for bucket in buckets:
            bucket[outcome] += 1
        slot_state[request_id] = {
            "state": "recorded", "parseable": parseable, "outcome": outcome
        }

    missing_total = totals["missing"]
    incomplete_total = totals["incomplete"]
    if not partial and (missing_total or incomplete_total):
        raise ValueError(
            "strict complete mode requires all 240 receipt slots "
            f"(missing={missing_total}, incomplete={incomplete_total})"
        )

    route_pairs = {route: _pair_bucket(24) for route in ROUTES}
    all_pairs = _pair_bucket(EXPECTED_PAIRS)
    paired_outcomes = _transition_table()
    paired_outcomes_by_route = {route: _transition_table() for route in ROUTES}
    pair_states: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
    for request_id, (task_id, route) in pair_for_request.items():
        condition = expected[request_id][0]
        pair_states[task_id, route][condition] = slot_state[request_id]
    for (_, route), state_by_condition in pair_states.items():
        if set(state_by_condition) != set(CONDITIONS):
            raise ValueError("composed panel plan contains an incomplete paired cell")
        values = [state_by_condition[condition] for condition in CONDITIONS]
        for bucket in (all_pairs, route_pairs[route]):
            if all(value["state"] == "recorded" for value in values):
                bucket["fully_recorded_pairs"] += 1
            if any(value["state"] == "missing" for value in values):
                bucket["pairs_with_missing_slot"] += 1
            if any(value["state"] == "incomplete" for value in values):
                bucket["pairs_with_incomplete_slot"] += 1
            if any(value["state"] != "recorded" for value in values):
                bucket["pairs_with_unrecorded_slot"] += 1
            if all(value["parseable"] for value in values):
                bucket["paired_parseable_denominator"] += 1
        if all(value["parseable"] for value in values):
            outcomes_by_condition = [state_by_condition[c].get("outcome") for c in CONDITIONS]
            if all(outcome in ("exact", "sparse_only", "neither") for outcome in outcomes_by_condition):
                prose_outcome, examples_outcome = outcomes_by_condition
                for bucket in (all_pairs, route_pairs[route]):
                    bucket["paired_evaluated_denominator"] += 1
                paired_outcomes[prose_outcome][examples_outcome] += 1
                paired_outcomes_by_route[route][prose_outcome][examples_outcome] += 1

    return {
        "mode": "partial" if partial else "strict_complete",
        "planned_slots": EXPECTED_SLOTS,
        "plan_sha256": digest(jobs),
        "slots": totals,
        "by_condition": by_condition,
        "by_route": by_route,
        "by_condition_route": by_condition_route,
        "pairs": all_pairs,
        "pairs_by_route": route_pairs,
        "paired_outcomes_axes": {
            "rows": "prose",
            "columns": "examples",
        },
        "paired_outcomes": paired_outcomes,
        "paired_outcomes_by_route": paired_outcomes_by_route,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipts", type=Path, default=Path("runs/composed-paired-v1"))
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--partial", action="store_true", help="allow missing and empty receipt slots"
    )
    modes.add_argument(
        "--strict", action="store_true", help="require all 240 receipt slots (default)"
    )
    args = parser.parse_args()
    try:
        summary = analyze(args.receipts, partial=args.partial)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(summary, indent=2, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
