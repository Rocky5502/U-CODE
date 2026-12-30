"""Collect a fixed first-party pilot panel. Preview by default, no automatic retries."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path

from ucode.cloudrouter import build_cloudrouter_gateway, cloudrouter_provider_ids
from ucode.contract_benchmark import build_tasks, prompt_for
from ucode.provider_clients import ProviderAPIError
from ucode.provider_registry import ProviderResponseRecord, prompt_digest, read_jsonl


def assignments(providers, samples):
    return [
        (f"{task['task_id']}-r{rep:02d}-{provider}", provider, prompt_for(task))
        for rep in range(1, samples + 1)
        for task in build_tasks() if task["variant"] == "exact"
        for provider in providers
    ]


def collect(gateway, jobs, directory, workers=3):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    pending, existing = [], 0
    for rid, provider, prompt in jobs:
        path = directory / (rid + ".jsonl")
        if not path.exists():
            pending.append((rid, provider, prompt, path))
            continue
        rows = read_jsonl(path)
        if len(rows) != 1 or (
            rows[0].request_id, rows[0].provider_id, rows[0].prompt_sha256, rows[0].model_id
        ) != (rid, provider, prompt_digest(prompt), gateway.model_ids[provider]):
            raise ValueError("incomplete or conflicting receipt, inspect locally before resuming")
        existing += 1

    def submit(job):
        rid, provider, prompt, path = job
        # An interrupted attempt leaves an empty reservation, never a silent retry.
        with path.open("x", encoding="utf-8") as handle:
            path.chmod(0o600)
            try:
                row = gateway.complete(provider, prompt, request_id=rid, max_output_tokens=1024)
            except ProviderAPIError as exc:
                row = ProviderResponseRecord(
                    rid, provider, gateway.model_ids[provider], prompt_digest(prompt), "", "error",
                    status="failed", error_category=str(exc), elapsed_seconds=exc.elapsed_seconds,
                    input_tokens=exc.input_tokens, output_tokens=exc.output_tokens,
                )
            handle.write(json.dumps(row.to_json(), sort_keys=True, allow_nan=False) + "\n")
            return row.status
    counts = Counter()
    consecutive_failures = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for start in range(0, len(pending), workers):
            batch = pending[start:start + workers]
            for result in pool.map(submit, batch):
                counts[result] += 1
                consecutive_failures = consecutive_failures + 1 if result == "failed" else 0
            if sum(counts.values()) % 24 == 0:
                print(json.dumps(counts), flush=True)
            if consecutive_failures >= 6:
                break
    return {"planned": len(jobs), "previously_recorded": existing, "new": dict(counts)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--providers", nargs="+", required=True, choices=cloudrouter_provider_ids())
    parser.add_argument("--samples", type=int, choices=(1, 2, 3), default=1)
    parser.add_argument("--first-prompt", action="store_true")
    parser.add_argument("--live-api", action="store_true")
    parser.add_argument("--directory", type=Path, default=Path("runs/contract-pilot"))
    args = parser.parse_args()
    if len(set(args.providers)) != len(args.providers):
        parser.error("duplicate provider")
    jobs = assignments(args.providers, args.samples)
    if args.first_prompt:
        jobs = jobs[:len(args.providers)]
    if not args.live_api:
        print(json.dumps({"planned": len(jobs), "sent": 0, "output_token_cap_per_call": 1024}))
        return 0
    if not args.directory.resolve().is_relative_to(Path("runs").resolve()):
        parser.error("keep private responses under runs/")
    gateway = build_cloudrouter_gateway(args.providers, live_api=True, timeout_seconds=90)
    print(datetime.now(timezone.utc).isoformat(), flush=True)
    result = collect(gateway, jobs, args.directory)
    print(json.dumps(result))
    return 2 if result["new"].get("failed") else 0


if __name__ == "__main__":
    raise SystemExit(main())
