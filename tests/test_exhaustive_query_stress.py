"""Tests for the deterministic finite-domain query-selection stress runner."""
from __future__ import annotations

import csv
from fractions import Fraction
from itertools import combinations, product
import json
from math import comb
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from scripts.run_exhaustive_query_stress import (
    ORACLE,
    POLICY_ORDER,
    _candidate_panel,
    _flip_sets,
    main,
    run_exhaustive_stress,
    write_outputs,
)
from ucode.query_baselines import (
    FIXED_SMALLEST,
    GREEDY_PAIR_COVERAGE,
    GUARDED_FRONTIER,
    UNIFORM_RANDOM,
    choose_queries,
)


def independent_rates_and_distributions(truth, wrong_rows):
    """Use direct pair counts and error counts, independent of the selectors."""
    n, k = len(truth), len(wrong_rows)
    rows = (truth, *wrong_rows)
    pair_counts = [
        sum(left[x] != right[x] for left, right in combinations(rows, 2))
        for x in range(n)
    ]
    detected = [sum(row[x] != truth[x] for row in wrong_rows) for x in range(n)]
    maximizers = [x for x in range(n) if pair_counts[x] == max(pair_counts)]
    oracle_input = detected.index(max(detected))
    distributions = {
        FIXED_SMALLEST: tuple(Fraction(x == 0) for x in range(n)),
        UNIFORM_RANDOM: (Fraction(1, n),) * n,
        GREEDY_PAIR_COVERAGE: tuple(Fraction(x == maximizers[0]) for x in range(n)),
        GUARDED_FRONTIER: tuple(
            Fraction(1, 2 * n) + Fraction(x in maximizers, 2 * len(maximizers))
            for x in range(n)
        ) if max(pair_counts) else (Fraction(1, n),) * n,
        ORACLE: tuple(Fraction(x == oracle_input) for x in range(n)),
    }
    rates = {
        policy: sum(p * count for p, count in zip(distribution, detected)) / k
        for policy, distribution in distributions.items()
    }
    return rates, distributions


class ExhaustiveQueryStressTests(unittest.TestCase):
    def test_three_input_population_is_exhaustive_and_stratified(self):
        result = run_exhaustive_stress(domain_size=3, wrong_candidates_per_panel=3)
        construction = result["construction"]
        self.assertEqual(construction["truth_functions"], 8)
        self.assertEqual(construction["wrong_behavior_population_per_truth"], 6)
        self.assertEqual(construction["panel_count"], 8 * comb(6, 3))
        self.assertEqual(len(result["panel_rows"]), construction["panel_count"])
        self.assertEqual(
            sum(row["panels"] for row in result["stratified_by_one_point_wrong_candidates"]),
            construction["panel_count"],
        )
        self.assertEqual(
            [row["one_point_wrong_candidates"] for row in result["stratified_by_one_point_wrong_candidates"]],
            [0, 1, 2, 3],
        )

    def test_each_panel_has_one_truth_and_only_one_or_two_point_errors(self):
        domain_size = 3
        flip_sets = _flip_sets(domain_size)
        result = run_exhaustive_stress(domain_size=domain_size, wrong_candidates_per_panel=3)
        for row in result["panel_rows"]:
            truth = tuple(int(bit) for bit in row["truth_bits_by_input_order"])
            supports = json.loads(row["wrong_flip_supports"])
            behavior_rows = row["wrong_candidate_bits_by_input_order"].split("|")
            self.assertEqual(len(supports), 3)
            self.assertEqual(len(set(tuple(support) for support in supports)), 3)
            for support, bit_string in zip(supports, behavior_rows):
                self.assertIn(tuple(support), flip_sets)
                behavior = tuple(int(bit) for bit in bit_string)
                self.assertEqual(
                    sum(left != right for left, right in zip(truth, behavior)),
                    len(support),
                )
                self.assertIn(len(support), (1, 2))

    def test_all_policies_spend_one_query_and_oracle_dominates_panelwise(self):
        result = run_exhaustive_stress(domain_size=3, wrong_candidates_per_panel=3)
        self.assertEqual(
            [row["policy"] for row in result["results"]], list(POLICY_ORDER)
        )
        self.assertTrue(result["validation"]["all_non_oracle_policies_bounded_by_oracle_panelwise"])
        self.assertTrue(all(row["queries_per_panel"] == 1 for row in result["results"]))
        for panel in result["panel_rows"]:
            oracle_rate = panel[f"{ORACLE}_expected_detection_rate"]
            for policy in POLICY_ORDER[:-1]:
                self.assertLessEqual(panel[f"{policy}_expected_detection_rate"], oracle_rate)

    def test_scores_and_distributions_match_independent_integer_reference(self):
        result = run_exhaustive_stress(domain_size=3, wrong_candidates_per_panel=3)
        observed = set()
        for panel in result["panel_rows"]:
            truth = tuple(map(int, panel["truth_bits_by_input_order"]))
            wrong_rows = tuple(
                tuple(map(int, bits))
                for bits in panel["wrong_candidate_bits_by_input_order"].split("|")
            )
            observed.add((truth, wrong_rows))
            rates, distributions = independent_rates_and_distributions(truth, wrong_rows)
            for policy in POLICY_ORDER:
                self.assertEqual(
                    Fraction(panel[f"{policy}_expected_detection_rate_exact"]),
                    rates[policy],
                )
                exported_distribution = tuple(
                    Fraction(p)
                    for p in panel[f"{policy}_query_distribution_by_input_order"].split("|")
                )
                self.assertEqual(exported_distribution, distributions[policy])
                self.assertEqual(sum(exported_distribution), 1)
                self.assertTrue(all(p >= 0 for p in exported_distribution))
                if policy == GUARDED_FRONTIER:
                    self.assertTrue(all(p >= Fraction(1, 6) for p in exported_distribution))

        all_behaviors = tuple(product((0, 1), repeat=3))
        expected = {
            (truth, wrong_rows)
            for truth in all_behaviors
            for wrong_rows in combinations(
                tuple(
                    row for row in all_behaviors
                    if sum(a != b for a, b in zip(row, truth)) in (1, 2)
                ),
                3,
            )
        }
        self.assertEqual(observed, expected)
        self.assertEqual(len(observed), len(result["panel_rows"]))

    def test_candidate_ids_and_order_do_not_encode_correctness(self):
        positions = set()
        for truth_mask in range(8):
            panel, one_point_count = _candidate_panel(3, truth_mask, ((0,), (1,), (1, 2)))
            self.assertEqual(one_point_count, 2)
            self.assertEqual(
                tuple(candidate.candidate_id for candidate in panel.candidates),
                ("candidate_00", "candidate_01", "candidate_02", "candidate_03"),
            )
            outputs = tuple(candidate.outputs for candidate in panel.candidates)
            self.assertEqual(outputs, tuple(sorted(outputs)))
            truth = tuple((truth_mask >> x) & 1 for x in range(3))
            positions.add(outputs.index(truth))
        self.assertGreater(len(positions), 1)

    def test_sampled_inputs_are_ignored_for_randomized_policy_scoring(self):
        def select_with_another_seed(panel, *, seed):
            return choose_queries(panel, seed=999)

        expected = run_exhaustive_stress(domain_size=3, wrong_candidates_per_panel=3)
        with patch(
            "scripts.run_exhaustive_query_stress.choose_queries",
            side_effect=select_with_another_seed,
        ):
            actual = run_exhaustive_stress(domain_size=3, wrong_candidates_per_panel=3)
        self.assertEqual(actual, expected)

    def test_greedy_can_lose_to_uniform_on_a_shared_error_panel(self):
        result = run_exhaustive_stress(domain_size=5, wrong_candidates_per_panel=3)
        panel = next(
            row for row in result["panel_rows"]
            if row["truth_bits_by_input_order"] == "00000"
            and set(row["wrong_candidate_bits_by_input_order"].split("|"))
            == {"10001", "01001", "00101"}
        )
        expected = {
            FIXED_SMALLEST: Fraction(1, 3),
            UNIFORM_RANDOM: Fraction(2, 5),
            GREEDY_PAIR_COVERAGE: Fraction(1, 3),
            GUARDED_FRONTIER: Fraction(9, 20),
            ORACLE: Fraction(1),
        }
        for policy, rate in expected.items():
            self.assertEqual(Fraction(panel[f"{policy}_expected_detection_rate_exact"]), rate)

    def test_uniform_panel_estimand_is_exact_and_has_no_sampling_interval(self):
        result = run_exhaustive_stress(domain_size=2, wrong_candidates_per_panel=2)
        self.assertEqual(result["construction"]["panel_count"], 12)
        estimand = result["estimand"]
        self.assertIn("exact probability-weighted", estimand["definition"])
        self.assertIn("No sampling confidence interval", estimand["uncertainty"])
        for row in result["results"]:
            self.assertAlmostEqual(
                float(Fraction(row["exact_mean_expected_detection_rate"])),
                row["mean_expected_detection_rate"],
                places=11,
            )

    def test_outputs_are_complete_and_reproducible(self):
        result = run_exhaustive_stress(domain_size=3, wrong_candidates_per_panel=3)
        with tempfile.TemporaryDirectory() as first_dir, tempfile.TemporaryDirectory() as second_dir:
            first = Path(first_dir)
            second = Path(second_dir)
            write_outputs(result, first)
            write_outputs(
                run_exhaustive_stress(domain_size=3, wrong_candidates_per_panel=3),
                second,
            )
            names = {"summary.json", "panel_results.csv", "report.md", "detection_plot.svg"}
            self.assertEqual({path.name for path in first.iterdir()}, names)
            self.assertEqual(
                {name: (first / name).read_bytes() for name in names},
                {name: (second / name).read_bytes() for name in names},
            )
            summary = json.loads((first / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["construction"]["panel_count"], 160)
            with (first / "panel_results.csv").open(newline="", encoding="utf-8") as stream:
                self.assertEqual(sum(1 for _ in csv.DictReader(stream)), 160)
            self.assertIn("Oracle-informed upper bound", (first / "detection_plot.svg").read_text(encoding="utf-8"))
            svg = ET.parse(first / "detection_plot.svg").getroot()
            self.assertEqual(svg.tag, "{http://www.w3.org/2000/svg}svg")

    def test_invalid_domain_or_panel_width_is_rejected(self):
        cases = (
            {"domain_size": 1},
            {"domain_size": True},
            {"domain_size": 2.5},
            {"wrong_candidates_per_panel": 0},
            {"wrong_candidates_per_panel": True},
            {"wrong_candidates_per_panel": 2.5},
            {"domain_size": 2, "wrong_candidates_per_panel": 4},
        )
        for kwargs in cases:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                run_exhaustive_stress(**kwargs)

    def test_cli_writes_outputs_to_requested_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "custom-output"
            status = main([
                "--domain-size", "2",
                "--wrong-candidates-per-panel", "2",
                "--output-dir", str(output),
            ])
            self.assertEqual(status, 0)
            self.assertTrue((output / "summary.json").is_file())
            self.assertTrue((output / "panel_results.csv").is_file())


if __name__ == "__main__":
    unittest.main()
