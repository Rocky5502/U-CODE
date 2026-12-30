"""Exact one-query sensitivity on the composed control's sparse survivors.

Run from the repository root with python3 -m scripts.panel_sensitivity.
"""
from __future__ import annotations

from collections import Counter
from fractions import Fraction
from math import comb, lcm
from pathlib import Path

from scripts.run_composed_control import ANCHORS, DOMAIN, run_composed_control, write_result
from ucode.query_baselines import Candidate, CandidatePanel
from ucode.query_tradeoffs import distinct_behavior_gini


PROBES = tuple(x for x in DOMAIN if x not in ANCHORS)
OUTPUT = Path("dist/study/panel_sensitivity.json")


def mutation_panels():
    """Keep behavior identities fixed on the full domain before hiding probes."""
    for intent in run_composed_control()["intent_results"]:
        survivors = [r for r in intent["behavior_classes"] if r["passes_sparse_task"]]

        def vector(row):
            return tuple(y for x, y in zip(DOMAIN, row["output_vector_by_domain_order"], strict=True)
                         if x not in ANCHORS)

        truth, = (vector(r) for r in survivors if r["reference_equivalent"])
        wrong = tuple(vector(r) for r in survivors if not r["reference_equivalent"])
        if wrong:
            yield wrong, truth


def _probe_curve(voters, errors):
    """Expected detections for every size of uniform subset of available probes."""
    panel = CandidatePanel(tuple(range(len(errors))),
                           tuple(Candidate(str(i), row) for i, row in enumerate(voters)))
    scores = distinct_behavior_gini(panel)
    groups = {}
    for x, score in scores.items():
        groups.setdefault(score, []).append(errors[x])

    # A score level wins iff all available probes are at or below it and at
    # least one is at this level. Symmetry makes its tied probes equiprobable.
    m = len(errors)
    totals = [Fraction() for _ in range(m)]
    lower = 0
    for score in sorted(groups):
        group = groups[score]
        mean = Fraction(sum(group), len(group))
        for size in range(1, m + 1):
            wins = comb(lower + len(group), size) - comb(lower, size)
            totals[size - 1] += wins * mean
        lower += len(group)
    return [total / comb(m, size) for size, total in enumerate(totals, 1)]


def _scaled_hits(scores, errors, scale):
    """Mean detections over all maximizing probes, in integer units of 1/scale."""
    best = max(scores)
    ties = scores.count(best)
    if ties == 1:
        return errors[scores.index(best)] * scale
    return sum(e for s, e in zip(scores, errors) if s == best) * (scale // ties)


def _candidate_curves(wrong, truth, errors):
    """Average over all subsets of each size, always scoring the entire panel."""
    n, m = len(wrong), len(truth)
    # At fixed width, Gini ranks probes by their number of disagreeing pairs.
    # Each mask identifies earlier voters that disagree with voter i at x.
    masks = [
        [sum(1 << j for j in range(i) if wrong[j][x] != value)
         for x, value in enumerate(row)]
        for i, row in enumerate(wrong)
    ]
    reference_pairs = [[int(a != b) for a, b in zip(row, truth)] for row in wrong]
    scale = lcm(*range(1, m + 1))
    absent = [0] * (n + 1)
    present = [0] * (n + 1)

    def visit(start, selected, size, pairs, extra):
        # Extend in increasing index order so each nonempty subset occurs once.
        for i in range(start, n):
            counts = [p + (selected & mask).bit_count() for p, mask in zip(pairs, masks[i])]
            added = [a + b for a, b in zip(extra, reference_pairs[i])]
            with_reference = [p + a for p, a in zip(counts, added)]
            absent[size] += _scaled_hits(counts, errors, scale)
            present[size] += _scaled_hits(with_reference, errors, scale)
            visit(i + 1, selected | (1 << i), size + 1, counts, added)

    visit(0, 0, 1, [0] * m, [0] * m)
    return [(Fraction(absent[k], scale * comb(n, k)), Fraction(present[k], scale * comb(n, k)))
            for k in range(1, n + 1)]


def _rates(uniform, absent, present, denominator):
    rates = {
        "uniform": uniform / denominator,
        "gini_without_reference": absent / denominator,
        "gini_with_reference": present / denominator,
    }
    return {**{key: round(float(value), 12) for key, value in rates.items()},
            **{key + "_exact": str(value) for key, value in rates.items()}}


def summarize(panels):
    """Pool expected detections after averaging subsets within each intent."""
    widths = Counter()
    uniform = Fraction()
    probe_totals = []
    candidate_totals = []
    for wrong, truth in panels:
        n, m = len(wrong), len(truth)
        if (not n or not m or len(set(wrong)) != n or truth in wrong
                or any(len(row) != m for row in wrong)
                or (probe_totals and len(probe_totals[0]) != m)):
            raise ValueError("expected distinct wrong behaviors on a common nonempty domain")
        widths[n] += 1
        errors = [sum(row[x] != y for row in wrong) for x, y in enumerate(truth)]
        # Uniform availability followed by uniform choice is marginally uniform.
        uniform += Fraction(sum(errors), m)
        absent = _probe_curve(wrong, errors)
        present = _probe_curve(wrong + (truth,), errors)
        candidates = _candidate_curves(wrong, truth, errors)
        if candidates[-1] != (absent[-1], present[-1]):
            raise AssertionError("full-panel results disagree between sweeps")
        probe_totals.append(list(zip(absent, present)))
        candidate_totals.append(candidates)

    if not widths:
        raise ValueError("no panels with wrong survivors")
    total = sum(n * count for n, count in widths.items())
    probes = len(probe_totals[0])

    def pooled(curves, size):
        # Smaller panels saturate at their original width and keep their weight.
        rows = [curve[min(size, len(curve)) - 1] for curve in curves]
        return _rates(uniform, sum(a for a, _ in rows), sum(b for _, b in rows), total)

    return {
        "panels": sum(widths.values()),
        "wrong_behaviors": total,
        "panels_by_wrong_candidate_count": {str(n): count for n, count in sorted(widths.items())},
        "candidate_subsets_enumerated": sum(((1 << n) - 1) * count for n, count in widths.items()),
        "probe_sweep": [
            {"available_probes": k, "subsets_per_panel": comb(probes, k),
             **pooled(probe_totals, k)}
            for k in range(1, probes + 1)
        ],
        "candidate_sweep": [
            {"wrong_candidate_cap": k,
             "panels_reaching_cap": sum(count for n, count in widths.items() if n >= k),
             "wrong_voters_total": sum(min(n, k) * count for n, count in widths.items()),
             **pooled(candidate_totals, k)}
            for k in range(1, max(widths) + 1)
        ],
    }


def run():
    result = summarize(mutation_panels())
    return {
        "experiment": "composed_panel_sensitivity_v1",
        "scope": "First-party composed DSL mutations passing the sparse contract. "
                 "These finite-population rates do not estimate real-program detection.",
        "free_inputs": list(PROBES),
        "query_budget": 1,
        "method": {
            "scoring": "Score every distinct wrong survivor once within its intent, even when "
                       "it cannot vote or its errors are unavailable. Pool over all survivors.",
            "policies": "Uniform over available probes or uniform over maximum Gini ties, "
                        "including all probes at zero disagreement. The reference votes once "
                        "only in the with-reference arm and never contributes to the denominator.",
            "probe_sweep": "All voters fixed. Average exactly over uniform size-k subsets of "
                           "free inputs. Keep original behavior identities after restriction.",
            "candidate_sweep": "All free inputs available. Average exactly over uniform subsets "
                               "of min(cap, original wrong count) wrong voters per intent. "
                               "The cap excludes the optional reference.",
        },
        **result,
    }


if __name__ == "__main__":
    write_result(run(), OUTPUT)
    print(f"Wrote {OUTPUT}")
