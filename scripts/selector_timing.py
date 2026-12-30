"""Time one-query selection and exhaustive scoring on first-party composed mutants.

Run python -m scripts.selector_timing from the repository root. All DSL evaluation
and panel construction finish before the first timer starts.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from random import Random
from statistics import median, quantiles
from time import perf_counter_ns

from scripts.run_composed_control import ANCHORS, DOMAIN, run_composed_control, write_result
from ucode.query_baselines import Candidate, CandidatePanel
from ucode.query_tradeoffs import distinct_behavior_gini


OUTPUT = Path("dist/study/selector_timing.json")
INPUTS = tuple(x for x in DOMAIN if x not in ANCHORS)


@dataclass(frozen=True)
class Case:
    absent: CandidatePanel
    present: CandidatePanel
    truth: tuple[int, ...]


def _panel(rows):
    return CandidatePanel(INPUTS, tuple(
        Candidate(str(i), row) for i, row in enumerate(sorted(rows))
    ))


def prepare_cases():
    """Match run_reference_inclusion.mutation_panels, keeping truth separate."""
    cases = []
    for intent in run_composed_control()["intent_results"]:
        wrong = []
        references = []
        for row in intent["behavior_classes"]:
            if row["passes_sparse_task"]:
                outputs = row["output_vector_by_domain_order"]
                vector = tuple(y for x, y in zip(DOMAIN, outputs, strict=True) if x in INPUTS)
                (references if row["reference_equivalent"] else wrong).append(vector)
        truth, = references
        if wrong:
            cases.append(Case(_panel(wrong), _panel(wrong + references), truth))
    return tuple(cases)


def maximizers(panel):
    scores = distinct_behavior_gini(panel)
    best = max(scores.values())
    return tuple(x for x, value in scores.items() if value == best)


def select_gini(panel, rng):
    return rng.choice(maximizers(panel))


def select_uniform(panel, rng):
    return rng.choice(panel.inputs)


def exhaustive_scores(panel, truth):
    """Count wrong behaviors detected at each omitted input, including shared errors."""
    return {
        x: sum(row.outputs[i] != truth[i] for row in panel.candidates)
        for i, x in enumerate(panel.inputs)
    }


def exact_rates(cases):
    """Integrate over every possible draw outside the timing loop."""
    totals = {"uniform": Fraction(), "gini_absent": Fraction(), "gini_present": Fraction()}
    wrong = 0
    for case in cases:
        supports = {
            "uniform": case.absent.inputs,
            "gini_absent": maximizers(case.absent),
            "gini_present": maximizers(case.present),
        }
        counts = exhaustive_scores(case.absent, case.truth)
        wrong += len(case.absent.candidates)
        for name, inputs in supports.items():
            totals[name] += Fraction(sum(counts[x] for x in inputs), len(inputs))
    return {name: str(total / wrong) for name, total in totals.items()}


def _batch(operation, arguments, sweeps):
    start = perf_counter_ns()
    for _ in range(sweeps):
        for panel, other in arguments:
            operation(panel, other)
    return perf_counter_ns() - start


def _summary(elapsed, calls):
    per_panel = [ns / calls / 1000 for ns in elapsed]
    q1, _, q3 = quantiles(per_panel, n=4, method="inclusive")
    return {
        "trial_elapsed_ns": elapsed,
        "median_us_per_panel": round(median(per_panel), 6),
        "q1_us_per_panel": round(q1, 6),
        "q3_us_per_panel": round(q3, 6),
    }


def benchmark(cases, *, trials=24, sweeps=200, seed=2027):
    if trials < 2 or sweeps < 1 or not cases:
        raise ValueError("require at least two trials, one sweep and one eligible panel")
    rates = exact_rates(cases)
    operations = {
        "uniform": select_uniform,
        "gini_absent": select_gini,
        "gini_present": select_gini,
        "exhaustive_scoring": exhaustive_scores,
    }
    names = tuple(operations)
    elapsed = {name: [] for name in names}
    # Discard one warm-up batch per operation and rotate the first operation.
    for trial in range(-1, trials):
        offset = trial % len(names)
        for name in names[offset:] + names[:offset]:
            if name == "exhaustive_scoring":
                arguments = tuple((c.absent, c.truth) for c in cases)
            else:
                rng = Random(seed + trial)
                arguments = tuple(
                    (c.present if name == "gini_present" else c.absent, rng) for c in cases
                )
            ns = _batch(operations[name], arguments, sweeps)
            if trial >= 0:
                elapsed[name].append(ns)

    calls = sweeps * len(cases)
    wrong = sum(len(c.absent.candidates) for c in cases)
    return {
        "experiment": "composed_mutant_selector_timing_v1",
        "scope": {
            "population": "First-party composed intents with distinct wrong sparse survivors",
            "panels": len(cases),
            "wrong_behaviors": wrong,
            "omitted_inputs": list(INPUTS),
            "exhaustive_comparisons_per_sweep": wrong * len(INPUTS),
            "query_budget_per_panel": 1,
        },
        "method": {
            "clock": "time.perf_counter_ns",
            "trials": trials,
            "sweeps_per_trial": sweeps,
            "calls_per_operation_per_trial": calls,
            "warmup_trials": 1,
            "rotating_order": list(names),
            "seed_plus_trial_index": seed,
            "unit": "Trial wall time divided by panel calls, summarized across trials",
            "uniform": "One Random.choice over all omitted inputs, shared by both conditions",
            "gini": "Recompute distinct_behavior_gini and draw uniformly over all exact maxima",
            "absent": "Wrong rows only",
            "present": "Same wrong rows plus one unlabeled correct row",
            "exhaustive_scoring": "Count mismatches against truth for every wrong row at every omitted input",
            "excluded": "DSL evaluation, panel setup, RNG seeding, exact rate aggregation and I/O",
        },
        "pooled_expected_detection_exact": rates,
        "timing": {name: _summary(times, calls) for name, times in elapsed.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trials", type=int, default=24)
    parser.add_argument("--sweeps", type=int, default=200)
    parser.add_argument("--seed", type=int, default=2027)
    args = parser.parse_args()
    report = benchmark(prepare_cases(), **vars(args))
    write_result(report, OUTPUT)
    for name, result in report["timing"].items():
        print(f"{name} median {result['median_us_per_panel']:.3f} us/panel")


if __name__ == "__main__":
    main()
