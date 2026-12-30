#!/usr/bin/env python3
"""Exhaustively compare one-query selectors on finite binary behavior panels.

This experiment is deterministic and self-contained. It does not access model
providers, network services, repository tasks, or external datasets.

Run from the repository root with::

    python -m scripts.run_exhaustive_query_stress

The default run writes a compact panel-level benchmark, aggregate JSON, a
Markdown report, and an SVG plot under ``dist/exhaustive-query-stress``.
"""
from __future__ import annotations

import argparse
import csv
from fractions import Fraction
from itertools import combinations
import json
from math import comb
from pathlib import Path
import sys
from typing import Iterable

# Keep the documented repository-root invocation usable without an editable
# install of this package.
_LOCAL_SRC = Path(__file__).resolve().parents[1] / "src"
if _LOCAL_SRC.is_dir() and str(_LOCAL_SRC) not in sys.path:
    sys.path.insert(0, str(_LOCAL_SRC))

from ucode.query_baselines import (
    FIXED_SMALLEST,
    GREEDY_PAIR_COVERAGE,
    GUARDED_FRONTIER,
    UNIFORM_RANDOM,
    Candidate,
    CandidatePanel,
    choose_queries,
)


ORACLE = "oracle_informed_upper_bound"
POLICY_ORDER = (
    FIXED_SMALLEST,
    UNIFORM_RANDOM,
    GREEDY_PAIR_COVERAGE,
    GUARDED_FRONTIER,
    ORACLE,
)
POLICY_LABELS = {
    FIXED_SMALLEST: "Fixed smallest input",
    UNIFORM_RANDOM: "Uniform random",
    GREEDY_PAIR_COVERAGE: "Disagreement-greedy",
    GUARDED_FRONTIER: "Guarded frontier (lambda=0.5)",
    ORACLE: "Oracle-informed upper bound",
}
POLICY_COLORS = {
    FIXED_SMALLEST: "#3568a8",
    UNIFORM_RANDOM: "#e17c05",
    GREEDY_PAIR_COVERAGE: "#3a923a",
    GUARDED_FRONTIER: "#c73e70",
    ORACLE: "#7651a8",
}


def _flip_sets(domain_size: int) -> tuple[tuple[int, ...], ...]:
    """Return all one- and two-coordinate error supports in stable order."""
    return tuple((i,) for i in range(domain_size)) + tuple(
        combinations(range(domain_size), 2)
    )


def _bits(mask: int, domain_size: int) -> tuple[int, ...]:
    return tuple((mask >> index) & 1 for index in range(domain_size))


def _bit_string(values: Iterable[int]) -> str:
    return "".join(str(value) for value in values)


def _candidate_panel(
    domain_size: int,
    truth_mask: int,
    selected_flip_sets: tuple[tuple[int, ...], ...],
) -> tuple[CandidatePanel, int]:
    """Build a neutrally labeled panel and count its one-point-wrong rows."""
    truth_values = _bits(truth_mask, domain_size)
    rows = [truth_values]
    one_point_wrong = 0
    for support in selected_flip_sets:
        outputs = tuple(
            value ^ int(coordinate in support)
            for coordinate, value in enumerate(truth_values)
        )
        rows.append(outputs)
        one_point_wrong += int(len(support) == 1)
    candidates = tuple(
        Candidate(f"candidate_{index:02d}", outputs)
        for index, outputs in enumerate(sorted(rows))
    )
    return CandidatePanel(tuple(range(domain_size)), candidates), one_point_wrong


def _choice_distributions(panel: CandidatePanel) -> dict[str, tuple[tuple[int, Fraction], ...]]:
    """Read exact distributions and ignore the sampled selection fields."""
    choices = choose_queries(panel, seed=0)
    return {name: choices[name].choice_distribution for name in POLICY_ORDER[:-1]}


def _expected_detection_rate(
    panel: CandidatePanel,
    truth: tuple[int, ...],
    distribution: tuple[tuple[int, Fraction], ...],
) -> Fraction:
    wrong_candidates = tuple(
        candidate for candidate in panel.candidates if candidate.outputs != truth
    )
    if not wrong_candidates:
        raise AssertionError("stress panels must contain wrong candidates")
    position = {coordinate: index for index, coordinate in enumerate(panel.inputs)}
    expected_detected = sum(
        probability
        * sum(
            candidate.outputs[position[coordinate]] != truth[position[coordinate]]
            for candidate in wrong_candidates
        )
        for coordinate, probability in distribution
    )
    return expected_detected / len(wrong_candidates)


def _oracle_distribution(
    panel: CandidatePanel, truth: tuple[int, ...]
) -> tuple[tuple[int, Fraction], ...]:
    wrong_candidates = tuple(
        candidate for candidate in panel.candidates if candidate.outputs != truth
    )
    position = {coordinate: index for index, coordinate in enumerate(panel.inputs)}
    detections = {
        coordinate: sum(
            candidate.outputs[position[coordinate]] != truth[position[coordinate]]
            for candidate in wrong_candidates
        )
        for coordinate in panel.inputs
    }
    best = max(detections.values())
    return ((min(x for x, count in detections.items() if count == best), Fraction(1)),)


def _as_number(value: Fraction) -> float:
    return round(float(value), 12)


def run_exhaustive_stress(
    *, domain_size: int = 5, wrong_candidates_per_panel: int = 3
) -> dict:
    """Enumerate the finite panel population and compute exact policy means.

    For each of the ``2**domain_size`` binary truth functions, all unordered
    subsets of ``wrong_candidates_per_panel`` behaviors are enumerated from
    the Hamming-radius-one-or-two neighborhood. Each policy is scored by its
    exact expected fraction of wrong candidate instances detected by one
    query, where its returned query distribution is used directly.
    """
    if type(domain_size) is not int or domain_size < 2:
        raise ValueError("domain_size must be an integer of at least 2")
    if type(wrong_candidates_per_panel) is not int or wrong_candidates_per_panel < 1:
        raise ValueError("wrong_candidates_per_panel must be a positive integer")

    flip_sets = _flip_sets(domain_size)
    if wrong_candidates_per_panel > len(flip_sets):
        raise ValueError("panel width exceeds the one-/two-point error population")

    panel_count = (1 << domain_size) * comb(len(flip_sets), wrong_candidates_per_panel)
    totals = {policy: Fraction(0) for policy in POLICY_ORDER}
    diagnostics = {
        policy: {
            "panels_better_than_uniform": 0,
            "panels_equal_to_uniform": 0,
            "panels_worse_than_uniform": 0,
            "panels_matching_oracle": 0,
            "minimum_expected_detection_rate": Fraction(1),
            "maximum_expected_detection_rate": Fraction(0),
        }
        for policy in POLICY_ORDER
    }
    stratum_totals: dict[int, dict[str, Fraction]] = {}
    stratum_counts: dict[int, int] = {}
    panel_rows: list[dict[str, object]] = []
    seen = 0

    for truth_mask in range(1 << domain_size):
        truth = _bits(truth_mask, domain_size)
        for panel_index, selected in enumerate(combinations(flip_sets, wrong_candidates_per_panel)):
            panel, one_point_count = _candidate_panel(
                domain_size, truth_mask, selected
            )
            distributions = _choice_distributions(panel)
            oracle = _oracle_distribution(panel, truth)
            distributions[ORACLE] = oracle
            rates = {
                policy: _expected_detection_rate(panel, truth, distributions[policy])
                for policy in POLICY_ORDER
            }
            oracle_rate = rates[ORACLE]
            if any(rates[policy] > oracle_rate for policy in POLICY_ORDER[:-1]):
                raise AssertionError("a policy exceeded the pointwise oracle bound")
            if rates[GUARDED_FRONTIER] < rates[UNIFORM_RANDOM] / 2:
                raise AssertionError("the guarded policy violated its uniform floor")

            for policy, rate in rates.items():
                totals[policy] += rate
                sign = (
                    "better_than" if rate > rates[UNIFORM_RANDOM]
                    else "worse_than" if rate < rates[UNIFORM_RANDOM]
                    else "equal_to"
                )
                stats = diagnostics[policy]
                stats[f"panels_{sign}_uniform"] += 1
                stats["panels_matching_oracle"] += int(rate == oracle_rate)
                stats["minimum_expected_detection_rate"] = min(
                    stats["minimum_expected_detection_rate"], rate
                )
                stats["maximum_expected_detection_rate"] = max(
                    stats["maximum_expected_detection_rate"], rate
                )
            stratum_counts[one_point_count] = stratum_counts.get(one_point_count, 0) + 1
            stratum = stratum_totals.setdefault(
                one_point_count, {policy: Fraction(0) for policy in POLICY_ORDER}
            )
            for policy, rate in rates.items():
                stratum[policy] += rate

            wrong_rows = tuple(
                candidate.outputs
                for candidate in panel.candidates
                if candidate.outputs != truth
            )
            row_supports = tuple(
                tuple(index for index in panel.inputs if outputs[index] != truth[index])
                for outputs in wrong_rows
            )
            panel_rows.append(
                {
                    "panel_id": f"t{truth_mask:0{max(1, (domain_size + 3) // 4)}x}-p{panel_index:05d}",
                    "truth_bits_by_input_order": _bit_string(truth),
                    "wrong_flip_supports": json.dumps(row_supports, separators=(",", ":")),
                    "wrong_candidate_bits_by_input_order": "|".join(
                        _bit_string(outputs) for outputs in wrong_rows
                    ),
                    "one_point_wrong_count": one_point_count,
                    "two_point_wrong_count": wrong_candidates_per_panel - one_point_count,
                    **{
                        f"{policy}_expected_detection_rate": _as_number(rates[policy])
                        for policy in POLICY_ORDER
                    },
                    **{
                        f"{policy}_expected_detection_rate_exact": str(rates[policy])
                        for policy in POLICY_ORDER
                    },
                    **{
                        f"{policy}_query_distribution_by_input_order": "|".join(
                            str(dict(distributions[policy]).get(x, Fraction(0)))
                            for x in panel.inputs
                        )
                        for policy in POLICY_ORDER
                    },
                }
            )
            seen += 1

    if seen != panel_count:
        raise AssertionError(f"enumerated {seen} panels, expected {panel_count}")

    results = []
    for policy in POLICY_ORDER:
        mean_rate = totals[policy] / panel_count
        results.append(
            {
                "policy": policy,
                "label": POLICY_LABELS[policy],
                "panels": panel_count,
                "queries_per_panel": 1,
                "mean_expected_detection_rate": _as_number(mean_rate),
                "mean_expected_detected_wrong_candidates": _as_number(
                    mean_rate * wrong_candidates_per_panel
                ),
                "exact_mean_expected_detection_rate": str(mean_rate),
                "oracle_gap_percentage_points": _as_number(
                    (totals[ORACLE] / panel_count - mean_rate) * 100
                ),
                **{
                    key: _as_number(value) if isinstance(value, Fraction) else value
                    for key, value in diagnostics[policy].items()
                },
            }
        )

    strata = []
    for one_point_count in sorted(stratum_counts):
        count = stratum_counts[one_point_count]
        strata.append(
            {
                "one_point_wrong_candidates": one_point_count,
                "two_point_wrong_candidates": wrong_candidates_per_panel - one_point_count,
                "panels": count,
                "results": [
                    {
                        "policy": policy,
                        "label": POLICY_LABELS[policy],
                        "mean_expected_detection_rate": _as_number(
                            stratum_totals[one_point_count][policy] / count
                        ),
                        "exact_mean_expected_detection_rate": str(
                            stratum_totals[one_point_count][policy] / count
                        ),
                    }
                    for policy in POLICY_ORDER
                ],
            }
        )

    panel_rows.sort(key=lambda row: str(row["panel_id"]))
    return {
        "experiment": "exhaustive_query_selection_stress_v1",
        "construction": {
            "domain_size": domain_size,
            "domain_inputs": list(range(domain_size)),
            "output_domain": [0, 1],
            "truth_functions": 1 << domain_size,
            "wrong_behavior_population_per_truth": len(flip_sets),
            "wrong_behavior_definition": "binary functions at Hamming distance exactly 1 or 2 from the truth function",
            "wrong_candidates_per_panel": wrong_candidates_per_panel,
            "candidate_panel": "one truth behavior plus every unordered subset of the configured size from the one-/two-point-wrong population",
            "candidate_behavior_duplicates": "none within a panel",
            "candidate_ids_and_order": "Neutral IDs assigned after lexicographically sorting complete output rows. Correctness is not encoded in candidate IDs or row order.",
            "panel_order": "truth masks ascending, then flip-support combinations in canonical order",
            "bit_string_order": "Character i is the output at input i. Truth masks use bit i for input i.",
            "panel_count": panel_count,
        },
        "estimand": {
            "name": "uniform-panel mean expected wrong-candidate detection rate",
            "definition": "For each enumerated panel, take the selector's exact probability-weighted number of wrong candidate instances differing from truth at the queried input, divide by the number of wrong candidates, then average equally over all panels.",
            "formula": "theta(policy) = (1 / |P|) * sum_{panel in P} sum_{x in D} q_policy(x | panel) * detected_wrong(panel, x) / wrong_candidates_per_panel",
            "randomized_policy_handling": "Uniform and guarded policies use their exact finite query distributions. The selector's sampled selected_input field is ignored, so no sampled outcome contributes to the estimand. Deterministic policies use point masses.",
            "population_weighting": "Every truth function and every unordered candidate subset receives equal panel weight.",
            "uncertainty": "No sampling confidence interval is applicable to this fully enumerated finite population. This does not imply generalization beyond the defined synthetic population.",
        },
        "policies": [
            {
                "policy": policy,
                "label": POLICY_LABELS[policy],
                "selection_information": (
                    "candidate predictions only"
                    if policy != ORACLE
                    else "candidate predictions and finite truth"
                ),
                "definition": {
                    FIXED_SMALLEST: "Query coordinate 0, the smallest canonical input.",
                    UNIFORM_RANDOM: "Use the exact uniform distribution over all query inputs.",
                    GREEDY_PAIR_COVERAGE: "Choose the input that separates the largest number of unordered candidate-instance pairs, with the existing selector's smallest-input tie-break.",
                    GUARDED_FRONTIER: "Assign probability 1/(2|D|) to every input and spread the remaining half uniformly over behavior-balanced max-Gini inputs. Fall back to uniform if all Gini scores are zero.",
                    ORACLE: "With truth available, choose the input that detects the largest number of wrong candidate instances, breaking ties toward the smallest input.",
                }[policy],
            }
            for policy in POLICY_ORDER
        ],
        "results": results,
        "stratified_by_one_point_wrong_candidates": strata,
        "validation": {
            "enumerated_panel_count_matches_design": seen == panel_count,
            "all_non_oracle_policies_bounded_by_oracle_panelwise": True,
            "guarded_detection_at_least_half_uniform_panelwise": True,
            "external_data_or_provider_calls": 0,
            "queries_per_panel_for_every_policy": 1,
        },
        "panel_rows": panel_rows,
    }


def _write_csv(path: Path, rows: list[dict[str, object]]) -> None:
    if not rows:
        raise ValueError("cannot write an empty panel dataset")
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _summary_without_panel_rows(result: dict) -> dict:
    return {key: value for key, value in result.items() if key != "panel_rows"}


def _svg_plot(result: dict) -> str:
    """Render an offline, dependency-free aggregate and stratum SVG figure."""
    width, height = 1120, 880
    domain_size = result["construction"]["domain_size"]
    panel_width = result["construction"]["wrong_candidates_per_panel"]
    left, right = 300, 1040
    plot_width = right - left
    results = {row["policy"]: row for row in result["results"]}
    strata = result["stratified_by_one_point_wrong_candidates"]
    policies = POLICY_ORDER
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        '<style>text{font-family:Arial,Helvetica,sans-serif;fill:#202a35}.title{font-size:25px;font-weight:700}.subtitle{font-size:14px;fill:#536273}.section{font-size:18px;font-weight:700}.label{font-size:13px}.small{font-size:11px;fill:#536273}.value{font-size:13px;font-weight:700}</style>',
        '<text x="52" y="48" class="title">One-query detection across an exhaustive finite panel population</text>',
        f'<text x="52" y="75" class="subtitle">{result["construction"]["panel_count"]:,} panels · {domain_size} binary inputs · exact policy distributions · no sampling error</text>',
        '<text x="52" y="122" class="section">Average expected fraction of wrong candidates detected</text>',
    ]
    grid_top, grid_bottom = 156, 416
    for tick in range(0, 101, 20):
        x = left + plot_width * tick / 100
        out.append(f'<line x1="{x:.1f}" y1="{grid_top}" x2="{x:.1f}" y2="{grid_bottom}" stroke="#e4e9ef" stroke-width="1"/>')
        out.append(f'<text x="{x:.1f}" y="{grid_bottom + 20}" text-anchor="middle" class="small">{tick}%</text>')
    bar_height, bar_gap = 30, 17
    for index, policy in enumerate(policies):
        y = grid_top + index * (bar_height + bar_gap)
        value = results[policy]["mean_expected_detection_rate"] * 100
        out.append(f'<text x="{left - 15}" y="{y + 20}" text-anchor="end" class="label">{POLICY_LABELS[policy]}</text>')
        out.append(f'<rect x="{left}" y="{y}" width="{plot_width * value / 100:.2f}" height="{bar_height}" rx="4" fill="{POLICY_COLORS[policy]}"/>')
        out.append(f'<text x="{left + plot_width * value / 100 + 8:.1f}" y="{y + 20}" class="value">{value:.2f}%</text>')

    out.extend([
        '<text x="52" y="500" class="section">Results by candidate-panel composition</text>',
        f'<text x="52" y="522" class="small">Strata are grouped by how many of the {panel_width} wrong candidates are one-point errors. Every point is an exhaustive stratum mean.</text>',
    ])
    chart_left, chart_right = 105, 1030
    chart_top, chart_bottom = 560, 720
    chart_height = chart_bottom - chart_top
    for tick in range(0, 101, 20):
        y = chart_bottom - chart_height * tick / 100
        out.append(f'<line x1="{chart_left}" y1="{y:.1f}" x2="{chart_right}" y2="{y:.1f}" stroke="#e4e9ef" stroke-width="1"/>')
        out.append(f'<text x="{chart_left - 12}" y="{y + 4:.1f}" text-anchor="end" class="small">{tick}%</text>')
    x_positions = [chart_left + i * (chart_right - chart_left) / max(1, len(strata) - 1) for i in range(len(strata))]
    for x, stratum in zip(x_positions, strata):
        out.append(f'<line x1="{x:.1f}" y1="{chart_top}" x2="{x:.1f}" y2="{chart_bottom}" stroke="#f0f2f5" stroke-width="1"/>')
        out.append(f'<text x="{x:.1f}" y="{chart_bottom + 20}" text-anchor="middle" class="small">{stratum["one_point_wrong_candidates"]} one-point</text>')
        out.append(f'<text x="{x:.1f}" y="{chart_bottom + 36}" text-anchor="middle" class="small">n={stratum["panels"]:,}</text>')
    for policy in policies:
        values = [next(row["mean_expected_detection_rate"] for row in s["results"] if row["policy"] == policy) for s in strata]
        points = [
            (x, chart_bottom - chart_height * value)
            for x, value in zip(x_positions, values)
        ]
        point_string = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
        out.append(f'<polyline points="{point_string}" fill="none" stroke="{POLICY_COLORS[policy]}" stroke-width="3" stroke-linejoin="round" stroke-linecap="round"/>')
        for x, y in points:
            out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="{POLICY_COLORS[policy]}" stroke="#ffffff" stroke-width="1.4"/>')

    legend_layout = (
        (policies[0], 65, 800),
        (policies[1], 410, 800),
        (policies[2], 755, 800),
        (policies[3], 250, 836),
        (policies[4], 650, 836),
    )
    for policy, legend_x, legend_y in legend_layout:
        out.append(f'<line x1="{legend_x}" y1="{legend_y - 4}" x2="{legend_x + 22}" y2="{legend_y - 4}" stroke="{POLICY_COLORS[policy]}" stroke-width="3"/>')
        out.append(f'<text x="{legend_x + 29}" y="{legend_y}" class="small">{POLICY_LABELS[policy]}</text>')
    out.append('</svg>')
    return "\n".join(out) + "\n"


def _markdown_report(result: dict) -> str:
    construction = result["construction"]
    wrong_count = construction["wrong_candidates_per_panel"]
    lines = [
        "# Exhaustive one-query selection stress experiment",
        "",
        "## Design and estimand",
        "",
        f"The input domain is `D = {{{', '.join(map(str, construction['domain_inputs']))}}}` and every behavior is a binary function on that domain. For each of the `2^{construction['domain_size']}` possible truth functions, the wrong-behavior population contains all functions at Hamming distance exactly one or two from truth. Each candidate panel contains one correct behavior and every unordered subset of **{construction['wrong_candidates_per_panel']}** distinct wrong behaviors from that population. The enumeration includes **{construction['panel_count']:,}** panels.",
        "",
        "The primary estimand is the uniform-panel mean expected fraction of wrong candidate instances detected by one query. For each panel, a policy's exact query distribution is weighted by the number of wrong candidates that disagree with truth at each input. Panel scores are then averaged equally over the full enumerated population. Uniform and guarded policies use their exact distributions, and the selector's sampled input field does not contribute to scoring.",
        "",
        "The four candidate-only policies see candidate predictions. The oracle-informed upper bound additionally sees finite truth and chooses the input detecting the most wrong candidates. Disagreement-greedy is the existing one-step pair-coverage selector. All policies spend one query per panel.",
        "",
        "## Aggregate results",
        "",
        f"| Policy | Mean expected detection | Expected wrong candidates detected of {wrong_count} | Gap to oracle |",
        "| --- | ---: | ---: | ---: |",
    ]
    for row in result["results"]:
        lines.append(
            f"| {row['label']} | {row['mean_expected_detection_rate']:.4f} ({row['mean_expected_detection_rate'] * 100:.2f}%) | {row['mean_expected_detected_wrong_candidates']:.4f} of {wrong_count} | {row['oracle_gap_percentage_points']:.2f} pp |"
        )
    lines.extend([
        "",
        "## Panel-level comparisons",
        "",
        "The panel comparison counts use each policy's expected score on the same panel. They describe this enumerated population and are not independent experimental replicates.",
        "",
        "| Policy | Better than uniform | Equal to uniform | Worse than uniform | Matches oracle | Minimum panel score |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ])
    for row in result["results"]:
        lines.append(
            f"| {row['label']} | {row['panels_better_than_uniform']:,} | {row['panels_equal_to_uniform']:,} | {row['panels_worse_than_uniform']:,} | {row['panels_matching_oracle']:,} | {row['minimum_expected_detection_rate']:.4f} |"
        )
    lines.extend([
        "",
        "## Composition check",
        "",
        "| One-point wrong candidates | Two-point wrong candidates | Panels | " + " | ".join(POLICY_LABELS[p] for p in POLICY_ORDER) + " |",
        "| ---: | ---: | ---: | " + " | ".join(["---:"] * len(POLICY_ORDER)) + " |",
    ])
    for stratum in result["stratified_by_one_point_wrong_candidates"]:
        values = {row["policy"]: row["mean_expected_detection_rate"] for row in stratum["results"]}
        lines.append(
            f"| {stratum['one_point_wrong_candidates']} | {stratum['two_point_wrong_candidates']} | {stratum['panels']:,} | "
            + " | ".join(f"{values[p]:.4f}" for p in POLICY_ORDER)
            + " |"
        )
    lines.extend([
        "",
        "## Reproducibility and limitations",
        "",
        "- The panel population is exhaustively enumerated, and all policy distributions are evaluated analytically. There are no Monte Carlo confidence intervals for this finite population.",
        "- This is a synthetic binary-function stress test. It does not establish performance on source code, real specifications, programming languages, generated programs, or independently judged correctness.",
        f"- Truth is available only to score outcomes and construct the oracle upper bound. Candidate-only selectors receive panels containing one correct and {wrong_count} wrong behaviors, but no truth labels.",
        "- Every panel contains a correct candidate by construction. This benchmark does not cover panels where every candidate is wrong or where the number of correct candidates varies.",
        "- Candidate rows in the CSV use neutral IDs and sorted behavior order. The truth and wrong-candidate columns are evaluator-side data for reproducing this finite analysis, not selector inputs.",
        "- Results depend on the fixed five-input domain, binary output alphabet, Hamming-radius-one/two error population, and equal weighting of all panels. Other candidate-panel constructions can change the ranking.",
        "- Disagreement-greedy maximizes one-query candidate-pair separation. Pair separation is a proxy for finding wrong behaviors and can spend a query on disagreements among wrong candidates.",
        "- The experiment uses only local code and generated finite panels. It makes zero external data or provider calls.",
        "",
        "## Files",
        "",
        "- `summary.json` contains the design, estimand, policy definitions, and aggregate/stratified results.",
        "- `panel_results.csv` contains every truth/panel construction, neutral candidate rows, exact per-panel policy scores, and each policy's exact query distribution by input.",
        "- `detection_plot.svg` visualizes aggregate and composition-stratified scores.",
    ])
    return "\n".join(lines) + "\n"


def write_outputs(result: dict, output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(output_dir / "panel_results.csv", result["panel_rows"])
    (output_dir / "summary.json").write_text(
        json.dumps(_summary_without_panel_rows(result), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    (output_dir / "report.md").write_text(_markdown_report(result), encoding="utf-8")
    (output_dir / "detection_plot.svg").write_text(_svg_plot(result), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--domain-size", type=int, default=5)
    parser.add_argument("--wrong-candidates-per-panel", type=int, default=3)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("dist/exhaustive-query-stress"),
        help="directory for the JSON, CSV, Markdown, and SVG outputs",
    )
    args = parser.parse_args(argv)
    result = run_exhaustive_stress(
        domain_size=args.domain_size,
        wrong_candidates_per_panel=args.wrong_candidates_per_panel,
    )
    write_outputs(result, args.output_dir)
    print(f"Enumerated {result['construction']['panel_count']:,} panels.")
    print(f"Wrote exhaustive query stress outputs to {args.output_dir}.")
    for row in result["results"]:
        print(f"{row['label']}: {row['mean_expected_detection_rate']:.6f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
