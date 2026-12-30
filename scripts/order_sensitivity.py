"""Replay one-visible Gini ties, whole-problem exclusions and exact votes offline.

Run python3 -B -m scripts.order_sensitivity [--check] from the project root.
First and last use recorded test indices among Gini maximizers, including
zero-disagreement ties. The prefixes carry no execution timestamps. Uniform
ties integrate the query draw exactly. The uniform baseline uses all hidden
positions. Rates and gains are fractions of one unless marked pct or pp.
"""
import argparse
from collections import Counter, defaultdict
import csv
from fractions import Fraction as F
import io
from itertools import permutations
import json
from statistics import mean
from time import perf_counter

from scripts import common_support, model_sweep, position_study as position


OUT = position.OUT.with_name("order_sensitivity.json")
MODELS = model_sweep.MODELS
TIES = ("first", "uniform", "last")
VOTES = ("observed", "removed", "inserted")
BASELINES = ("position", "uniform")


def screen(source, target):
    """A known empty list is clear. An unknown field excludes the whole pair."""
    flags = [(panel.get("exposure") or {}).get(field)
             for panel in (source, target) for field in ("prompt", "question")]
    if None in flags:
        return "unknown"
    return "flagged" if any(flags) else "clear"


def fit(rewards):
    """Fit the position_study ceiling for this target on exactly these masks.

    Each problem splits one unit across its masks. Fit before taking problem
    means, averaging tied optimal actions also for the per-problem signs.
    """
    totals = defaultdict(Counter)
    for masks in rewards.values():
        for visible, hits in masks.items():
            for j, value in hits.items():
                totals[visible][j] += value / len(masks)
    actions = {v: position.maximum(col) for v, col in totals.items()}
    result = {}
    for q, masks in rewards.items():
        result[q] = dict(
            uniform=mean(mean(hits.values()) for hits in masks.values()),
            position=mean(mean(hits[j] for j in actions[v]) for v, hits in masks.items()))
    if sum(r["position"] for r in result.values()) != sum(max(t.values()) for t in totals.values()):
        raise ArithmeticError("position ceiling mismatch")
    return result


def signs(values):
    return dict(positive=sum(x > 0 for x in values), tied=values.count(0),
                negative=sum(x < 0 for x in values))


def contrast(name, scores, reference):
    """Compare rates on the same problems, with signs before rounding."""
    if scores.keys() != reference.keys():
        raise ValueError("different problems in paired comparison")
    changes = [value - reference[q] for q, value in scores.items()]
    gain = mean(changes) if changes else None
    sign = None if gain is None else "positive" if gain > 0 else "negative" if gain < 0 else "tied"
    result = {"gini_minus_" + name: gain, name + "_sign": sign}
    result.update({name + "_" + k: n for k, n in signs(changes).items()})
    return result


def evaluate(rewards, votes, fitted, rule="uniform"):
    """Score source choices on fixed wrong targets, then pair within problem."""
    rates, ties = {}, {}
    for q, masks in rewards.items():
        scores = []
        tied = 0
        for v, hits in masks.items():
            choices = votes[q][v]
            tied += len(choices) > 1
            if rule == "first":
                scores.append(hits[min(choices)])
            elif rule == "last":
                scores.append(hits[max(choices)])
            elif rule == "uniform":
                scores.append(mean(hits[j] for j in choices))
            else:
                raise ValueError("unknown tie rule")
        rates[q] = mean(scores)
        ties[q] = tied
    result = dict(tasks=len(rates), masks=sum(map(len, rewards.values())),
                  tied_tasks=sum(n > 0 for n in ties.values()), tied_masks=sum(ties.values()),
                  tie_rate=mean(F(n, len(rewards[q])) for q, n in ties.items()) if rates else None,
                  gini=mean(rates.values()) if rates else None)
    for name in BASELINES:
        baseline = {q: row[name] for q, row in fitted.items()}
        result[name] = mean(baseline.values()) if baseline else None
        result.update(contrast(name, rates, baseline))
    return result, rates


def analysis(pairs):
    """Keep every observed mask intact, even when all source votes agree."""
    rewards, votes, status = {}, {}, {}
    for q, source, target in pairs:
        if q in status:
            raise ValueError("duplicate question")
        status[q] = screen(source, target)
        for visible, policies, hits in position.masks(source, target, 1):
            rewards.setdefault(q, {})[visible] = hits
            votes.setdefault(q, {})[visible] = policies["gini"]

    fitted = fit(rewards)
    results, scores = {}, {}
    for rule in TIES:
        results[rule], scores[rule] = evaluate(rewards, votes, fitted, rule)
    for rule in ("first", "last"):
        results[rule].update(contrast("uniform_ties", scores[rule], scores["uniform"]))
    kept = {q: masks for q, masks in rewards.items() if status[q] == "clear"}
    results["screened"], _ = evaluate(kept, votes, fit(kept))
    matched = Counter(status.values())
    eligible = Counter(status[q] for q in rewards)
    counts = dict(matched=len(status), flagged_matched=matched["flagged"],
                  unknown_matched=matched["unknown"], flagged_tasks=eligible["flagged"],
                  unknown_tasks=eligible["unknown"])
    return dict(**counts, results=results), set(rewards), set(kept)


def shared(aligned):
    """Fix all five target panels and masks before intervening on source votes."""
    rewards = {model: {} for model in MODELS}
    votes = {model: {arm: {} for arm in VOTES} for model in MODELS}
    for q, panels in aligned.items():
        if set(panels) != set(MODELS):
            raise ValueError("expected all five models")
        width = panels[MODELS[0]]["m"]
        variants = {}
        for name, panel in panels.items():
            if panel["m"] != width:
                raise ValueError("inconsistent positions")
            wrong = [row for row in panel["partitions"] if any(row)]
            variants[name] = dict(observed=panel, removed=dict(m=width, partitions=wrong),
                                  inserted=dict(m=width, partitions=wrong + [[0] * width]))
        for i in range(width):
            frame = common_support.frame(panels, i)
            if frame is None:
                continue
            for name, item in frame.items():
                rewards[name].setdefault(q, {})[i] = item["reward"]
                for arm, panel in variants[name].items():
                    choices = position.choices(panel, (i,))["gini"]
                    votes[name][arm].setdefault(q, {})[i] = choices

    fitted = {name: fit(tasks) for name, tasks in rewards.items()}
    directions = {}
    for source, target in permutations(MODELS, 2):
        results, scores = {}, {}
        for arm in VOTES:
            results["shared_" + arm], scores[arm] = evaluate(
                rewards[target], votes[source][arm], fitted[target])
        for left, right in (("observed", "removed"), ("inserted", "removed"),
                            ("inserted", "observed")):
            results["shared_" + left].update(contrast("shared_" + right, scores[left], scores[right]))
        directions[source, target] = results
    tasks = rewards[MODELS[0]]
    counts = dict(aligned=len(aligned), tasks=len(tasks), masks=sum(map(len, tasks.values())))
    return counts, directions


def summary(directions):
    """Count direction signs separately from paired problem signs."""
    groups = defaultdict(list)
    for direction in directions:
        for condition, result in direction["results"].items():
            groups[condition].append(result)
    report = {}
    for condition, group in groups.items():
        scored = [row for row in group if row["tasks"]]
        item = dict(directions=len(scored), empty=len(group) - len(scored))
        for baseline in BASELINES:
            item[baseline + "_signs"] = signs([r["gini_minus_" + baseline] for r in scored])
        for key in ("gini", "position", "uniform", "tie_rate",
                    "gini_minus_position", "gini_minus_uniform"):
            item[key] = mean(r[key] for r in scored) if scored else None
        report[condition] = item
    return report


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
    for dataset, models in sorted(grouped.items()):
        if set(models) != set(MODELS):
            raise ValueError("expected all five models")
        counts, common = shared(common_support.intersection(models))
        questions, screened = set(), set()
        directions = {}
        for source, target in permutations(MODELS, 2):
            result, full, kept = analysis(models[source][target])
            questions.update(full)
            screened.update(kept)
            result["results"].update(common[source, target])
            directions[f"{source}_to_{target}"] = dict(source=source, target=target, **result)
        datasets[dataset] = dict(unique_questions=len(questions),
                                 screened_unique_questions=len(screened), shared=counts,
                                 directions=directions, summary=summary(directions.values()))
    method = dict(
        weighting="Average masks within each question, then questions equally. "
                  "Summary rates average nonempty directions equally.",
        ties="First and last choose the lowest and highest maximizing test indices. "
             "All other conditions average over Gini maximizers, including zero-gain ties.",
        baselines="Uniform averages all hidden positions. Position fits one best hidden "
                  "index per visible index on the scored problems, averaging tied optima.",
        screened="Exclude whole problems if either model has a prompt or question match "
                 "or an unknown field. Refit position on the remaining problems.",
        shared="Each model must have a distinct wrong survivor on the same mask. "
               "Fit position per target. Removed drops every exact source vote. "
               "Inserted adds one exact vote to the remaining distinct behaviors.",
        signs="Positive, tied and negative count paired problems within directions. "
              "Summary signs count directions. Undefined rates are null.")
    return dict(visible=1, method=method, datasets=datasets, summary=summary(
        d for data in datasets.values() for d in data["directions"].values()))


def rows(report):
    """One row per direction and condition, with exact and display columns."""
    for dataset, data in report["datasets"].items():
        for direction, info in data["directions"].items():
            for condition, stats in info["results"].items():
                shared_arm = condition.startswith("shared_")
                row = dict(dataset=dataset, direction=direction, source=info["source"],
                           target=info["target"], visible=report["visible"], condition=condition,
                           tie_rule=condition if condition in TIES else "uniform",
                           unique_questions=data["unique_questions"],
                           screened_unique_questions=data["screened_unique_questions"],
                           matched=data["shared"]["aligned"] if shared_arm else info["matched"])
                for key in ("flagged_matched", "unknown_matched", "flagged_tasks", "unknown_tasks"):
                    row[key] = None if shared_arm else info[key]
                row.update(stats)
                for name in ("gini", *BASELINES):
                    row[name + "_pct"] = position.pct(stats[name])
                for key, value in stats.items():
                    if key.startswith("gini_minus_"):
                        row[key + "_pp"] = position.pct(value)
                yield row


def write(report, check=False):
    lines = list(rows(report))
    buf = io.StringIO()
    fields = dict.fromkeys(key for row in lines for key in row)
    writer = csv.DictWriter(buf, fieldnames=list(fields), lineterminator="\n")
    writer.writeheader()
    writer.writerows(lines)
    exact = json.dumps(report, sort_keys=True, indent=2, default=str) + "\n"
    for path, content in ((OUT, exact), (OUT.with_suffix(".csv"), buf.getvalue())):
        if check:
            if not path.is_file() or path.read_bytes() != content.encode():
                raise ValueError(f"missing or different report {path.name}")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare both reports byte for byte")
    args = parser.parse_args(argv)
    start = perf_counter()
    try:
        report = run()
        write(report, args.check)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    for dataset, data in report["datasets"].items():
        print(dataset, data["unique_questions"], "unique questions,",
              data["shared"]["tasks"], "shared tasks,", data["shared"]["masks"], "shared masks")
    print("condition directions gini_pct position_wins gain_pp uniform_wins gain_pp")
    for name, item in report["summary"].items():
        print(name, item["directions"], position.pct(item["gini"]),
              item["position_signs"]["positive"], position.pct(item["gini_minus_position"]),
              item["uniform_signs"]["positive"], position.pct(item["gini_minus_uniform"]))
    print("Verified" if args.check else "Wrote", OUT.name, "and", OUT.with_suffix(".csv").name,
          f"in {perf_counter() - start:.2f} s")


if __name__ == "__main__":
    main()
