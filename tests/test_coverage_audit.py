from fractions import Fraction as F
import json
import unittest
from unittest.mock import patch

from scripts import coverage_audit as audit


EXACT = [0] * 8
ONE_ERROR = [0, 1, 0, 0, 0, 0, 0, 0]


def task(*rows):
    return dict(m=8, partitions=rows)


class CoverageAuditTests(unittest.TestCase):
    def test_empty_source_and_no_wrong_target_have_different_denominators(self):
        report = audit.analyze([
            ("empty", task([1] * 8), task(EXACT, ONE_ERROR, ONE_ERROR)),
            ("none", task(EXACT), task(EXACT, [1] * 8)),
        ])
        counts = report["coverage"]
        self.assertEqual(counts["matched"], dict(tasks=2, masks=16, target_occurrences=7))
        self.assertEqual(counts["no_wrong_target"], dict(tasks=2, masks=9, target_occurrences=0))
        self.assertEqual(counts["empty_source"], dict(tasks=1, masks=7, target_occurrences=7))
        self.assertEqual(counts["all_tied"]["masks"], 0)
        self.assertIsNone(report["details"]["none"]["comparisons"]["uniform_fallback"]["gini"])
        results = report["comparisons"]
        for name, answers, rate in (("uniform_fallback", 7, F(1, 7)), ("abstain", 0, F(0))):
            self.assertEqual(results[name], dict(tasks=1, masks=7, target_occurrences=7,
                                                 answers_per_arm=answers, gini=rate,
                                                 uniform=rate, gain=F(0)))
        self.assertEqual(results["informative"]["tasks"], 0)
        self.assertIsNone(results["informative"]["gain"])

    def test_singleton_and_positive_all_input_tie_both_choose_uniformly(self):
        wrong = [0] + [1] * 7
        report = audit.analyze([
            ("singleton", task(EXACT, EXACT), task(wrong)),
            ("tie", task(EXACT, wrong), task(wrong)),
        ])
        counts = report["coverage"]
        self.assertEqual(counts["one_source"]["masks"], 1)
        self.assertEqual(counts["multiple_sources"]["masks"], 1)
        self.assertEqual(counts["multiple_sources_all_tied"]["masks"], 1)
        self.assertEqual(counts["all_tied"]["masks"], 2)
        self.assertEqual(counts["informative"]["masks"], 0)
        self.assertEqual(report["comparisons"]["abstain"]["answers_per_arm"], 2)
        self.assertEqual(report["comparisons"]["abstain"]["gini"], F(1))

    def test_partial_ties_include_exact_source_and_use_only_source_votes(self):
        source = task(EXACT, [0, 1, 1, 0, 0, 0, 0, 0])
        result = audit.analyze_task(source, task(ONE_ERROR))
        # Six masks split on inputs 1 and 2. Only input 1 detects the target.
        # Showing input 2 leaves just the exact behavior in the committee.
        self.assertEqual(result["coverage"]["informative"]["masks"], 6)
        self.assertEqual(result["comparisons"]["informative"]["gini"], F(1, 2))
        self.assertEqual(result["comparisons"]["uniform_fallback"]["gini"], F(22, 49))
        # A non-uniform choice still qualifies when every query detects the target.
        tied_rates = audit.analyze_task(source, task([0] + [1] * 7))
        self.assertEqual(tied_rates["comparisons"]["informative"]["gain"], F(0))

    def test_distinct_targets_then_equal_masks_then_equal_tasks(self):
        # Task A has seven masks. In B, showing input 0 gives two targets and
        # a unique split at input 7, where the two wrong source outputs differ.
        # Showing input 7 gives one target and no source voters.
        source = task([0, 1, 0, 0, 0, 0, 0, 1], [0, 1, 0, 0, 0, 0, 0, 2])
        target = task([0, 1, 1, 1, 1, 1, 1, 0], [0, 1, 1, 1, 1, 1, 1, 1])
        report = audit.analyze([
            ("A", task(EXACT, ONE_ERROR), task(ONE_ERROR)),
            ("B", source, target),
        ])
        b = report["details"]["B"]
        self.assertEqual(b["coverage"]["wrong_target"], dict(masks=2, target_occurrences=3))
        self.assertEqual(b["comparisons"]["uniform_fallback"]["gini"], F(19, 28))
        self.assertEqual(b["comparisons"]["abstain"]["gini"], F(1, 4))
        for name, gini, uniform, masks, answers in (
            ("uniform_fallback", F(47, 56), F(29, 56), 9, 9),
            ("abstain", F(5, 8), F(17, 56), 9, 8),
            ("informative", F(3, 4), F(15, 28), 8, 8),
        ):
            with self.subTest(policy=name):
                row = report["comparisons"][name]
                self.assertEqual((row["masks"], row["answers_per_arm"]), (masks, answers))
                self.assertEqual((row["gini"], row["uniform"], row["gain"]),
                                 (gini, uniform, gini - uniform))
                self.assertIsInstance(row["gain"], F)

    def test_rejects_other_prefix_widths(self):
        short = dict(m=7, partitions=[])
        for pair in ((task(), short), (short, task()), (short, short)):
            with self.assertRaises(ValueError):
                audit.analyze_task(*pair)

    def test_offline_cohorts_in_both_directions(self):
        report = audit.run()
        # Counts from enumerating disagreeing voter pairs on the ordered prefixes.
        expected = {
            "CodeContests": (239, {"Seed_to_DeepSeek": (522, 75, 251, 1091),
                                   "DeepSeek_to_Seed": (561, 69, 269, 1180)}),
            "LiveCodeBench": (462, {"Seed_to_DeepSeek": (1154, 66, 791, 2787),
                                    "DeepSeek_to_Seed": (1420, 187, 750, 3212)}),
        }
        for name, (matched, directions) in expected.items():
            for direction, (masks, empty, informative, targets) in directions.items():
                with self.subTest(dataset=name, direction=direction):
                    result = report[name]["directions"][direction]
                    counts = result["coverage"]
                    self.assertEqual(len(result["details"]), matched)
                    self.assertEqual(counts["no_wrong_target"]["masks"], 8 * matched - masks)
                    self.assertEqual(counts["empty_source"]["masks"], empty)
                    self.assertEqual(counts["informative"]["masks"], informative)
                    self.assertEqual(counts["wrong_target"]["target_occurrences"], targets)
                    policies = result["comparisons"]
                    self.assertEqual(policies["uniform_fallback"]["gain"], policies["abstain"]["gain"])

    def test_check_compares_exact_json_without_writing(self):
        direction = audit.analyze([("q", task(), task(ONE_ERROR))])
        report = {"CodeContests": {"matched": 1, "directions": {"Seed_to_DeepSeek": direction}}}
        with patch.object(audit, "run", return_value=report), patch.object(audit, "OUT") as out, \
                patch("builtins.print"):
            audit.main([])
            payload = out.write_bytes.call_args.args[0]
            saved = json.loads(payload)["CodeContests"]["directions"]["Seed_to_DeepSeek"]
            self.assertEqual(saved["details"]["q"]["comparisons"]["uniform_fallback"]["gini"], "1/7")
            out.is_file.return_value = True
            out.read_bytes.return_value = payload
            audit.main(["--check"])
            out.read_bytes.return_value = payload.replace(b"1/7", b"1/6")
            with self.assertRaises(SystemExit):
                audit.main(["--check"])
            out.is_file.return_value = False
            with self.assertRaises(SystemExit):
                audit.main(["--check"])
            out.write_bytes.assert_called_once()
