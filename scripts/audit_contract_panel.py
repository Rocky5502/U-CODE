"""Summarize a complete single-draw panel, retaining unsuccessful assignments."""
import argparse
from collections import Counter, defaultdict
from itertools import combinations
import json
from math import comb
from pathlib import Path

from ucode.contract_benchmark import DOMAIN, FAMILIES, build_tasks, prompt_for, score_panel
from ucode.provider_registry import GATEWAY_PROVIDER_SPECS, prompt_digest, read_jsonl


HISTORICAL_GLM_PROVIDER_IDS = (
    "openai",
    "anthropic",
    "google",
    "deepseek",
    "moonshot_kimi",
    "glm",
)
HISTORICAL_GLM_REPLICATES = 1


def _validate_single_model_per_provider(records):
    models = {}
    for record in records:
        previous = models.setdefault(record.provider_id, record.model_id)
        if previous != record.model_id:
            raise ValueError("use a single model per provider for one panel")


def _validate_panel_grid(records, provider_ids, replicates):
    tasks = build_tasks()
    prompts = {
        prompt_digest(prompt_for(task))
        for task in tasks
        if task["variant"] == "exact"
    }
    expected = {(provider_id, prompt) for provider_id in provider_ids for prompt in prompts}
    observed = Counter((record.provider_id, record.prompt_sha256) for record in records)
    missing = sum(max(0, replicates - observed[pair]) for pair in expected)
    extra = sum(max(0, observed[pair] - replicates) for pair in expected)
    unexpected = sum(count for pair, count in observed.items() if pair not in expected)
    if missing or extra or unexpected:
        if replicates == 1:
            raise ValueError("expected one attempt per prompt per provider")
        raise ValueError(
            f"expected {replicates} attempts per prompt per provider for the selected roster"
        )


def mask_counts(outputs, truth, size=3):
    """Enumerate all masks, then cross-check the count by the hypergeometric identity."""
    if not 0 < size <= len(truth) or len(outputs) != len(truth):
        raise ValueError("incompatible domains or mask size")
    correct = [a == b for a, b in zip(outputs, truth)]
    passing = sum(all(mask) for mask in combinations(correct, size))
    if passing != comb(sum(correct), size):
        raise AssertionError("mask enumeration disagrees with exact count")
    return passing, correct.count(False)


def audit_panel(records, *, historical_glm=False):
    if not isinstance(historical_glm, bool):
        raise ValueError("historical_glm must be bool")
    tasks = build_tasks()
    provider_ids = (
        HISTORICAL_GLM_PROVIDER_IDS
        if historical_glm
        else tuple(spec.provider_id for spec in GATEWAY_PROVIDER_SPECS)
    )
    replicates = HISTORICAL_GLM_REPLICATES if historical_glm else 1
    _validate_single_model_per_provider(records)
    _validate_panel_grid(records, provider_ids, replicates)
    checks, labels, _ = score_panel(tasks, records)
    by_task = {t["task_id"]: t for t in tasks}
    totals = defaultdict(Counter)
    models = {}
    mismatches = []
    by_mask = Counter()
    for r in records:
        pid = r.provider_id
        models[pid] = r.model_id
        row = totals[pid]
        row["assigned"] += 1
        row["model_echo_matches"] += int(r.reported_model == r.model_id)
        for k in ("input_tokens", "output_tokens"):
            v = getattr(r, k)
            if v is None:
                row["unknown_" + k] += 1
            else:
                row["observed_" + k] += v
    for check, label in zip(checks, labels, strict=True):
        task = by_task[check["task_id"]]
        row = totals[check["provider_id"]]
        if task["variant"] == "sparse":
            row["sparse_proved"] += int(check["status"] == "proved")
            row["sparse_wrong"] += int(check["status"] == "proved" and not label["is_correct"])
            continue
        row[check["status"]] += 1
        if "receipt" not in check:
            continue
        truth = [FAMILIES[task["group_id"]][2](x, task["parameter"]) for x in DOMAIN]
        values = check["receipt"]["outputs"]
        passing, errors = mask_counts(values, truth)
        if (errors == 0) != (check["status"] == "proved"):
            raise ValueError("full contract disagrees with reference")
        if errors:
            mismatches.append({"family":task["group_id"], "errors":errors, "passing_masks":passing})
            by_mask.update(mask for mask in combinations(range(len(DOMAIN)), 3)
                           if all(truth[x] == values[x] for x in mask))
    mask_count = comb(len(DOMAIN), 3)
    histogram = Counter(by_mask.values())
    histogram[0] += mask_count - len(by_mask)
    return {
        "role": "exploratory, first-party finite-domain diagnostic",
        "models": models, "by_provider": dict(totals), "total": dict(sum(totals.values(), Counter())),
        "by_wrong_candidate": mismatches, "masks_per_candidate": mask_count,
        "masks_by_wrong_release_count": dict(histogram),
        "mean_wrong_releases_per_uniform_mask": sum(by_mask.values()) / mask_count,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipts", type=Path, nargs="+", required=True)
    parser.add_argument(
        "--historical-glm",
        action="store_true",
        help="replay the historical six-provider roster with GLM",
    )
    args = parser.parse_args()
    report = audit_panel(
        [r for p in args.receipts for r in read_jsonl(p)],
        historical_glm=args.historical_glm,
    )
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
