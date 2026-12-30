"""Paired first-party probe. Preview by default. Keep receipts under runs/."""
from collections import Counter, defaultdict
from pathlib import Path
import argparse
import json

from ucode.composed_contracts import build_composed_tasks, prompt_for
from ucode.contract_benchmark import digest, load_expression, verify, replay
from ucode.provider_registry import prompt_digest, read_jsonl

ROUTES = ("openai", "anthropic", "google", "deepseek", "moonshot_kimi")
ROOT = Path("runs/composed-paired-v1")


def prompts():
    for task in build_composed_tasks():
        if task["variant"] != "sparse":
            continue
        prose = prompt_for(task)
        examples = (
            "For integer x from -8 through 8 inclusive, infer a simple function "
            "matching all these [input, output] examples. "
            + json.dumps(task["obligations"]) + "\n" + prose.splitlines(keepends=True)[-1]
        )
        yield task, "prose", prose
        yield task, "examples", examples


def plan(providers):
    if (not providers or len(set(providers)) != len(providers)
            or not set(providers) <= set(ROUTES + ("qwen",))):
        raise ValueError("expected distinct active providers")
    # Interleave both conditions within each task, alternating order across tasks.
    pairs = list(prompts())
    return [(f"{cond}-{task['task_id']}-{p}", p, prompt)
            for i in range(0, len(pairs), 2)
            for task, cond, prompt in pairs[i:i+2][::1 if i % 4 == 0 else -1]
            for p in providers]


def landscape():
    refs = {t["task_id"]: tuple(y for x, y in t["obligations"])
            for t in build_composed_tasks() if t["variant"] == "exact"}
    groups = defaultdict(Counter)
    for t, cond, prompt in prompts():
        if cond == "examples":
            groups[prompt][refs[t["task_id"].replace("-sparse", "-exact")]] += 1
    return dict(intents=len(refs), unique_references=len(set(refs.values())),
                distinct_example_prompts=len(groups),
                ambiguous_prompts=sum(len(g) > 1 for g in groups.values()),
                ambiguous_intents=sum(g.total() for g in groups.values() if len(g) > 1),
                best_fixed_answer_correct=sum(max(g.values()) for g in groups.values()))


def summarize(root, providers=ROUTES, *, partial=False):
    jobs = plan(providers)
    tasks = {t["task_id"]: t for t in build_composed_tasks()}
    expected = {rid + ".jsonl" for rid, _, _ in jobs}
    if any(p.name not in expected for p in root.glob("*.jsonl")):
        raise ValueError("unexpected receipt")
    counters = defaultdict(Counter)
    models, results = {}, defaultdict(dict)
    for rid, p, prompt in jobs:
        cond, task_id = rid.split("-", 1)
        task_id = task_id.removesuffix("-" + p)
        path = root / (rid + ".jsonl")
        counts = counters[cond]
        if not path.exists() or path.stat().st_size == 0:
            if not partial:
                raise ValueError("missing or interrupted request")
            counts["missing"] += 1
            continue
        rows = read_jsonl(path)
        if len(rows) != 1 or (rows[0].request_id, rows[0].provider_id,
                             rows[0].prompt_sha256) != (rid, p, prompt_digest(prompt)):
            raise ValueError("receipt mismatch")
        row = rows[0]
        if models.setdefault(p, row.model_id) != row.model_id:
            raise ValueError("model ID changed within route")
        if row.status == "failed":
            counts["service_failure"] += 1
            continue
        try:
            expr = load_expression(row.response_text)
        except ValueError:
            counts["syntax_failure"] += 1
            continue
        sparse = tasks[task_id]
        full = tasks[task_id.replace("-sparse", "-exact")]
        a, b = verify(sparse, expr), verify(full, expr)
        if not replay(sparse, expr, a) or not replay(full, expr, b):
            raise ValueError("receipt replay failed")
        verdict = ("exact" if b["status"] == "proved" else
                   "sparse_only" if a["status"] == "proved" else "neither")
        counts[verdict] += 1
        results[task_id, p][cond] = verdict
    pairs = Counter(r["prose"] + "/" + r["examples"] for r in results.values() if len(r) == 2)
    return dict(landscape=landscape(), planned=len(jobs), plan_sha256=digest(jobs),
                conditions=dict(counters), paired_parseable=dict(pairs))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live-api", action="store_true")
    mode.add_argument("--replay", action="store_true")
    args = parser.parse_args()
    jobs = plan(ROUTES)
    if args.live_api:
        from ucode.cloudrouter import build_cloudrouter_gateway
        from scripts.collect_contract_panel import collect
        if ROOT.is_symlink() or not ROOT.resolve().is_relative_to(Path("runs").resolve()):
            parser.error("unsafe receipt path")
        gateway = build_cloudrouter_gateway(ROUTES, live_api=True, timeout_seconds=90)
        print(json.dumps(collect(gateway, jobs, ROOT, workers=5)), flush=True)
    elif args.replay:
        print(json.dumps(summarize(ROOT), indent=2, sort_keys=True))
    else:
        print(json.dumps(dict(landscape=landscape(), planned=len(jobs),
                              plan_sha256=digest(jobs), sent=0, cap_per_request=1024)))


if __name__ == "__main__":
    main()
