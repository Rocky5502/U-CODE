"""Compare maximum Gini with any disagreement on shared one-answer masks.

Run python3 -B -m scripts.ranking_control [--check] from the project root.
"""
import argparse
from collections import Counter
import json
from statistics import mean

from scripts import common_support, model_sweep
from scripts.position_study import maximum, pct
from scripts.swap_sensitivity import summarize


OUT = common_support.OUT.with_name("ranking_control.json")
ARMS = ("observed", "removed", "inserted")
TIES = ("uniform", "earliest", "latest")


def choices(voters, free):
    """Select on equality alone. The Gini denominator is fixed within a vote."""
    scores = {}
    for j in free:
        counts = Counter(row[j] for row in voters)
        scores[j] = len(voters) ** 2 - sum(n * n for n in counts.values())
    split = tuple(j for j, score in scores.items() if score > 0)
    return {"gini": maximum(scores), "any_disagreement": split or tuple(scores)}


def score(positions, reward):
    """Apply the same tie rules even if every position has zero disagreement."""
    return dict(uniform=mean(reward[j] for j in positions),
                earliest=reward[min(positions)], latest=reward[max(positions)])


def frame(panels, visible):
    """Average each source's choices over the other models' fixed wrong targets."""
    shared = common_support.frame(panels, visible)
    if shared is None:
        return None
    width = next(iter(panels.values()))["m"]
    zero = (0,) * width
    free = tuple(j for j in range(width) if j != visible)
    scores = {}
    for source, panel in panels.items():
        observed = {tuple(row) for row in panel["partitions"] if row[visible] == 0}
        wrong = observed - {zero}
        voters = dict(observed=observed, removed=wrong, inserted=wrong | {zero})
        reward = {j: mean(target["reward"][j] for name, target in shared.items()
                          if name != source) for j in free}
        for arm, rows in voters.items():
            for policy, positions in choices(rows, free).items():
                scores.setdefault((arm, policy), []).append(score(positions, reward))

    rates = {(arm, policy, tie): mean(row[tie] for row in rows)
             for (arm, policy), rows in scores.items() for tie in TIES}
    for arm in ARMS:
        if rates[arm, "gini", "uniform"] != mean(row[arm] for row in shared.values()):
            raise ArithmeticError("uniform Gini differs from common support")
    return rates


def paired(frames, arm, tie):
    gini = mean(row[arm, "gini", tie] for row in frames)
    any_disagreement = mean(row[arm, "any_disagreement", tie] for row in frames)
    return dict(gini=gini, any_disagreement=any_disagreement, gain=gini - any_disagreement)


def comparison(rows):
    """Count signs and delete one entire problem, after matching within problems."""
    if not rows:
        return dict(gini=None, any_disagreement=None, gain=None,
                    positive=0, tied=0, negative=0, deletion=None)
    effects = summarize([row["gain"] for row in rows])
    return dict(gini=mean(row["gini"] for row in rows),
                any_disagreement=mean(row["any_disagreement"] for row in rows),
                gain=effects["macro_mean"], positive=effects["positive"],
                tied=effects["tied"], negative=effects["negative"],
                deletion=effects["leave_one_task_out_mean"])


def analyze(aligned):
    details = {}
    for key, panels in aligned.items():
        widths = {panel["m"] for panel in panels.values()}
        if len(widths) != 1 or len(panels) < 2:
            raise ValueError("need aligned positions and at least two models")
        frames = {i: row for i in range(widths.pop())
                  if (row := frame(panels, i)) is not None}
        if frames:
            results = {arm: {tie: paired(frames.values(), arm, tie) for tie in TIES}
                       for arm in ARMS}
            details[key] = dict(visible=list(frames), results=results)
    results = {arm: {tie: comparison([task["results"][arm][tie] for task in details.values()])
                     for tie in TIES} for arm in ARMS}
    return dict(aligned=len(aligned), tasks=len(details),
                masks=sum(len(task["visible"]) for task in details.values()),
                results=results, details=details)


def run():
    grouped = {}
    for dataset, source, target, pairs in model_sweep.sets():
        row = grouped.setdefault(dataset, {}).setdefault(source, {})
        if target in row:
            raise ValueError("duplicate direction")
        row[target] = pairs
    if set(grouped) != set(model_sweep.src.SIZES):
        raise ValueError("expected both datasets")
    datasets = {}
    for name, directions in grouped.items():
        if set(directions) != set(model_sweep.MODELS):
            raise ValueError("expected all five models")
        datasets[name] = analyze(common_support.intersection(directions))
    method = dict(
        support="One visible answer per mask. Each model must have a wrong survivor. "
                "The visible indices in details are zero-based.",
        voters="Distinct surviving source rows as observed, with the exact row removed, "
               "or with it inserted once into the wrong rows.",
        selection="Gini maximizes disagreement. Any disagreement keeps every positive split. "
                  "Both use all hidden positions if unanimous, then average uniformly "
                  "or choose the earliest or latest remaining index.",
        scoring="Average detection among distinct wrong target rows across 20 ordered "
                "pairs of different models, then masks within each problem, then problems.",
        gain="Gini minus any disagreement in fractions of one. Signs count problems. "
             "Deletion bounds omit one problem at a time and require at least two.")
    return dict(visible=1, method=method, datasets=datasets)


def write(report, check=False):
    data = (json.dumps(report, sort_keys=True, indent=2, default=str) + "\n").encode()
    if check:
        if not OUT.is_file() or OUT.read_bytes() != data:
            raise ValueError(f"missing or different report {OUT.name}")
    else:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_bytes(data)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify the report byte for byte")
    args = parser.parse_args(argv)
    try:
        report = run()
        write(report, args.check)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    for name, data in report["datasets"].items():
        print(name, data["tasks"], "tasks,", data["masks"], "masks")
        print("arm tie gini_pct any_disagreement_pct gain_pp positive tied negative min_pp max_pp")
        for arm, results in data["results"].items():
            for tie, row in results.items():
                bounds = row["deletion"] or {}
                print(arm, tie, pct(row["gini"]), pct(row["any_disagreement"]), pct(row["gain"]),
                      row["positive"], row["tied"], row["negative"],
                      pct(bounds.get("min")), pct(bounds.get("max")))
    print("Verified" if args.check else "Wrote", OUT.name)


if __name__ == "__main__":
    main()
