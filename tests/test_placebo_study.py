"""Small exact counterexamples for the different-problem negative control."""

from fractions import Fraction as F
import unittest

from scripts import common_support
from scripts import placebo_study as study


def panel(*rows):
    return {"m": len(rows[0]), "partitions": [list(map(int, r)) for r in rows]}


def task(a, b):
    return {"a": panel(a), "b": panel(b)}


class PlaceboTests(unittest.TestCase):
    def test_all_five_required_and_all_twenty_directions_equally_weighted(self):
        q = {s: panel("010" if s in "abc" else "001") for s in "abcde"}
        r = {s: panel("001" if s in "abc" else "010") for s in "abcde"}
        report = study.analyze({"q": q, "r": r, "missing": dict(q, e=panel("000"))})
        self.assertEqual(set(report["details"]), {"q", "r"})
        # Eight ordered pairs share the same failing index, twelve differ.
        self.assertEqual(report["rates"]["same_problem_inserted"], F(8, 20))
        self.assertEqual(report["rates"]["placebo_inserted"], F(12, 20))

    def test_distinct_donor_preserves_source_and_excludes_same_model_target(self):
        # Only index 0 is shared. Each own source fails exactly where the
        # other model passes. Swapping problems reverses this for both sources.
        q = task("010", "001")
        r = {"a": panel("001", "000", "001", "000"), "b": panel("010")}
        report = study.analyze({"q": q, "r": r})
        self.assertEqual(report["details"]["q"], dict(
            masks=1, uniform=F(1, 2), same_problem_removed=F(1, 2),
            same_problem_inserted=0, same_problem_observed=F(1, 2),
            placebo_removed=F(1, 2), placebo_inserted=1, placebo_observed=F(3, 4)))
        self.assertEqual(report["details"]["r"]["placebo_observed"], F(1, 2))
        self.assertEqual(report["effects"]["same_minus_placebo_insertion_gain"],
                         dict(mean=-1, positive=0, tied=0, negative=2))
        self.assertEqual(report["deletions_without_support"], 2)
        self.assertIsNone(report["refitted_ranges"]["placebo_inserted_minus_removed"])

    def test_donors_get_equal_weight_even_when_their_choices_tie(self):
        # The first donor hits both targets. The second splits its vote
        # uniformly. Concatenating their tied actions would give 2/3.
        rows = {"recipient": task("010", "001"), "hit": task("001", "010"),
                "tie": task("011", "011")}
        result = study.analyze(rows)
        row = result["details"]["recipient"]
        self.assertEqual(row["placebo_inserted"], F(3, 4))
        self.assertEqual(row["placebo_removed"], F(1, 2))
        self.assertEqual(result["effects"]["placebo_inserted_minus_removed"],
                         dict(mean=F(1, 6), positive=2, tied=1, negative=0))

    def test_no_fallback_to_self_another_width_or_another_visible_index(self):
        rows = {"q": task("010", "001"), "other_index": task("100", "001"),
                "wider": task("0110", "0001"), "no_wrong": task("000", "011")}
        report = study.analyze(rows)
        self.assertEqual((report["aligned"], report["common_tasks"], report["common_masks"]),
                         (4, 3, 3))
        self.assertTrue(all(g["insufficient"] for g in report["support"]))
        self.assertEqual((report["tasks"], report["masks"]), (0, 0))
        self.assertIsNone(report["rates"])
        self.assertEqual(report["details"], {})
        self.assertIsNone(study.analyze({})["rates"])

    def test_refit_replaces_donor_distribution_after_deletion(self):
        rows = {"q": task("010", "001"), "copy": task("010", "001"),
                "reverse": task("001", "010")}
        report = study.analyze(rows)
        gain = "placebo_inserted_minus_removed"
        self.assertEqual(report["effects"][gain], dict(mean=F(1, 6), positive=1, tied=2, negative=0))
        # Dropping just the recipient's score would instead give [0, 1/4].
        self.assertEqual(report["refitted_ranges"][gain], [F(-1, 2), F(1, 2)])

    def test_reweight_when_one_mask_loses_its_last_donor(self):
        rows = {"both": task("001", "001"), "first": task("010", "001"),
                "reverse": task("001", "010"), "second": task("001", "100")}
        report = study.analyze(rows)
        self.assertEqual((report["tasks"], report["masks"]), (4, 5))
        self.assertEqual(report["details"]["both"]["masks"], 2)
        common = common_support.analyze(rows)
        for arm in ("removed", "inserted", "observed"):
            self.assertEqual(report["rates"]["same_problem_" + arm], common["rates"][arm])
        self.assertEqual(report["rates"]["uniform"], common["rates"]["uniform"])
        rebuilt = [study.analyze({k: v for k, v in rows.items() if k != drop}) for drop in rows]
        for name, bounds in report["refitted_ranges"].items():
            values = [result["effects"][name]["mean"] for result in rebuilt]
            self.assertEqual(bounds, [min(values), max(values)], name)

    def test_malformed_alignment_is_rejected_before_scoring(self):
        with self.assertRaisesRegex(ValueError, "inconsistent positions"):
            study.analyze({"x": task("000", "0000")})
        with self.assertRaisesRegex(ValueError, "different models"):
            study.analyze({"x": task("001", "010"), "y": {"a": panel("011")}})
