"""Audit original Gini selection on matched eight-test prefixes, one visible test at a time.

Source coverage is conditional on at least one distinct wrong target passing the
visible test. All-input ties include singletons, but exclude empty committees.
Both empty-committee policies keep every such target mask in the denominator.
"""

import argparse
from fractions import Fraction
import json
from statistics import mean

from scripts import benchmark_controls, benchmark_extension, benchmark_order, transfer_benchmarks


OUT = benchmark_extension.OUT.with_name("coverage_audit.json")
TESTS = 8
GROUPS = (
    "matched", "no_wrong_target", "wrong_target", "empty_source", "one_source",
    "multiple_sources", "all_tied", "multiple_sources_all_tied", "informative",
)
POLICIES = ("uniform_fallback", "abstain", "informative")


def rates(rows):
    """Average equally over masks within a task, then over contributing tasks."""
    if not rows:
        return dict(gini=None, uniform=None, gain=None)
    gini = mean(row["gini"] for row in rows)
    uniform = mean(row["uniform"] for row in rows)
    return dict(gini=gini, uniform=uniform, gain=gini - uniform)


def analyze_task(source, target):
    if source["m"] != TESTS or target["m"] != TESTS:
        raise ValueError("expected two eight-test prefixes")
    coverage = {name: dict(masks=0, target_occurrences=0) for name in GROUPS}
    scores = {name: [] for name in POLICIES}

    def count(group, size):
        coverage[group]["masks"] += 1
        coverage[group]["target_occurrences"] += size

    for visible in range(TESTS):
        # Freeze the original votes, including any exact behavior, before scoring.
        voters, choices = benchmark_controls.freeze(source, visible)
        targets = transfer_benchmarks.survivors(target, visible)
        size = len(targets)
        count("matched", size)
        if not targets:
            count("no_wrong_target", 0)
            continue

        count("wrong_target", size)
        # Both helpers drop the visible column, so fallback spans all seven remaining inputs.
        estimate = benchmark_controls.estimate(targets, choices or range(TESTS - 1))
        result = dict(gini=estimate["natural"], uniform=estimate["uniform"])
        scores["uniform_fallback"].append(result)
        if not voters:
            count("empty_source", size)
            scores["abstain"].append(dict(gini=Fraction(), uniform=Fraction()))
            continue

        count("one_source" if len(voters) == 1 else "multiple_sources", size)
        scores["abstain"].append(result)
        if len(choices) == TESTS - 1:
            count("all_tied", size)
            if len(voters) > 1:
                count("multiple_sources_all_tied", size)
        else:
            count("informative", size)
            scores["informative"].append(result)

    return dict(coverage=coverage, comparisons={name: rates(rows) for name, rows in scores.items()})


def analyze(paired):
    details = {key: analyze_task(source, target) for key, source, target in paired}
    coverage = {}
    for name in GROUPS:
        counts = [task["coverage"][name] for task in details.values()]
        coverage[name] = dict(
            tasks=sum(row["masks"] > 0 for row in counts),
            masks=sum(row["masks"] for row in counts),
            target_occurrences=sum(row["target_occurrences"] for row in counts),
        )

    comparisons = {}
    for policy in POLICIES:
        rows = [task["comparisons"][policy] for task in details.values()]
        group = coverage["informative" if policy == "informative" else "wrong_target"]
        answers = group["masks"]
        if policy == "abstain":
            answers -= coverage["empty_source"]["masks"]
        comparisons[policy] = dict(
            **group, answers_per_arm=answers, **rates([row for row in rows if row["gini"] is not None])
        )
    return dict(coverage=coverage, comparisons=comparisons, details=details)


def run():
    seed, deepseek = (benchmark_extension.load(model) for model in benchmark_order.MODELS)
    orders = benchmark_order.load()
    report = {}
    for name in ("CodeContests", "LiveCodeBench"):
        paired = transfer_benchmarks.pair(
            seed[name], deepseek[name], orders["Seed"][name], orders["DeepSeek"][name]
        )
        report[name] = dict(matched=len(paired), directions={
            "Seed_to_DeepSeek": analyze(paired),
            "DeepSeek_to_Seed": analyze((key, b, a) for key, a, b in paired),
        })
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify the saved JSON without writing")
    args = parser.parse_args(argv)
    report = run()
    payload = (json.dumps(report, sort_keys=True, indent=2, default=str) + "\n").encode()
    if args.check:
        if not OUT.is_file() or OUT.read_bytes() != payload:
            raise SystemExit(f"Missing or stale coverage audit at {OUT}")
    else:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_bytes(payload)

    print("dataset direction policy tasks masks target_occurrences answers_per_arm gini_pct uniform_pct gain_pp")
    for dataset, benchmark in report.items():
        for direction, result in benchmark["directions"].items():
            for policy, row in result["comparisons"].items():
                print(dataset, direction, policy, row["tasks"], row["masks"],
                      row["target_occurrences"], row["answers_per_arm"],
                      *(benchmark_extension.percentage(row[k]) for k in ("gini", "uniform", "gain")))


if __name__ == "__main__":
    main()
