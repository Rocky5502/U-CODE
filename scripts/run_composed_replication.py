#!/usr/bin/env python3
"""Collect two balanced, no-retry replications of the composed prompt panel.

Preview is the default. Live calls require ``--live-api`` and use only the
five configured CloudRouter routes. Response receipts remain under ignored
``runs/`` paths.
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
from pathlib import Path
import random
import sys

_ROOT = Path(__file__).resolve().parents[1]
for _path in (_ROOT, _ROOT / "src"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from scripts.composed_panel import ROUTES, prompts
from ucode.contract_benchmark import digest
from ucode.provider_clients import ProviderAPIError
from ucode.provider_registry import ProviderResponseRecord, prompt_digest, read_jsonl


DEFAULT_ROOT = _ROOT / "runs" / "composed-replications"
ORIGINAL_ROOT = _ROOT / "runs" / "composed-paired-v1"


def replication_plan(replicate: int, *, seed: int | None = None, routes=ROUTES):
    """Create one paired draw per task/condition/route with balanced order.

    Twelve of the 24 task cases receive the prose prompt first and twelve
    receive the examples prompt first. The assignment is shuffled from a
    recorded seed. Every task/route still receives both prompt packages.
    """
    if type(replicate) is not int or replicate not in (2, 3):
        raise ValueError("replicate must be 2 or 3")
    routes = tuple(routes)
    if not routes or len(set(routes)) != len(routes) or not set(routes) <= set(ROUTES):
        raise ValueError("routes must be a nonempty subset of the configured panel")
    chosen_seed = 202710 + replicate if seed is None else seed
    if type(chosen_seed) is not int:
        raise ValueError("seed must be an integer")

    prompts_by_task = {}
    for task, condition, prompt in prompts():
        prompts_by_task.setdefault(task["task_id"], {})[condition] = prompt
    task_ids = tuple(sorted(prompts_by_task))
    if len(task_ids) != 24 or any(
        set(prompts_by_task[task_id]) != {"prose", "examples"}
        for task_id in task_ids
    ):
        raise ValueError("expected 24 tasks with both prompt packages")

    shuffled = list(task_ids)
    random.Random(chosen_seed).shuffle(shuffled)
    prose_first = set(shuffled[: len(shuffled) // 2])
    jobs = []
    for task_id in task_ids:
        condition_order = (
            ("prose", "examples")
            if task_id in prose_first
            else ("examples", "prose")
        )
        for route in routes:
            for condition in condition_order:
                request_id = f"rep{replicate:02d}-{condition}-{task_id}-{route}"
                jobs.append((request_id, route, prompts_by_task[task_id][condition]))
    if len(jobs) != 24 * 2 * len(routes):
        raise AssertionError("replication plan has an unexpected number of slots")
    metadata = {
        "replicate": replicate,
        "seed": chosen_seed,
        "task_count": len(task_ids),
        "routes": routes,
        "slots": len(jobs),
        "prose_first_tasks": sorted(prose_first),
        "examples_first_tasks": sorted(set(task_ids) - prose_first),
        "plan_sha256": digest(jobs),
    }
    return jobs, metadata


def collect_replication(gateway, jobs, directory: Path, *, workers: int = 5):
    """Send one request per planned slot and persist success or failure once."""
    if type(workers) is not int or not 1 <= workers <= 10:
        raise ValueError("workers must be from 1 through 10")
    if directory.is_symlink() or not directory.resolve().is_relative_to(DEFAULT_ROOT.resolve()):
        raise ValueError("receipt directory must remain under runs/composed-replications")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    targets = [(rid, route, prompt, directory / f"{rid}.jsonl")
               for rid, route, prompt in jobs]
    if any(path.exists() for _, _, _, path in targets):
        raise ValueError("replication contains an existing or interrupted receipt path")

    def submit(job):
        rid, route, prompt, path = job
        with path.open("x", encoding="utf-8") as handle:
            path.chmod(0o600)
            try:
                record = gateway.complete(
                    route,
                    prompt,
                    request_id=rid,
                    max_output_tokens=1024,
                )
            except (ProviderAPIError, ValueError) as error:
                record = ProviderResponseRecord(
                    request_id=rid,
                    provider_id=route,
                    model_id=gateway.model_ids[route],
                    prompt_sha256=prompt_digest(prompt),
                    response_text="",
                    finish_reason="error",
                    status="failed",
                    error_category=(str(error) if isinstance(error, ProviderAPIError)
                                    else "provider request failed"),
                    elapsed_seconds=getattr(error, "elapsed_seconds", 0.0),
                    input_tokens=getattr(error, "input_tokens", None),
                    output_tokens=getattr(error, "output_tokens", None),
                )
            handle.write(json.dumps(record.to_json(), sort_keys=True,
                                    allow_nan=False) + "\n")
            return record.status

    counts = Counter()
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(submit, job) for job in targets]
        for completed, future in enumerate(as_completed(futures), start=1):
            counts[future.result()] += 1
            if completed % 24 == 0 or completed == len(futures):
                print(json.dumps({"completed_slots": completed,
                                  "statuses": dict(counts)}, sort_keys=True),
                      flush=True)
    return {"planned": len(jobs), "recorded": sum(counts.values()),
            "statuses": dict(counts)}


def model_ids_match_original_panel(gateway) -> bool:
    """Require the repeated panel to use the same configured route aliases."""
    observed = {}
    for path in ORIGINAL_ROOT.glob("*.jsonl"):
        if path.stat().st_size == 0:
            continue
        for record in read_jsonl(path):
            if record.provider_id in observed and observed[record.provider_id] != record.model_id:
                return False
            observed[record.provider_id] = record.model_id
    return (
        set(observed) == set(ROUTES)
        and all(gateway.model_ids[route] == observed[route] for route in ROUTES)
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replicate", type=int, choices=(2, 3), required=True)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--live-api", action="store_true")
    args = parser.parse_args(argv)
    jobs, metadata = replication_plan(args.replicate, seed=args.seed)
    directory = args.directory or (DEFAULT_ROOT / f"rep{args.replicate:02d}")
    if not args.live_api:
        print(json.dumps({**metadata, "sent": 0,
                          "directory": str(directory)}, sort_keys=True))
        return 0

    from ucode.cloudrouter import build_cloudrouter_gateway
    try:
        gateway = build_cloudrouter_gateway(
            ROUTES, live_api=True, timeout_seconds=90
        )
    except (ValueError, OSError) as error:
        parser.error(f"CloudRouter configuration is not ready: {error}")
    if not model_ids_match_original_panel(gateway):
        parser.error("configured model aliases differ from the original panel")
    if directory.is_symlink() or not directory.resolve().is_relative_to(DEFAULT_ROOT.resolve()):
        parser.error("receipt directory must remain under runs/composed-replications")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    manifest_path = directory / "replication-manifest.json"
    if manifest_path.exists():
        parser.error("replication manifest already exists")
    manifest = {
        **metadata,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "request_policy": "one attempt per slot, no automatic retries",
        "model_aliases_match_original_panel": True,
    }
    with manifest_path.open("x", encoding="utf-8") as handle:
        manifest_path.chmod(0o600)
        handle.write(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    result = collect_replication(gateway, jobs, directory, workers=args.workers)
    manifest["finished_utc"] = datetime.now(timezone.utc).isoformat()
    manifest["recorded_slots"] = result["recorded"]
    manifest["response_statuses"] = result["statuses"]
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n",
                             encoding="utf-8")
    print(json.dumps({**metadata, **result}, sort_keys=True))
    return 0 if result["recorded"] == result["planned"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
