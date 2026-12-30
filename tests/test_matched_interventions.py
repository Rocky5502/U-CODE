"""Independent pair counts and exact weighting checks for the matched replay."""
from fractions import Fraction as F
from itertools import combinations, permutations, product
from statistics import mean
import unittest

from scripts import matched_interventions as study
from scripts import voter_swap


def enumerate_scores(wrong, truth):
    """Count unordered disagreements directly and score every maximizing input."""
    scores = {"common_member": {}, "held_out": {}}
    for h, j in permutations(wrong, 2):
        c = tuple(row for row in wrong if row not in (h, j))
        for arm, extra in (("original", (j,)), ("insertion", (j, truth)),
                           ("deletion", ()), ("replacement", (truth,))):
            splits = [sum(a != b for a, b in combinations(col, 2))
                      for col in zip(*(c + extra))]
            best = max(splits)
            for target, rows in (("held_out", (h,)), ("common_member", c)):
                score = mean(F(row[i] != truth[i]) for i, s in enumerate(splits)
                             if s == best for row in rows)
                scores[target].setdefault(arm, []).append(score)
    return {target: {a: mean(values) for a, values in arms.items()}
            for target, arms in scores.items()}


class MatchedTests(unittest.TestCase):
    def test_direct_enumeration(self):
        binary = tuple(product((0, 1), repeat=3))
        for n in range(3, 8):
            for wrong in combinations(binary[1:], n):
                result = study.compare(wrong, binary[0])
                self.assertEqual(result["ordered_choices"], n * (n - 1))
                self.assertEqual(result["rates"], enumerate_scores(wrong, binary[0]))
        wrong, truth = ("201", "011", "111", "112", "110"), "102"
        self.assertEqual(study.compare(wrong[::-1], truth)["rates"],
                         enumerate_scores(wrong, truth))

    def test_conditional_insertion_can_hurt_h(self):
        rates = study.conditional(("10", "11"), "01", "00")
        self.assertEqual(rates["common_member"], dict(original=F(1, 2), insertion=F(3, 4),
                                                     deletion=F(3, 4), replacement=1))
        self.assertEqual(rates["held_out"], dict(original=1, insertion=F(1, 2),
                                                deletion=F(1, 2), replacement=F(1, 4)))

    def test_deletion_to_one_voter_uses_every_input(self):
        rates = study.compare(("100", "010", "001"), "000")["rates"]
        self.assertEqual(rates["common_member"]["deletion"], F(1, 3))
        self.assertEqual(rates["held_out"]["deletion"], F(1, 3))
        self.assertEqual(rates["common_member"]["replacement"], 1)
        self.assertEqual(rates["held_out"]["replacement"], 0)

    def test_weights_widths_signs_and_deletion_ranges(self):
        narrow = ("001", "011", "101")
        wide = ("011", "101", "110", "111")
        panels = [("a", narrow, "000"), ("b", wide, "000"),
                  ("a", wide, "000"), ("c", ("100", "010", "001"), "000"),
                  ("excluded", ("100", "001"), "000")]
        groups = study.widths(iter(panels))
        result, wider = groups["all"], groups["wider"]
        self.assertEqual((result["tasks"], result["masks"], result["choices"],
                          result["conditional_checks"]), (3, 4, 36, 14))
        self.assertEqual(set(wider["details"]), {"a", "b"})
        self.assertEqual((wider["masks"], wider["choices"]), (2, 24))
        self.assertEqual(wider["rates"], enumerate_scores(wide, "000"))
        self.assertEqual(result["details"]["a"]["choices"], 18)
        # The two masks for a contribute equally despite six vs twelve pairs.
        deltas = [(F(2, 3) - F(1, 4)) / 2, F(-1, 4), F(0)]
        observed = result["effects"]["held_out"]["replacement"]
        self.assertEqual(observed["macro_mean"], mean(deltas))
        self.assertEqual([observed[k] for k in ("positive", "tied", "negative")], [1, 1, 1])
        remaining = list(map(mean, combinations(deltas, 2)))
        self.assertEqual(observed["leave_one_task_out_mean"],
                         {"min": min(remaining), "max": max(remaining)})

    def test_paths_and_paired_gap(self):
        panels = [("a", ("110", "120", "102", "220"), "000")]
        result = study.evaluate(panels)
        changes = result["details"]["a"]["effects"]
        self.assertEqual(changes["held_out"], {
            "insertion": F(1, 12), "deletion": F(-5, 36), "replacement": F(-1, 36),
            "insertion_after_deletion": F(1, 9), "deletion_after_insertion": F(-1, 9),
        })
        for effect, gap in changes["member_minus_held_out"].items():
            self.assertEqual(gap, changes["common_member"][effect] - changes["held_out"][effect])
        for values in changes.values():
            self.assertEqual(values["replacement"], values["deletion"] + values["insertion_after_deletion"])
            self.assertEqual(values["replacement"], values["insertion"] + values["deletion_after_insertion"])
        self.assertIsNone(result["effects"]["held_out"]["deletion"]["leave_one_task_out_mean"])

    def test_detects_task_mismatch_even_when_macro_rates_match(self):
        panels = [("a", ("100", "010", "001"), "000"),
                  ("b", ("001", "011", "101"), "000")]
        prior = voter_swap.evaluate(panels)["held_out"]
        result = study.evaluate(iter(panels))
        study.check_swap(result, prior)
        prior["tasks"]["a"], prior["tasks"]["b"] = prior["tasks"]["b"], prior["tasks"]["a"]
        with self.assertRaisesRegex(ArithmeticError, "task a"):
            study.check_swap(result, prior)

    def test_invalid_and_ineligible_panels(self):
        for wrong in (("01", "10"), ("01", "01", "10"), ("10", "00", "01"),
                      ("10", "01", "1")):
            with self.assertRaises(ValueError):
                study.compare(wrong, "00")
        empty = study.evaluate([("x", ("01", "10"), "00")])
        self.assertEqual(empty["tasks"], 0)
        self.assertIsNone(empty["rates"])
        self.assertIsNone(empty["effects"])
