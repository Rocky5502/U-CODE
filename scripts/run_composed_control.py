#!/usr/bin/env python3
"""Run deterministic mutation and extra-query checks on composed contracts.

The runner uses only the 48 tasks returned by ``build_composed_tasks``. It
generates one-site operator and integer-constant substitutions from each
reference DSL expression, collapses equal full-domain output vectors within
each group/parameter intent, and scores the resulting behaviors against both
the sparse and full contracts. It then evaluates exact uniform sampling
without replacement and a deterministic greedy disagreement sequence over the
inputs omitted by the sparse contract.

Example::

    PYTHONPATH=src python3 scripts/run_composed_control.py --output dist/composed-control.json

No provider, network, private data, or non-standard Python package is used.
"""
from __future__ import annotations

import argparse
from collections import Counter
from fractions import Fraction
from itertools import combinations
import json
from math import comb
from pathlib import Path
import sys

_LOCAL_SRC = Path(__file__).resolve().parents[1] / "src"
if _LOCAL_SRC.is_dir() and str(_LOCAL_SRC) not in sys.path:
    sys.path.insert(0, str(_LOCAL_SRC))

from ucode.composed_contracts import (  # noqa: E402
    COMPOSED_FAMILIES,
    PARAMETER_CHOICES,
    build_composed_tasks,
)
from ucode.contract_benchmark import ANCHORS, BINARY, DOMAIN, _scalar, load_expression  # noqa: E402


def _single_site_mutations(term, path=()):
    """Yield (path, kind, replacement) edits that remain in the bounded DSL.

    Binary operators are replaced by each other binary operator. ``abs`` is
    replaced by the identity expression (its child). Every integer literal is
    replaced by every other permitted DSL integer in [-32, 32].
    """
    if type(term) is int:
        for value in range(-32, 33):
            if value != term:
                yield path, "constant_substitution", value
        return
    if term == "x":
        return

    operator = term[0]
    if operator == "abs":
        yield path, "abs_to_identity", term[1]
    elif operator in BINARY:
        for replacement in BINARY:
            if replacement != operator:
                yield path + (0,), "operator_substitution", replacement

    for index, child in enumerate(term[1:], start=1):
        yield from _single_site_mutations(child, path + (index,))


def _replace_at(term, path, replacement):
    """Return a tree with one node replaced, leaving the input unmodified."""
    if not path:
        return replacement
    changed = list(term)
    changed[path[0]] = _replace_at(term[path[0]], path[1:], replacement)
    return changed


def _behavior(expression):
    """Evaluate one bounded expression over the canonical 17-input domain."""
    return tuple(_scalar(expression, x) for x in DOMAIN)


def _mutant_behavior_classes(expression, reference_behavior):
    """Deduplicate generated mutants by full-domain behavior for one intent."""
    classes = {
        reference_behavior: {
            "mutation_edits": 0,
            "mutation_kinds": Counter(),
            "includes_reference": True,
        }
    }
    edit_counts = Counter()
    for path, kind, replacement in _single_site_mutations(expression):
        edit_counts[kind] += 1
        mutant = _replace_at(expression, path, replacement)
        # This also checks that every generated tree remains in the benchmark DSL.
        mutant = load_expression(json.dumps(mutant, separators=(",", ":")))
        behavior = _behavior(mutant)
        record = classes.setdefault(
            behavior,
            {
                "mutation_edits": 0,
                "mutation_kinds": Counter(),
                "includes_reference": False,
            },
        )
        record["mutation_edits"] += 1
        record["mutation_kinds"][kind] += 1

    return classes, edit_counts


def _greedy_disagreement_inputs(candidate_behaviors, free_inputs, budget):
    """Select a fixed-size query set by greedy uncovered behavior-pair count.

    Ties use the numerically smallest input. If all pairs are covered before
    the budget is spent, remaining inputs are appended in numeric order.
    """
    candidates = tuple(sorted(set(candidate_behaviors)))
    pair_indices = tuple(combinations(range(len(candidates)), 2))
    separated_by_input = {
        x: {
            pair_index
            for pair_index, (left, right) in enumerate(pair_indices)
            if candidates[left][x - DOMAIN[0]] != candidates[right][x - DOMAIN[0]]
        }
        for x in free_inputs
    }
    chosen = []
    covered = set()
    remaining = set(free_inputs)
    while remaining and len(chosen) < budget:
        best = min(
            remaining,
            key=lambda x: (-len(separated_by_input[x] - covered), x),
        )
        chosen.append(best)
        covered.update(separated_by_input[best])
        remaining.remove(best)
    return tuple(chosen)


def _exact_uniform_detection(support_size, input_count, budget):
    """Probability a uniform size-budget subset hits a fixed error support."""
    total_subsets = comb(input_count, budget)
    misses = comb(input_count - support_size, budget) if budget <= input_count - support_size else 0
    return Fraction(total_subsets - misses, total_subsets)


def _fraction_text(value):
    return str(value)


def _fraction_float(value):
    return round(float(value), 12)


def _task_check(task, behaviors):
    expected = {x: value for x, value in task["obligations"]}
    passed = sum(
        all(behavior[x - DOMAIN[0]] == value for x, value in expected.items())
        for behavior in behaviors
    )
    wrong_behaviors = len(behaviors) - 1
    wrong_passed = passed - 1
    if wrong_passed < 0:
        raise AssertionError("reference behavior did not satisfy its own task")
    return {
        "task_id": task["task_id"],
        "group_id": task["group_id"],
        "parameter": task["parameter"],
        "variant": task["variant"],
        "behavior_classes_checked": len(behaviors),
        "behavior_classes_passed": passed,
        "behavior_classes_failed": len(behaviors) - passed,
        "wrong_behavior_classes_checked": wrong_behaviors,
        "wrong_behavior_classes_passed": wrong_passed,
    }


def run_composed_control():
    """Compute the composed mutation and query-control result deterministically."""
    tasks = build_composed_tasks()
    if len(tasks) != 48:
        raise ValueError("the composed control requires exactly 48 existing tasks")
    if {task["variant"] for task in tasks} != {"exact", "sparse"}:
        raise ValueError("expected the existing exact and sparse task variants")

    tasks_by_intent = {}
    for task in tasks:
        key = (task["group_id"], task["parameter"])
        tasks_by_intent.setdefault(key, {})[task["variant"]] = task

    free_inputs = tuple(x for x in DOMAIN if x not in ANCHORS)
    if len(tasks_by_intent) != 24 or any(
        set(pair) != {"exact", "sparse"} for pair in tasks_by_intent.values()
    ):
        raise ValueError("expected 24 exact/sparse composed intent pairs")

    task_checks = []
    intent_rows = []
    all_sparse_wrong_support_sizes = []
    greedy_detection_by_budget = Counter()
    uniform_expected_by_budget = {budget: Fraction() for budget in range(1, len(free_inputs) + 1)}
    eligible_intents_by_budget = {budget: 0 for budget in range(1, len(free_inputs) + 1)}
    eligible_intent_rate_sums = {budget: Fraction() for budget in range(1, len(free_inputs) + 1)}
    wrong_survivor_count = 0

    for (group_id, parameter), pair in tasks_by_intent.items():
        family = COMPOSED_FAMILIES[group_id]
        expression = load_expression(
            json.dumps(family[1](parameter), separators=(",", ":"))
        )
        reference_behavior = tuple(family[2](x, parameter) for x in DOMAIN)
        if _behavior(expression) != reference_behavior:
            raise ValueError(f"reference DSL and evaluator disagree for {group_id}-{parameter}")

        classes, edit_counts = _mutant_behavior_classes(expression, reference_behavior)
        behaviors = tuple(sorted(classes))
        sparse_task = pair["sparse"]
        exact_task = pair["exact"]
        sparse_check = _task_check(sparse_task, behaviors)
        exact_check = _task_check(exact_task, behaviors)
        task_checks.extend((sparse_check, exact_check))

        sparse_expected = {x: value for x, value in sparse_task["obligations"]}
        sparse_behaviors = tuple(
            behavior
            for behavior in behaviors
            if all(behavior[x - DOMAIN[0]] == value for x, value in sparse_expected.items())
        )
        wrong_sparse = tuple(
            behavior for behavior in sparse_behaviors if behavior != reference_behavior
        )
        supports = {
            behavior: tuple(
                x for x in free_inputs
                if behavior[x - DOMAIN[0]] != reference_behavior[x - DOMAIN[0]]
            )
            for behavior in wrong_sparse
        }
        if any(not support for support in supports.values()):
            raise AssertionError("a distinct sparse-surviving behavior has no free-input difference")

        budgets = []
        for budget in range(1, len(free_inputs) + 1):
            uniform_expected = sum(
                (_exact_uniform_detection(len(support), len(free_inputs), budget)
                 for support in supports.values()),
                Fraction(),
            )
            greedy_inputs = _greedy_disagreement_inputs(sparse_behaviors, free_inputs, budget)
            greedy_detected = sum(
                any(x in greedy_inputs for x in support)
                for support in supports.values()
            )
            wrong_count = len(wrong_sparse)
            if wrong_count:
                uniform_rate = uniform_expected / wrong_count
                greedy_rate = Fraction(greedy_detected, wrong_count)
                eligible_intents_by_budget[budget] += 1
                eligible_intent_rate_sums[budget] += uniform_rate
            else:
                uniform_rate = None
                greedy_rate = None
            uniform_expected_by_budget[budget] += uniform_expected
            greedy_detection_by_budget[budget] += greedy_detected
            budgets.append({
                "budget": budget,
                "free_input_count": len(free_inputs),
                "wrong_sparse_survivor_behavior_classes": wrong_count,
                "uniform_expected_detected_exact": _fraction_text(uniform_expected),
                "uniform_expected_detection_rate_exact": (
                    _fraction_text(uniform_rate) if uniform_rate is not None else None
                ),
                "uniform_expected_detection_rate": (
                    _fraction_float(uniform_rate) if uniform_rate is not None else None
                ),
                "greedy_detected_behavior_classes": greedy_detected,
                "greedy_detection_rate_exact": (
                    _fraction_text(greedy_rate) if greedy_rate is not None else None
                ),
                "greedy_detection_rate": (
                    _fraction_float(greedy_rate) if greedy_rate is not None else None
                ),
                "greedy_selected_inputs": list(greedy_inputs),
            })

        wrong_survivor_count += len(wrong_sparse)
        all_sparse_wrong_support_sizes.extend(len(support) for support in supports.values())
        intent_rows.append({
            "group_id": group_id,
            "parameter": parameter,
            "task_ids": {
                "sparse": sparse_task["task_id"],
                "exact": exact_task["task_id"],
            },
            "syntactic_mutant_edits": sum(edit_counts.values()),
            "syntactic_mutant_edits_by_kind": dict(sorted(edit_counts.items())),
            "unique_full_domain_behavior_classes_including_reference": len(behaviors),
            "unique_wrong_full_domain_behavior_classes": len(behaviors) - 1,
            "reference_equivalent_mutant_edits": classes[reference_behavior]["mutation_edits"],
            "sparse_passing_behavior_classes_including_reference": len(sparse_behaviors),
            "wrong_sparse_survivor_behavior_classes": len(wrong_sparse),
            "sparse_survivor_error_support_sizes": sorted(len(support) for support in supports.values()),
            "behavior_classes": [
                {
                    "output_vector_by_domain_order": list(behavior),
                    "reference_equivalent": behavior == reference_behavior,
                    "syntactic_mutant_edits": classes[behavior]["mutation_edits"],
                    "syntactic_mutant_edits_by_kind": dict(
                        sorted(classes[behavior]["mutation_kinds"].items())
                    ),
                    "passes_sparse_task": behavior in sparse_behaviors,
                    "passes_exact_task": behavior == reference_behavior,
                }
                for behavior in behaviors
            ],
            "query_results_by_budget": budgets,
        })

    variant_summary = {}
    for variant in ("sparse", "exact"):
        rows = [row for row in task_checks if row["variant"] == variant]
        variant_summary[variant] = {
            "task_records": len(rows),
            "behavior_class_checks": sum(row["behavior_classes_checked"] for row in rows),
            "behavior_classes_passed": sum(row["behavior_classes_passed"] for row in rows),
            "behavior_classes_failed": sum(row["behavior_classes_failed"] for row in rows),
            "wrong_behavior_classes_checked": sum(row["wrong_behavior_classes_checked"] for row in rows),
            "wrong_behavior_classes_passed": sum(row["wrong_behavior_classes_passed"] for row in rows),
            "wrong_behavior_classes_rejected": sum(
                row["wrong_behavior_classes_checked"] - row["wrong_behavior_classes_passed"]
                for row in rows
            ),
        }

    query_results = []
    for budget in range(1, len(free_inputs) + 1):
        if wrong_survivor_count:
            uniform_rate = uniform_expected_by_budget[budget] / wrong_survivor_count
            greedy_rate = Fraction(greedy_detection_by_budget[budget], wrong_survivor_count)
        else:
            uniform_rate = None
            greedy_rate = None
        eligible = eligible_intents_by_budget[budget]
        macro_uniform = (
            eligible_intent_rate_sums[budget] / eligible if eligible else None
        )
        query_results.append({
            "budget": budget,
            "free_input_count": len(free_inputs),
            "intent_pairs": len(intent_rows),
            "eligible_intent_pairs_with_wrong_sparse_survivors": eligible,
            "wrong_sparse_survivor_behavior_classes_denominator": wrong_survivor_count,
            "uniform_expected_detected_behavior_classes_exact": _fraction_text(
                uniform_expected_by_budget[budget]
            ),
            "uniform_expected_detection_rate_pooled_exact": (
                _fraction_text(uniform_rate) if uniform_rate is not None else None
            ),
            "uniform_expected_detection_rate_pooled": (
                _fraction_float(uniform_rate) if uniform_rate is not None else None
            ),
            "uniform_expected_detection_rate_intent_macro_exact": (
                _fraction_text(macro_uniform) if macro_uniform is not None else None
            ),
            "greedy_detected_behavior_classes": greedy_detection_by_budget[budget],
            "greedy_detection_rate_pooled_exact": (
                _fraction_text(greedy_rate) if greedy_rate is not None else None
            ),
            "greedy_detection_rate_pooled": (
                _fraction_float(greedy_rate) if greedy_rate is not None else None
            ),
        })

    total_mutation_edits = sum(row["syntactic_mutant_edits"] for row in intent_rows)
    result = {
        "experiment": "composed_contract_mutation_and_extra_query_control_v1",
        "scope": {
            "existing_task_records": len(tasks),
            "intent_pairs": len(intent_rows),
            "family_count": len(COMPOSED_FAMILIES),
            "parameter_choices": list(PARAMETER_CHOICES),
            "task_variants": ["sparse", "exact"],
            "domain": list(DOMAIN),
            "sparse_anchor_inputs": list(ANCHORS),
            "extra_query_inputs": list(free_inputs),
        },
        "method": {
            "mutation_population": "All single-site substitutions in each reference expression. Binary operators are replaced by another binary DSL operator, abs is replaced by its identity child, and each integer literal is replaced by every other DSL integer in [-32, 32].",
            "behavior_equivalence": "Within each group_id/parameter intent pair, behaviors are identical exactly when their output vectors match at every one of the 17 domain inputs. The reference behavior is included once even when no syntactic mutant is equivalent to it.",
            "sparse_and_exact_checks": "Each distinct full-domain behavior class is checked once against each of the pair's existing task records. A class passes when it matches every listed obligation.",
            "extra_query_population": "Only wrong distinct behavior classes that pass that intent's sparse task are eligible for extra-query detection. Behavior classes are deduplicated within intent before scoring.",
            "uniform_extra_queries": "Select a subset of the 14 inputs omitted by the sparse task uniformly without replacement. For an error support of size d and budget b, detection probability is 1 - choose(14-d,b)/choose(14,b), with a zero miss count when b > 14-d.",
            "greedy_disagreement": "At each query, select the remaining free input that separates the greatest number of as-yet-unseparated unordered pairs among distinct sparse-passing behavior classes. Ties choose the smallest input. If all pairs are separated, fill any remaining budget in ascending input order.",
            "weighting": "Pooled rates weight every unique wrong behavior class once within its intent. Intent-macro uniform rates weight each intent pair with at least one wrong sparse survivor equally.",
            "limitations": "The generated single-site mutation population is a constructed DSL control. The result does not estimate real-program fault frequencies or human/provider specification quality.",
            "external_data_or_provider_calls": 0,
        },
        "mutation_denominators": {
            "syntactic_mutant_edits": total_mutation_edits,
            "unique_full_domain_behavior_classes_including_reference_pooled_within_intent": sum(
                row["unique_full_domain_behavior_classes_including_reference"] for row in intent_rows
            ),
            "unique_wrong_full_domain_behavior_classes_pooled_within_intent": sum(
                row["unique_wrong_full_domain_behavior_classes"] for row in intent_rows
            ),
            "reference_equivalent_mutant_edits": sum(
                row["reference_equivalent_mutant_edits"] for row in intent_rows
            ),
            "sparse_survivor_wrong_behavior_classes": wrong_survivor_count,
            "sparse_survivor_error_support_size_histogram": {
                str(size): count for size, count in sorted(Counter(all_sparse_wrong_support_sizes).items())
            },
        },
        "contract_results_by_variant": variant_summary,
        "query_results_by_budget": query_results,
        "task_checks": task_checks,
        "intent_results": intent_rows,
        "validation": {
            "exact_task_records_all_have_only_reference_behavior_passing": all(
                row["behavior_classes_passed"] == 1 for row in task_checks if row["variant"] == "exact"
            ),
            "exact_tasks_reject_every_wrong_behavior_class": all(
                row["wrong_behavior_classes_passed"] == 0 for row in task_checks if row["variant"] == "exact"
            ),
            "full_free_input_budget_detects_every_wrong_sparse_survivor": (
                not wrong_survivor_count
                or greedy_detection_by_budget[len(free_inputs)] == wrong_survivor_count
            ),
            "exact_uniform_full_budget_detection_is_one": (
                not wrong_survivor_count
                or uniform_expected_by_budget[len(free_inputs)] == wrong_survivor_count
            ),
            "deterministic": True,
            "uses_standard_library_only": True,
        },
    }
    return result


def write_result(result, output_path):
    """Write stable, sorted, UTF-8 JSON at the requested path."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="path for the stable JSON result",
    )
    args = parser.parse_args(argv)
    result = run_composed_control()
    write_result(result, args.output)
    counts = result["mutation_denominators"]
    print(
        "Analyzed {tasks} task records across {intents} intent pairs, with "
        "{edits} syntactic edits collapsing to {behaviors} per-intent behavior classes."
        .format(
            tasks=result["scope"]["existing_task_records"],
            intents=result["scope"]["intent_pairs"],
            edits=counts["syntactic_mutant_edits"],
            behaviors=counts[
                "unique_full_domain_behavior_classes_including_reference_pooled_within_intent"
            ],
        )
    )
    print(f"Wrote composed control JSON to {args.output}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
