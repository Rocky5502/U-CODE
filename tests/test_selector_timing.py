"""Correctness checks for the offline composed-mutant microbenchmark."""
from itertools import combinations
import unittest
from unittest.mock import Mock, patch

from scripts import selector_timing as timing


class SelectorTimingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = timing.prepare_cases()

    def test_reference_insertion_only_adds_truth_once(self):
        self.assertEqual(len(self.cases), 21)
        self.assertEqual(sum(len(c.absent.candidates) for c in self.cases), 159)
        for case in self.cases:
            self.assertEqual(case.absent.inputs, case.present.inputs)
            self.assertEqual(case.absent.inputs, tuple(x for x in range(-7, 8) if x))
            wrong = {row.outputs for row in case.absent.candidates}
            self.assertEqual(len(wrong), len(case.absent.candidates))
            self.assertNotIn(case.truth, wrong)
            self.assertEqual(len(case.present.candidates), len(wrong) + 1)
            self.assertEqual({row.outputs for row in case.present.candidates}, wrong | {case.truth})

    def test_selection_draws_from_all_and_only_maximizing_inputs(self):
        for case in self.cases:
            for panel in (case.absent, case.present):
                pairs = tuple(combinations(panel.candidates, 2))
                splits = {
                    x: sum(a.outputs[i] != b.outputs[i] for a, b in pairs)
                    for i, x in enumerate(panel.inputs)
                }
                ties = tuple(x for x in splits if splits[x] == max(splits.values()))
                rng = Mock()
                rng.choice.side_effect = lambda inputs: inputs[-1]
                self.assertEqual(timing.select_gini(panel, rng), ties[-1])
                rng.choice.assert_called_once_with(ties)
                rng.reset_mock()
                self.assertEqual(timing.select_uniform(panel, rng), panel.inputs[-1])
                rng.choice.assert_called_once_with(panel.inputs)

    def test_zero_gain_falls_back_to_uniform(self):
        singletons = [c.absent for c in self.cases if len(c.absent.candidates) == 1]
        self.assertEqual(len(singletons), 4)
        for panel in singletons:
            self.assertEqual(timing.maximizers(panel), panel.inputs)

    def test_exhaustive_scoring_counts_shared_errors_and_agreements(self):
        panel = timing._panel([(1, 1) + (0,) * 12, (1, 0) + (0,) * 12])
        scores = timing.exhaustive_scores(panel, (0,) * 14)
        self.assertEqual(scores, dict.fromkeys(panel.inputs, 0) | {-7: 2, -6: 1})

    def test_exact_detection_reproduces_reference_inclusion_study(self):
        self.assertEqual(timing.exact_rates(self.cases), {
            "uniform": "37/106", "gini_absent": "1976/3339", "gini_present": "107/159",
        })

    def test_warmup_excluded_and_times_normalized_per_panel(self):
        ticks = []
        for duration in (999_000, 6_000, 18_000):
            for _ in range(4):
                start = ticks[-1] if ticks else 0
                ticks.extend((start, start + duration))
        with patch.object(timing, "perf_counter_ns", side_effect=ticks):
            report = timing.benchmark(self.cases[:2], trials=2, sweeps=3)
        self.assertEqual(report["method"]["calls_per_operation_per_trial"], 6)
        self.assertEqual(set(report["timing"]), {
            "uniform", "gini_absent", "gini_present", "exhaustive_scoring",
        })
        for result in report["timing"].values():
            self.assertEqual(result["trial_elapsed_ns"], [6000, 18000])
            self.assertEqual(result["median_us_per_panel"], 2)
            self.assertEqual(result["q1_us_per_panel"], 1.5)
            self.assertEqual(result["q3_us_per_panel"], 2.5)

    def test_invalid_trial_or_sweep_counts(self):
        for trials, sweeps in ((1, 2), (2, 0)):
            with self.assertRaises(ValueError):
                timing.benchmark(self.cases, trials=trials, sweeps=sweeps)
