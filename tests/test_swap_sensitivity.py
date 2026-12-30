from fractions import Fraction as F
from statistics import mean
import unittest

from scripts import swap_sensitivity as study


class SwapSensitivityTests(unittest.TestCase):
    def test_within_task_differences_and_equal_weights(self):
        tasks = {
            "a": dict(wrong_vote="1/3", correct_vote="2/3", masks=1000, choices=6000,
                      member_wrong_vote="1/2", member_correct_vote="3/4"),
            "b": dict(wrong_vote="1/2", correct_vote="1/3", masks=1, choices=6,
                      member_wrong_vote="2/3", member_correct_vote="5/6"),
            "c": dict(wrong_vote="1/4", correct_vote="1/4", masks=2, choices=12,
                      member_wrong_vote="1", member_correct_vote="1"),
        }
        report = {"controls": {"retained": None, "held_out": {"tasks": tasks}}}
        result = study.analyze(report)["groups"]["controls"]
        self.assertEqual(result["nonvoter_gain"]["macro_mean"], F(1, 18))
        self.assertEqual(result["common_member_gain"]["macro_mean"], F(5, 36))
        self.assertEqual(result["member_minus_nonvoter"], {
            "tasks": 3, "macro_mean": F(1, 12), "median": 0,
            "min": F(-1, 12), "max": F(1, 3),
            "positive": 1, "tied": 1, "negative": 1,
            "leave_one_task_out_mean": {"min": F(-1, 24), "max": F(1, 6)},
        })

    def test_exact_even_median_and_explicit_task_deletions(self):
        effects = [F(1, 7), F(-1, 9), F(1, 10**25), F(1, 7)]
        remaining = [mean(effects[:i] + effects[i+1:]) for i in range(len(effects))]
        result = study.summarize(effects)
        self.assertEqual(result["median"], (effects[0] + effects[2]) / 2)
        self.assertEqual(result["leave_one_task_out_mean"],
                         {"min": min(remaining), "max": max(remaining)})
        self.assertEqual(result["positive"], 3)

    def test_no_eligible_tasks(self):
        self.assertEqual(study.analyze_group(None), {"eligible": 0})
        self.assertEqual(study.analyze_group({"tasks": {}}), {"eligible": 0})

    def test_missing_member_rates_and_singleton(self):
        tasks = {"old": dict(correct_vote="1", wrong_vote="0")}
        result = study.analyze_group({"tasks": tasks})
        self.assertEqual(set(result), {"eligible", "nonvoter_gain"})
        self.assertIsNone(result["nonvoter_gain"]["leave_one_task_out_mean"])

        tasks["new"] = dict(correct_vote="1/3", wrong_vote="0",
                            member_correct_vote="1/2", member_wrong_vote="0")
        mixed = study.analyze_group({"tasks": tasks})
        self.assertEqual(mixed["nonvoter_gain"]["tasks"], 2)
        self.assertEqual(mixed["common_member_gain"]["tasks"], 1)
        self.assertEqual(mixed["member_minus_nonvoter"]["macro_mean"], F(1, 6))
