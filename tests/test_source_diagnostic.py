"""Small exact examples for the post hoc paired source comparison."""

from fractions import Fraction as F
import json
from statistics import mean
import unittest
from unittest.mock import patch

from scripts import source_diagnostic as study


def panel(*rows):
    return dict(m=len(rows[0]), partitions=[list(map(int, row)) for row in rows])


def task(azr, seed, target="010"):
    return dict(AZR=azr, Seed=seed, DeepSeek=panel(target), Qwen=panel(target),
                ReasonFlux=panel(target))


def examples():
    return {
        "two_masks": task(panel("010", "011"), panel("010", "000")),
        "azr_only": task(panel("010", "000"), panel("001", "001")),
        "neither": task(panel("010"), panel("001")),
    }


class SourceDiagnosticTests(unittest.TestCase):
    def test_both_sources_face_only_the_same_three_equally_weighted_targets(self):
        rows = task(panel("010", "000", "010"), panel("001", "000"))
        rows["Qwen"] = panel("010", "011", "011", "000")
        rows["ReasonFlux"] = panel("001")
        result = study.analyze({"q": rows})
        self.assertEqual(result["masks"], 1)
        pair = result["comparisons"]["Seed"]
        self.assertEqual(set(pair["targets"]), {"DeepSeek", "Qwen", "ReasonFlux"})
        # Position 1 detects (1, 1, 0). Position 2 detects (0, 1/2, 1).
        self.assertEqual((pair["azr_rate"], pair["competitor_rate"]), (F(2, 3), F(1, 2)))
        self.assertEqual(pair["azr_minus_competitor_pp"], F(50, 3))
        self.assertIsNone(pair["refitted_deletion_range_pp"])
        self.assertIsNone(result["average"]["refitted_deletion_range_pp"])

    def test_partial_and_complete_gini_ties_with_multiple_voters(self):
        # Only position 1 can be visible. AZR ties on 0 and 2, Seed on 0, 2 and 3.
        rows = task(panel("0000", "1010"), panel("0000", "1011"), target="0010")
        result = study.analyze({"q": rows})
        pair = result["comparisons"]["Seed"]
        self.assertEqual((pair["azr_rate"], pair["competitor_rate"]), (F(1, 2), F(1, 3)))
        self.assertEqual(result["source_rates"]["Seed"], dict(multiple_voters=1, nonuniform=0))
        for indicator, active in (("multiple_voters", "both"), ("nonuniform", "azr_only")):
            for name, term in pair["groups"][indicator].items():
                self.assertEqual(term["frequency"], int(name == active))
                self.assertEqual(term["contribution_pp"], F(50, 3) if name == active else 0)

    def test_fifth_model_can_exclude_a_mask_or_whole_task(self):
        rows = task(panel("010"), panel("010"))
        excluded = dict(rows, ReasonFlux=panel("000", "111"))
        partial = dict(rows, ReasonFlux=panel("011"))
        result = study.analyze({"excluded": excluded, "partial": partial})
        self.assertEqual((result["aligned"], result["tasks"], result["masks"]), (2, 1, 1))
        self.assertEqual(result["comparisons"]["ReasonFlux"]["azr_rate"], F(1, 2))
        self.assertIsNone(study.analyze({"q": excluded})["average"])
        with self.assertRaises(ValueError):
            study.analyze({"q": {s: v for s, v in rows.items() if s != "ReasonFlux"}})

    def test_additive_terms_retain_zeroes_outside_group_and_equal_task_weights(self):
        result = study.analyze(examples())
        pair = result["comparisons"]["Seed"]
        self.assertEqual((result["tasks"], result["masks"]), (3, 4))
        self.assertEqual((pair["azr_rate"], pair["competitor_rate"]), (F(7, 12), F(2, 3)))
        self.assertEqual(pair["azr_minus_competitor_pp"], F(-25, 3))
        self.assertEqual(result["source_rates"]["AZR"]["multiple_voters"], F(1, 2))
        self.assertEqual(result["source_rates"]["Seed"]["nonuniform"], F(1, 3))
        # First task contributes two masks with differences -1 and -1/2.
        # The two single-mask tasks contribute +1/2 and zero respectively.
        expected = {"both": (F(1, 6), F(-50, 3)), "competitor_only": (F(1, 6), F(-25, 3)),
                    "azr_only": (F(1, 3), F(50, 3)), "neither": (F(1, 3), F(0))}
        for terms in pair["groups"].values():
            self.assertEqual({name: (v["frequency"], v["contribution_pp"])
                              for name, v in terms.items()}, expected)
            self.assertTrue(all(v["mask_comparisons"] == 1 for v in terms.values()))

    def test_competitor_average_and_whole_task_deletions(self):
        rows = examples()
        result = study.analyze(rows)
        average, pairs = result["average"], result["comparisons"]
        for key in ("azr_rate", "competitor_rate", "azr_minus_competitor_pp"):
            self.assertEqual(average[key], mean(p[key] for p in pairs.values()))
        for indicator, groups in average["groups"].items():
            self.assertEqual(sum(g["mask_comparisons"] for g in groups.values()), 16)
            for group, term in groups.items():
                for key in ("frequency", "contribution_pp"):
                    self.assertEqual(term[key], mean(p["groups"][indicator][group][key]
                                                     for p in pairs.values()))
        deletions = [study.analyze({q: task for q, task in rows.items() if q != omit})
                     for omit in rows]
        for c, pair in dict(pairs, average=average).items():
            reduced = [r["average"] if c == "average" else r["comparisons"][c] for r in deletions]
            values = [r["azr_minus_competitor_pp"] for r in reduced]
            self.assertEqual(pair["refitted_deletion_range_pp"], dict(min=min(values), max=max(values)))

    def test_check_rejects_missing_and_stale_json_without_writing(self):
        report = {"example": study.analyze(examples())}
        with patch.object(study, "run", return_value=report), patch.object(study, "OUT") as out, \
                patch("builtins.print"), patch("sys.stderr"):
            study.main([])
            payload = out.write_bytes.call_args.args[0]
            pair = json.loads(payload)["example"]["comparisons"]["Seed"]
            self.assertEqual(pair["azr_rate"], "7/12")
            out.is_file.return_value = True
            out.read_bytes.return_value = payload
            study.main(["--check"])
            out.read_bytes.return_value = payload.replace(b"7/12", b"8/12")
            with self.assertRaises(SystemExit):
                study.main(["--check"])
            out.is_file.return_value = False
            with self.assertRaises(SystemExit):
                study.main(["--check"])
            out.write_bytes.assert_called_once()
