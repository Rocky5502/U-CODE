"""Eligibility boundaries and paired denominators for the offline prefix study."""

from fractions import Fraction as F
import json
import unittest
from unittest.mock import patch

from scripts import eligibility_study as study


EXACT = [0] * 8
ONE = [0, 1, 0, 0, 0, 0, 0, 0]
TWO = [0, 0, 1, 0, 0, 0, 0, 0]
ALL_HIDDEN = [0] + [1] * 7


def task(*rows):
    return dict(m=8, partitions=rows)


class EligibilityTests(unittest.TestCase):
    def test_nonempty_strata_and_equal_task_weight(self):
        # Seven masks give a perfect hit, one gives a miss, and one a singleton tie.
        groups = study.natural([
            ("hit", task(EXACT, EXACT, ONE), task(ONE, EXACT)),
            ("miss", task(ALL_HIDDEN, [0, 2] + [1] * 6), task(TWO)),
            ("tie", task(ALL_HIDDEN), task(ONE)),
            ("empty", task([1] * 8), task(TWO)),
            ("correct", task(ONE), task(EXACT)),
        ])
        self.assertEqual(set(groups["exact_observed"]["details"]), {"hit"})
        self.assertEqual(set(groups["exact_absent"]["details"]), {"miss", "tie"})
        row = groups["nonempty"]
        self.assertEqual((row["tasks"], row["masks"]), (3, 9))
        self.assertEqual((row["natural"], row["uniform"]), (F(8, 21), F(1, 7)))
        gain = row["gain"]
        self.assertEqual((gain["macro_mean"], gain["sign"]), (F(5, 21), "positive"))
        for key, sign, delta in (("hit", "positive", F(6, 7)), ("miss", "negative", F(-1, 7)),
                                 ("tie", "tied", F(0))):
            self.assertEqual(gain[sign], 1)
            self.assertEqual(row["details"][key]["gain"], delta)
            self.assertEqual(row["details"][key]["sign"], sign)

    def test_disjoint_filters_individual_targets_by_pattern_after_freezing(self):
        other = [0, 0] + [1] * 6
        # Only visible position 0 has two voters. Both shared failure patterns
        # have different output codes in the target. Two novel rows fail at 1.
        target = task([0] + [7] * 7, [0, 0] + [8] * 6, ONE, ONE, [0, 2] + [0] * 6, TWO)
        rows = study.natural([
            ("mixed", task(ALL_HIDDEN, other), target),
            ("duplicate", task(ALL_HIDDEN, ALL_HIDDEN), target),
            ("exact", task(EXACT, ALL_HIDDEN, other), target),
            ("shared", task(ALL_HIDDEN, other), task([0] + [4] * 7)),
        ])["no_exact_2plus_disjoint"]
        self.assertEqual(set(rows["details"]), {"mixed"})
        self.assertEqual((rows["masks"], rows["natural"], rows["uniform"]), (1, F(2, 3), F(1, 7)))

    def test_row_thresholds_precede_deduplication_and_apply_to_both_models(self):
        def copies(n):
            return task(*([ONE] * n))

        pairs = [(str(n), copies(n), copies(16)) for n in (7, 8, 15, 16)]
        for groups in study.analyze(pairs)["directions"].values():
            self.assertEqual(set(groups["both_16"]["details"]), {"16"})
            self.assertEqual(set(groups["both_8_plus"]["details"]), {"8", "15", "16"})
            self.assertEqual(groups["both_8_plus"]["masks"], 21)
            self.assertEqual(groups["no_exact_2plus_disjoint"]["tasks"], 0)

    def test_replacement_uses_same_masks_then_same_tasks(self):
        three = [0, 0, 0, 1, 0, 0, 0, 0]
        four = [0, 0, 0, 0, 1, 0, 0, 0]
        wide = task(TWO, three, four, ALL_HIDDEN, EXACT, TWO)
        narrow = task([0, 0] + [1] * 6, [0, 0, 2] + [1] * 5, [0, 0, 1, 2] + [1] * 4)
        only_zero = task(ALL_HIDDEN, [0, 1, 0] + [1] * 5, [0, 1, 1, 0] + [1] * 4)
        only_one = task(*([1, 0] + row[2:] for row in only_zero["partitions"]))
        result = study.replacement([
            ("a", wide, narrow), ("b", task(ONE, TWO, three), only_zero),
            ("different_masks", only_zero, only_one),
            ("two_distinct_wrong", task(EXACT, ONE, TWO, ONE), only_zero),
        ])
        self.assertEqual((result["tasks"], result["masks"]), (2, 3))
        a, b = (result["details"][k] for k in ("a", "b"))
        self.assertEqual((a["visible"], b["visible"]), ([0, 1], [0]))
        # Direct enumeration gives 12 ordered swaps at mask 0 and six at 1.
        # Their gains get equal weight despite the different panel widths.
        self.assertEqual(a["Seed"], dict(member_gain=(F(11, 84) + F(1, 2)) / 2,
                                         held_gain=F(-1, 56)))
        self.assertEqual(b["DeepSeek"], dict(member_gain=F(1, 2), held_gain=F(-13, 126)))
        for model, member, held in (("Seed", F(137, 336), F(-1, 112)),
                                    ("DeepSeek", F(1, 4), F(-13, 252))):
            means = result["models"][model]
            self.assertEqual(means["member_gain"]["macro_mean"], member)
            self.assertEqual(means["held_gain"]["macro_mean"], held)

    def test_verified_order_is_required_even_with_equal_task_and_test_hashes(self):
        record = dict(task_hash="q", test_hash="tests", prefix=task(ONE, TWO, ALL_HIDDEN))
        data = dict(CodeContests=[record], LiveCodeBench=[record])
        orders = dict(Seed=dict(CodeContests=["a"], LiveCodeBench=["a"]),
                      DeepSeek=dict(CodeContests=["b"], LiveCodeBench=["a"]))
        with patch.object(study.benchmark_extension, "load", return_value=data), \
                patch.object(study.benchmark_order, "load", return_value=orders):
            report = study.run()
        self.assertEqual(report["CodeContests"]["matched"], 0)
        self.assertEqual(report["LiveCodeBench"]["matched"], 1)
        empty = report["CodeContests"]
        self.assertIsNone(empty["directions"]["Seed_to_DeepSeek"]["nonempty"]["gain"])
        self.assertIsNone(empty["replacement"]["models"]["DeepSeek"]["held_gain"])

    def test_offline_ordered_cohort_counts(self):
        # Each pair counts tasks and masks, in the scope order below.
        scopes = ("exact_observed", "exact_absent", "no_exact_2plus_disjoint",
                  "both_16", "both_8_plus")
        expected = {
            "CodeContests": (239, (31, 65), {
                "Seed_to_DeepSeek": [(39, 197), (78, 250), (23, 61), (5, 21), (81, 320)],
                "DeepSeek_to_Seed": [(54, 255), (76, 237), (21, 57), (8, 33), (91, 376)],
            }),
            "LiveCodeBench": (462, (69, 212), {
                "Seed_to_DeepSeek": [(139, 752), (79, 336), (39, 133), (49, 291), (147, 799)],
                "DeepSeek_to_Seed": [(152, 837), (94, 396), (48, 160), (57, 340), (173, 942)],
            }),
        }
        report = study.run()
        for name, (matched, shared, directions) in expected.items():
            dataset = report[name]
            self.assertEqual(dataset["matched"], matched)
            swaps = dataset["replacement"]
            self.assertEqual((swaps["tasks"], swaps["masks"]), shared)
            for direction, counts in directions.items():
                with self.subTest(name=name, direction=direction):
                    rows = dataset["directions"][direction]
                    self.assertEqual([(rows[k]["tasks"], rows[k]["masks"]) for k in scopes], counts)

    def test_check_matches_exact_bytes_and_never_rewrites(self):
        report = {"CodeContests": study.analyze([("q", task(EXACT, ONE), task(ONE))])}
        with patch.object(study, "run", return_value=report), patch.object(study, "OUT") as out, \
                patch("builtins.print"):
            study.main([])
            payload = out.write_bytes.call_args.args[0]
            rows = json.loads(payload)["CodeContests"]["directions"]["Seed_to_DeepSeek"]
            self.assertEqual(rows["nonempty"]["details"]["q"]["gain"], "6/7")
            out.is_file.return_value = True
            out.read_bytes.return_value = payload
            study.main(["--check"])
            out.read_bytes.return_value = payload.replace(b"6/7", b"5/7")
            with self.assertRaises(SystemExit):
                study.main(["--check"])
            out.is_file.return_value = False
            with self.assertRaises(SystemExit):
                study.main(["--check"])
            out.write_bytes.assert_called_once()
