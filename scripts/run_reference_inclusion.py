"""Post hoc controls for correct-behavior inclusion in one-query experiments.

Run with python -m scripts.run_reference_inclusion. The experiment constructs
committees, freezes queries using their output rows alone, then scores the
same wrong rows under each policy. No generated source or external data.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from itertools import combinations, product
import json

from scripts.run_composed_control import ANCHORS, DOMAIN, run_composed_control
from scripts.run_exhaustive_query_stress import _flip_sets
from ucode.query_baselines import Candidate, CandidatePanel
from ucode.query_tradeoffs import freeze_lambda_frontier


@dataclass(frozen=True)
class Outcome:
    wrong: int
    uniform: Fraction
    absent: Fraction
    present: Fraction
    guarded_absent: Fraction
    guarded_present: Fraction
    replacement: Fraction | None
    shared_inputs: int


def _freeze(rows):
    panel = CandidatePanel(
        tuple(range(len(rows[0]))),
        tuple(Candidate(str(i), row) for i, row in enumerate(sorted(rows))),
    )
    frozen = freeze_lambda_frontier(panel, lambdas=(0, Fraction(1, 2), 1))
    return tuple(p.choice.choice_distribution for p in frozen.policies)


def _rate(law, wrong, truth):
    return sum(p * sum(row[x] != truth[x] for row in wrong) for x, p in law) / len(wrong)


def compare(wrong, truth):
    """One score per unique wrong behavior. Swap scores average all removals."""
    n = len(wrong)
    if (not n or not truth or len(set(wrong)) != n or truth in wrong
            or any(len(row) != len(truth) for row in wrong)):
        raise ValueError("require distinct wrong vectors on the same nonempty domain")

    absent, guarded_absent, uniform = _freeze(wrong)
    present, guarded_present, _ = _freeze(wrong + (truth,))
    # At fixed width, each retained set is scored in both conditions.
    # Averaging over all omissions restores the original no-reference rate.
    swaps = [(subset, _freeze(subset + (truth,))[0])
             for subset in combinations(wrong, n - 1)] if n > 1 else []
    replacement = None
    if swaps:
        replacement = sum(_rate(law, subset, truth) for subset, law in swaps) / n
        if sum(_rate(absent, subset, truth) for subset, _ in swaps) / n != _rate(absent, wrong, truth):
            raise AssertionError("unbalanced replacement control")
    return Outcome(
        n, _rate(uniform, wrong, truth),
        _rate(absent, wrong, truth), _rate(present, wrong, truth),
        _rate(guarded_absent, wrong, truth), _rate(guarded_present, wrong, truth),
        replacement,
        sum(len(set(col)) == 1 and col[0] != y for col, y in zip(zip(*wrong), truth)),
    )


def summarize(outcomes):
    panels = list(outcomes)
    count = sum(r.wrong for r in panels)
    if not count:
        raise ValueError("no panel with a wrong behavior")
    if any(r.present < r.absent for r in panels):
        raise AssertionError("reference insertion lowered detection")
    swaps = [r for r in panels if r.replacement is not None]
    # Macro average for swaps. Retained panel sizes vary across intents.
    def mean(field):
        if not swaps:
            return None
        return str(sum(getattr(r, field) for r in swaps) / len(swaps))

    return {
        "panels": len(panels),
        "wrong": count,
        "panels_with_shared_error": sum(r.shared_inputs > 0 for r in panels),
        "strict_increases": sum(r.present > r.absent for r in panels),
        **{field: str(sum(getattr(r, field) * r.wrong for r in panels) / count)
           for field in ("uniform", "absent", "present", "guarded_absent", "guarded_present")},
        "replacement_control": {
            "panels": len(swaps),
            "without_reference": mean("absent"),
            "with_reference": mean("replacement"),
            "increases": sum(r.replacement > r.absent for r in swaps),
            "decreases": sum(r.replacement < r.absent for r in swaps),
        },
    }


def binary_panels():
    for truth in product((0, 1), repeat=5):
        candidates = [tuple(bit ^ int(i in support) for i, bit in enumerate(truth))
                      for support in _flip_sets(5)]
        for wrong in combinations(candidates, 3):
            yield compare(wrong, truth)


def mutation_panels():
    for intent in run_composed_control()["intent_results"]:
        survivors = [row for row in intent["behavior_classes"] if row["passes_sparse_task"]]
        if len(survivors) == 1:
            continue
        def vector(row):
            return tuple(y for x, y in zip(DOMAIN, row["output_vector_by_domain_order"])
                         if x not in ANCHORS)

        truth, = (vector(row) for row in survivors if row["reference_equivalent"])
        wrong = tuple(vector(row) for row in survivors if not row["reference_equivalent"])
        yield compare(wrong, truth)


def run():
    return {
        "experiment": "reference_inclusion_v1",
        "scope": "post hoc synthetic controls with one query per nonempty panel",
        "weighting": "wrong behaviors pooled for insertion, panels equally weighted for replacement",
        "binary": summarize(binary_panels()),
        "mutation": summarize(mutation_panels()),
    }


if __name__ == "__main__":
    print(json.dumps(run(), indent=2, sort_keys=True))
