"""Independent small cases and offline reference counts for the paired filter."""

from fractions import Fraction as F
import json
import unittest
from unittest.mock import patch

from scripts import new_patterns as study


def panel(*rows):
    return dict(m=len(rows[0]), partitions=[list(map(int, row)) for row in rows])


WRONG = ("0100", "0200", "0110", "0220")


def mixed():
    return dict(a=panel(*WRONG, "0000"),
                b=panel("0300", "0440", "0030", "0040", "0708"),
                c=panel("0300"))


def examples():
    pair = dict(a=panel(*WRONG), b=panel("0101", "0100"))
    return {"two_masks": dict(pair, c=panel("0010")), "one_mask": dict(pair, c=panel("0110"))}


class NewPatternTests(unittest.TestCase):
    def test_compare_sets_after_deduplicating_behaviors_and_freezing_queries(self):
        # A chooses 2 before insertion and 1 after. B's first two rows match
        # A's failure sets despite different codes. The last three are new,
        # including two behaviors with the same set and one partial overlap.
        task = mixed()
        counts, rates = study.frame(task, 0)
        self.assertEqual(counts["multiple_wrong_voters"]["ordered_pair_masks"], 4)
        self.assertEqual(counts["paired"], dict(masks=1, source_masks=1, ordered_pair_masks=1,
                                                wrong_target_occurrences=5, new_target_occurrences=3))
        self.assertEqual(rates["all_wrong"], dict(removed=F(3, 5), inserted=F(3, 5),
                                                 observed=F(3, 5), uniform=F(7, 15)))
        self.assertEqual(rates["new_patterns"], dict(removed=F(2, 3), inserted=F(1, 3),
                                                    observed=F(1, 3), uniform=F(4, 9)))
        repeated = dict(task, a=panel(*WRONG, "0100", "0000", "0000", "1111"),
                        b=panel("0300", "0440", "0030", "0030", "0040", "0708", "0000"))
        self.assertEqual(study.frame(repeated, 0), (counts, rates))
        # Naturally absent exact vote changes only observed Gini.
        _, absent = study.frame(dict(task, a=panel(*WRONG)), 0)
        for group, row in rates.items():
            self.assertEqual(absent[group], dict(row, observed=row["removed"]))

    def test_two_wrong_behaviors_can_share_a_pattern_and_target_can_be_singleton(self):
        task = dict(a=panel("011", "022"), b=panel("001"))
        result = study.analyze({"q": task})
        self.assertEqual(result["eligibility"]["paired"]["ordered_pair_masks"], 1)
        self.assertEqual(result["details"]["q"]["masks"].keys(), {"0"})
        for rates in result["rates"].values():
            self.assertEqual(set(rates.values()), {F(1, 2)})  # Both hidden positions tie.
        effect = result["effects"]["new_patterns"]["inserted_minus_removed"]
        self.assertEqual(effect["tied"], 1)
        self.assertIsNone(effect["leave_one_task_out_mean"])

    def test_attrition_at_each_stage_and_empty_denominators(self):
        one = panel("001")
        two = panel("011", "022")
        rows = {
            "no_common_mask": dict(a=two, b=one, c=one, d=one, e=panel("000", "111")),
            "only_one_wrong": dict(a=panel("000", "011", "011"), b=one, c=one, d=one, e=one),
            "no_new_target": dict(a=two, b=panel("033"), c=two, d=two, e=two),
        }
        result = study.analyze(rows)
        self.assertEqual((result["aligned"], result["candidate_masks"]), (3, 9))
        counts = result["eligibility"]
        for name, expected in (("common_support", (2, 2, 40)), ("multiple_wrong_voters", (1, 1, 16)),
                               ("paired", (0, 0, 0))):
            row = counts[name]
            self.assertEqual((row["tasks"], row["masks"], row["ordered_pair_masks"]), expected)
        self.assertEqual(result["details"], {})
        self.assertIsNone(result["rates"])
        self.assertIsNone(result["effects"])
        with self.assertRaisesRegex(ValueError, "aligned"):
            study.analyze({"q": dict(a=one, b=panel("0001"))})
        with self.assertRaisesRegex(ValueError, "same models"):
            study.analyze({"q": dict(a=two, b=one), "r": dict(a=two, b=one, c=one)})

    def test_equal_pairs_then_masks_then_tasks(self):
        # First task has gains (1, -1, 1/2, 0) on index 0 and (-1) on index 3.
        # Second has (1, 1/2, 1/2) from two sources, each with a different
        # number of eligible targets. One pair gets one vote in the mask mean.
        result = study.analyze(examples())
        paired = result["eligibility"]["paired"]
        self.assertEqual((paired["tasks"], paired["masks"], paired["ordered_pair_masks"]), (2, 3, 8))
        for group in ("all_wrong", "new_patterns"):
            effect = result["effects"][group]["inserted_minus_removed"]
            self.assertEqual(effect["macro_mean"], F(11, 96))
            self.assertEqual(effect["leave_one_task_out_mean"], dict(min=F(-7, 16), max=F(2, 3)))
            self.assertEqual((effect["positive"], effect["tied"], effect["negative"]), (1, 0, 1))

    def test_deletion_omits_the_same_task_from_every_arm_and_population(self):
        tasks = dict(examples(), mixed=mixed())
        full = study.analyze(tasks)
        reduced = [study.analyze({q: t for q, t in tasks.items() if q != drop}) for drop in tasks]
        for group, contrasts in full["effects"].items():
            for key, summary in contrasts.items():
                left, right = key.split("_minus_")
                values = []
                for report in [full, *reduced]:
                    scores = report["rates"]
                    gains = {g: s[left] - s[right] for g, s in scores.items()}
                    gains["all_minus_new"] = gains["all_wrong"] - gains["new_patterns"]
                    values.append(gains[group])
                self.assertEqual(summary["macro_mean"], values[0])
                self.assertEqual(summary["leave_one_task_out_mean"],
                                 dict(min=min(values[1:]), max=max(values[1:])))

    def test_frozen_five_model_support_and_insertion_gains(self):
        # Independent enumeration of disagreeing voter pairs on the exact
        # five-way key intersection, with failure positions represented as sets.
        expected = {
            "CodeContests": (239, (65, 189, 3780), (60, 168, 2312), (49, 141, 1049),
                             (4067, 1896), F(1985506603673, 38326967078400),
                             F(2564611138169, 114980901235200)),
            "LiveCodeBench": (460, (96, 391, 7820), (93, 367, 5240), (88, 337, 3054),
                              (12322, 6543), F(25384111895347, 570581915904000),
                              F(12971019502751, 967951464480000)),
        }
        datasets = study.run()["datasets"]
        self.assertEqual(datasets.keys(), expected.keys())
        for name, (aligned, base, multiple, paired, targets, all_gain, new_gain) in expected.items():
            data = datasets[name]
            self.assertEqual(data["aligned"], aligned)
            counts = data["eligibility"]
            for stage, values in zip(study.STAGES, (base, multiple, paired), strict=True):
                row = counts[stage]
                self.assertEqual((row["tasks"], row["masks"], row["ordered_pair_masks"]), values)
            row = counts["paired"]
            self.assertEqual((row["wrong_target_occurrences"], row["new_target_occurrences"]), targets)
            for group, gain in (("all_wrong", all_gain), ("new_patterns", new_gain),
                                ("all_minus_new", all_gain - new_gain)):
                result = data["effects"][group]["inserted_minus_removed"]
                self.assertEqual(result["macro_mean"], gain)
                self.assertGreater(result["leave_one_task_out_mean"]["min"], 0)

    def test_check_is_byte_exact_and_never_rewrites(self):
        report = {"datasets": {"example": study.analyze(examples())}}
        with patch.object(study, "run", return_value=report), patch.object(study, "OUT") as out, \
                patch("builtins.print"), patch("sys.stderr"):
            study.main([])
            payload = out.write_bytes.call_args.args[0]
            gains = json.loads(payload)["datasets"]["example"]["effects"]["new_patterns"]
            self.assertEqual(gains["inserted_minus_removed"]["macro_mean"], "11/96")
            out.is_file.return_value = True
            out.read_bytes.return_value = payload
            study.main(["--check"])
            out.read_bytes.return_value = payload.rstrip()
            with self.assertRaises(SystemExit):
                study.main(["--check"])
            out.is_file.return_value = False
            with self.assertRaises(SystemExit):
                study.main(["--check"])
            out.write_bytes.assert_called_once()
