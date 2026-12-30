"""Study one-visible-test eligibility on verified, ordered eight-test prefixes.

Natural voting keeps all distinct source survivors, including any exact row.
Each sensitivity starts from nonempty source and wrong-target sets. Complete
row counts precede deduplication. All rates weight masks equally within a
task and contributing tasks equally within a dataset.
"""

import argparse
import json
from statistics import mean

from scripts import benchmark_controls, benchmark_extension, benchmark_order
from scripts import transfer_benchmarks, voter_swap
from scripts.swap_sensitivity import summarize


OUT = benchmark_extension.OUT.with_name("eligibility_study.json")
SCOPES = ("nonempty", "exact_observed", "exact_absent", "no_exact_2plus_disjoint",
          "both_16", "both_8_plus")
MODELS = benchmark_order.MODELS


def sign(value):
    return "positive" if value > 0 else "negative" if value < 0 else "tied"


def effect(values):
    if not values:
        return None
    result = summarize(values)
    return dict(result, sign=sign(result["macro_mean"]))


def natural_task(source, target):
    """Freeze source choices before filtering distinct wrong targets by failure positions."""
    exact = any(not any(row) for row in source["partitions"])
    complete = min(len(source["partitions"]), len(target["partitions"]))
    nonempty, disjoint = [], []
    for visible in range(source["m"]):
        voters, choices = benchmark_controls.freeze(source, visible)
        if not voters:
            continue
        targets = transfer_benchmarks.survivors(target, visible)
        if not targets:
            continue
        nonempty.append(benchmark_controls.estimate(targets, choices))
        if exact or len(voters) < 2:
            continue
        # A source failing the visible test cannot match a surviving target's pattern.
        known = {transfer_benchmarks.support(v) for v in voters}
        novel = [t for t in targets if transfer_benchmarks.support(t) not in known]
        if novel:
            disjoint.append(benchmark_controls.estimate(novel, choices))

    if nonempty:
        yield "nonempty", nonempty
        yield "exact_observed" if exact else "exact_absent", nonempty
        if complete == 16:
            yield "both_16", nonempty
        if complete >= 8:
            yield "both_8_plus", nonempty
        if disjoint:
            yield "no_exact_2plus_disjoint", disjoint


def natural(paired):
    groups = {scope: {} for scope in SCOPES}
    for key, source, target in paired:
        for scope, scores in natural_task(source, target):
            rate = mean(row["natural"] for row in scores)
            uniform = mean(row["uniform"] for row in scores)
            groups[scope][key] = dict(masks=len(scores), natural=rate, uniform=uniform,
                                      gain=rate - uniform, sign=sign(rate - uniform))
    report = {}
    for scope, details in groups.items():
        rows = details.values()
        report[scope] = dict(
            tasks=len(details), masks=sum(row["masks"] for row in rows),
            natural=mean(row["natural"] for row in rows) if details else None,
            uniform=mean(row["uniform"] for row in rows) if details else None,
            gain=effect([row["gain"] for row in rows]), details=details,
        )
    return report


def replacement(paired):
    """Hold out and replace distinct wrong behaviors within each model on shared masks."""
    details = {}
    for key, first, second in paired:
        shared = []
        scores = {model: [] for model in MODELS}
        truth = (0,) * (first["m"] - 1)
        for visible in range(first["m"]):
            panels = [transfer_benchmarks.survivors(task, visible) for task in (first, second)]
            if any(len(panel) < 3 for panel in panels):
                continue
            shared.append(visible)
            for model, panel in zip(MODELS, panels, strict=True):
                scores[model].append(voter_swap.compare(panel, truth, held=True))
        if not shared:
            continue
        task = dict(masks=len(shared), visible=shared)
        for model, rows in scores.items():
            task[model] = dict(
                member_gain=mean(r["member_correct_vote"] - r["member_wrong_vote"] for r in rows),
                held_gain=mean(r["correct_vote"] - r["wrong_vote"] for r in rows),
            )
        details[key] = task

    models = {model: {field: effect([row[model][field] for row in details.values()])
                      for field in ("member_gain", "held_gain")} for model in MODELS}
    return dict(tasks=len(details), masks=sum(row["masks"] for row in details.values()),
                models=models, details=details)


def analyze(paired):
    paired = tuple(paired)
    first, second = MODELS
    if len({key for key, _, _ in paired}) != len(paired):
        raise ValueError("duplicate question")
    if any(a["m"] != 8 or b["m"] != 8 for _, a, b in paired):
        raise ValueError("expected two eight-test prefixes")
    return dict(matched=len(paired), directions={
        f"{first}_to_{second}": natural(paired),
        f"{second}_to_{first}": natural((key, b, a) for key, a, b in paired),
    }, replacement=replacement(paired))


def run():
    first, second = MODELS
    a, b = map(benchmark_extension.load, MODELS)
    orders = benchmark_order.load()
    report = {}
    for name in ("CodeContests", "LiveCodeBench"):
        paired = transfer_benchmarks.pair(a[name], b[name], orders[first][name], orders[second][name])
        report[name] = analyze(paired)
    return report


def display(report):
    pct = benchmark_extension.percentage
    print("dataset direction scope tasks masks natural_pct uniform_pct gain_pp positive tied negative")
    for name, dataset in report.items():
        for direction, scopes in dataset["directions"].items():
            for scope, row in scopes.items():
                gain = row["gain"] or {}
                print(name, direction, scope, row["tasks"], row["masks"],
                      pct(row["natural"]), pct(row["uniform"]), pct(gain.get("macro_mean")),
                      *(gain.get(k, 0) for k in ("positive", "tied", "negative")))
    print("dataset model tasks masks member_gain_pp held_gain_pp")
    for name, dataset in report.items():
        shared = dataset["replacement"]
        for model, row in shared["models"].items():
            print(name, model, shared["tasks"], shared["masks"],
                  *(pct((row[k] or {}).get("macro_mean")) for k in ("member_gain", "held_gain")))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify the saved JSON without writing")
    args = parser.parse_args(argv)
    report = run()
    payload = (json.dumps(report, sort_keys=True, indent=2, default=str) + "\n").encode()
    if args.check:
        if not OUT.is_file() or OUT.read_bytes() != payload:
            raise SystemExit(f"Missing or stale eligibility study at {OUT}")
    else:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_bytes(payload)
    display(report)


if __name__ == "__main__":
    main()
