"""Exact one-query Gini detection bounds over common deterministic input orders."""
from __future__ import annotations

import argparse
from fractions import Fraction
from functools import cache
import json
from math import factorial
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/column_counts.json"
OUTPUT = ROOT / "dist/study/tie_bounds.json"
WIDTH = 14
ARMS = ("natural", "absent", "present")
UNITS = ("responses", "behaviors")


def gini_ties(columns, width):
    """Maximize 1 - sum(count**2) / n**2 at fixed voter count n."""
    if not columns:
        return ()
    if len(columns) != width or any(
        not column or any(type(c) is not int or c <= 0 for c in column)
        for column in columns
    ) or len({sum(column) for column in columns}) != 1:
        raise ValueError("invalid vote partition")
    costs = [sum(c * c for c in column) for column in columns]
    best = min(costs)
    return tuple(i for i, cost in enumerate(costs) if cost == best)


def order_bounds(terms, width):
    """Each (ties, signed hits) term pays once, at its first input in the order.

    A prefix set determines all unpaid terms, regardless of the prefix order.
    Inputs in no unpaid tie can move to the end without affecting any payoff.
    This leaves at most 2**width states, with a full witness for each extreme.
    """
    @cache
    def solve(used):
        pending = [(ties, hits) for ties, hits in terms if used.isdisjoint(ties)]
        if not pending:
            tail = tuple(i for i in range(width) if i not in used)
            return (0, tail), (0, tail)

        lows, highs = [], []
        for i in {i for ties, _ in pending for i in ties}:
            gain = sum(hits[i] for ties, hits in pending if i in ties)
            (low, first), (high, last) = solve(used | {i})
            lows.append((gain + low, (i,) + first))
            highs.append((gain + high, (i,) + last))
        return min(lows), max(highs)

    return solve(frozenset())


def summarize(terms, width, denominator):
    low, high = order_bounds(terms, width)
    file_hits = sum(hits[ties[0]] for ties, hits in terms)
    # Each tied input is first equally often under a uniform common permutation.
    mean = sum(Fraction(sum(hits[i] for i in ties), len(ties)) for ties, hits in terms)

    def rate(total):
        return str(Fraction(total, denominator)) if denominator else None

    def endpoint(total, order):
        return {"detections": total, "rate": rate(total), "order": list(order)}

    return {
        "min": endpoint(*low),
        "max": endpoint(*high),
        "file_order": {"detections": file_hits, "rate": rate(file_hits)},
        "mean_rate_over_orders": rate(mean),
    }


def analyze(tasks, width=WIDTH):
    frozen = [{arm: gini_ties(task["votes"][arm], width) for arm in ARMS}
              for task in tasks]
    result = {"committees": len(tasks)}
    for unit in UNITS:
        terms = {arm: [] for arm in ARMS}
        denominator = uniform_hits = 0
        for task, choices in zip(tasks, frozen, strict=True):
            count, hits = task[unit]
            if (type(count) is not int or count < 0 or len(hits) != width
                    or any(type(h) is not int or not 0 <= h <= count for h in hits)
                    or (count and not all(choices.values()))):
                raise ValueError("invalid mismatch counts or missing votes")
            if not count:
                continue
            denominator += count
            uniform_hits += sum(hits)
            for arm in ARMS:
                terms[arm].append((choices[arm], hits))

        terms["present_minus_absent"] = terms["present"] + [
            (ties, [-h for h in hits]) for ties, hits in terms["absent"]
        ]
        result[unit] = {
            "denominator": denominator,
            "uniform_input_rate": str(Fraction(uniform_hits, width * denominator))
            if denominator else None,
            **{arm: summarize(rows, width, denominator) for arm, rows in terms.items()},
        }
    return result


def run():
    counts = json.loads(DATA.read_text(encoding="utf-8"))
    groups = {name: counts[name] for name in ("draw_1", "draw_2", "pooled")}
    groups["both_draws"] = counts["draw_1"] + counts["draw_2"]
    return {
        "experiment": "tie_bounds_v1",
        "source": str(DATA.relative_to(ROOT)),
        "inputs": WIDTH,
        "permutations": factorial(WIDTH),
        "method": {
            "selection": "Choose the first maximum-Gini input, including all zero-gain ties.",
            "orders": "Zero-based column indices in priority order. Each endpoint uses one "
                      "permutation across all committees in its group. Endpoints are optimized separately.",
            "arms": "Natural uses observed distinct voters. Absent removes the reference. "
                    "Present adds it once to the wrong voters.",
            "pairing": "Present minus absent uses the same permutation and wrong units in both arms.",
            "rates": "Divide total detections or paired differences by all wrong responses "
                     "or within-committee distinct wrong behaviors. Zero denominators give null rates.",
            "baselines": "File order is increasing column index. The mean over all orders equals "
                         "randomized Gini ties. Uniform input ignores votes.",
            "groups": "Both draws keeps the two committees per task separate under one order. "
                      "Pooled uses the saved merged committees. These reuse the same draws.",
        },
        "groups": {name: analyze(tasks) for name, tasks in groups.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify the saved report byte for byte")
    args = parser.parse_args()
    data = (json.dumps(run(), indent=2) + "\n").encode("utf-8")
    if args.check:
        if not OUTPUT.is_file() or OUTPUT.read_bytes() != data:
            parser.error("saved tie bounds differ from recomputation")
    else:
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT.write_bytes(data)
    print("Verified" if args.check else "Wrote", OUTPUT.relative_to(ROOT))


if __name__ == "__main__":
    main()
