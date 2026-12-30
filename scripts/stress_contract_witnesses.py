"""Exhaustive input rotations and a fixed-budget disagreement audit, offline only."""
from fractions import Fraction
from itertools import combinations
import json
from math import comb

from ucode.contract_benchmark import ANCHORS, DOMAIN, FAMILIES, build_tasks
from ucode.contract_witnesses import analyze_contract, guarded_query


GUARDED_EXPLORATION_FLOOR = 0.5
ONE_QUERY_BUDGET = 1


def separated_pairs(case):
    """Each free point separates a fixed set of unordered behavior pairs."""
    pairs = list(combinations(sorted(case.versions), 2))
    return {
        x: {i for i, (a, b) in enumerate(pairs) if a[x-DOMAIN[0]] != b[x-DOMAIN[0]]}
        for x in case.free_inputs
    }


def greedy(columns, budget):
    covered, chosen = set(), []
    while len(chosen) < budget:
        available = [x for x, pairs in columns.items() if pairs - covered]
        if not available:
            break
        point = min(available, key=lambda x: (-len(columns[x] - covered), x))
        covered.update(columns[point])
        chosen.append(point)
    return tuple(chosen), len(covered)


def panels(task):
    free = [x for x in DOMAIN if x not in ANCHORS]
    base = FAMILIES[task["group_id"]][1](task["parameter"])
    def variant(*points):
        value = base
        for x in points:
            value = ["+", value, ["max", 0, ["-", 1, ["abs", ["-", "x", x]]]]]
        return json.dumps(value)
    for i, x in enumerate(free):
        y, z = free[(i+1) % len(free)], free[(i+2) % len(free)]
        yield "rotating", {"a": variant(), "b": variant(x)}
        yield "complementary", {"a": variant(), "b": variant(x), "c": variant(y),
                                "d": variant(x, y), "e": variant(z)}
        yield "shared_error", {"a": variant(x), "b": variant(x, y), "c": variant(x, z)}
        yield "unanimous_error", {"a": variant(x), "b": variant(x)}


def summarize():
    stats = {}
    for task in build_tasks():
        if task["variant"] != "sparse":
            continue
        for name, candidates in panels(task):
            case = analyze_contract(task, candidates)
            sets = separated_pairs(case)
            distribution = guarded_query(case, GUARDED_EXPLORATION_FLOOR)
            # Seal selectors before accessing any off-contract reference value.
            choices = {k: greedy(sets, k) for k in (1, 2)}
            if next(iter(choices[1][0]), None) != case.selected_x:
                raise AssertionError("one-point selectors disagree")
            f = FAMILIES[task["group_id"]][2]
            truth = tuple(f(x, task["parameter"]) for x in DOMAIN)
            errors = [{x for x in sets if v[x-DOMAIN[0]] != truth[x-DOMAIN[0]]}
                      for v in case.versions - {truth}]
            for k, (points, covered) in choices.items():
                row = stats.setdefault(f"{name}_k{k}", dict(
                    panels=0, queries=0, wrong=0, detected=0, fixed=0,
                    uniform=Fraction(), separated=0, optimal_separated=0,
                ))
                if k == 1:
                    row["guarded_expected"] = row.get("guarded_expected", 0) + sum(
                        sum(distribution[x] for x in e) for e in errors
                    )
                row["panels"] += 1
                row["queries"] += len(points)
                row["wrong"] += len(errors)
                row["detected"] += sum(bool(e.intersection(points)) for e in errors)
                row["fixed"] += sum(bool(e.intersection(sorted(sets)[:k])) for e in errors)
                row["uniform"] += sum(
                    1 - Fraction(comb(len(sets)-len(e), k), comb(len(sets), k)) for e in errors
                )
                row["separated"] += covered
                row["optimal_separated"] += max(
                    len(set().union(*(sets[x] for x in xs))) for xs in combinations(sets, k)
                )
    for row in stats.values():
        row["uniform"] = float(row["uniform"])
        if "guarded_expected" in row:
            row["guarded_expected"] = round(row["guarded_expected"], 8)
    return stats


if __name__ == "__main__":
    print(json.dumps(summarize(), sort_keys=True, indent=2))
