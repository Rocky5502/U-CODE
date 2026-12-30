"""Independent checks of literal screening, tie averages and problem weighting."""
from fractions import Fraction as F
from hashlib import sha256
from itertools import combinations, permutations, product
import json
from statistics import mean
import unittest

from scripts import mbpp_control as study


def enumerate_rates(wrong, truth):
    """Recount unordered splits directly and score individual rows."""
    values = {target: {} for target in ("held_out", "common_member")}
    for h, j in permutations(wrong, 2):
        c = tuple(v for v in wrong if v != h and v != j)
        for arm, voters in (("original", c + (j,)), ("insertion", c + (j, truth)),
                            ("replacement", c + (truth,)), ("deletion", c), ("uniform", ())):
            splits = [sum(a[i] != b[i] for a, b in combinations(voters, 2))
                      for i in range(len(truth))]
            for key, targets in (("held_out", (h,)), ("common_member", c)):
                score = mean(F(v[i] != truth[i]) for v in targets
                             for i, split in enumerate(splits) if split == max(splits))
                values[key].setdefault(arm, []).append(score)
    return {k: {arm: mean(v) for arm, v in d.items()} for k, d in values.items()}


class MbppControlTests(unittest.TestCase):
    def test_literal_types_and_syntax(self):
        parse = study.parse_assertion
        self.assertEqual(parse(" assert f(-1, +2, 'a', [0, -3]) == False "),
                         ("f", [-1, 2, "a", [0, -3]], False))
        self.assertEqual(parse("assert f([]) == -1"), ("f", [[]], -1))
        for entry in ("assert a.f(1) == 2", "assert f(x=1) == 2", "assert f(1) == g()",
                      "assert f(*[1]) == 2", "assert f() == 2", "assert f(x) == True",
                      "assert f(g()) == 1", "assert f([True]) == 1", "assert f(True) == 1",
                      "assert f([[]]) == 1", "assert f(1) == 1.0", "assert f(1) is True",
                      "assert f(2) == 2 == 2", "assert f(2) == 2, 'message'",
                      "assert 2 == f(2)", "assert f(1) == 1\ng()", "if x: assert f(0) == 0",
                      "assert f(1)", "assert f(1+2) == 3", "assert f("):
            with self.subTest(entry=entry):
                self.assertIsNone(parse(entry))

    def test_exclusion_rules_and_typed_conflict(self):
        tests = [f"assert f({n}) == {n}" for n in range(3)]
        self.assertEqual(study.extract(tests + tests + ["assert g(x) == 2"]),
                         ("included", [[[n], n] for n in range(3)]))
        for extra, reason in (("assert f(0) == False", "conflicting_labels"),
                              (tests[1], "fewer_than_three"),
                              ("assert f(2) == True", "mixed_signatures"),
                              ("assert f('2') == 2", "mixed_signatures"),
                              ("assert g(2) == 2", "multiple_callees")):
            self.assertEqual(study.extract(tests[:2] + [extra]), (reason, []))
        with self.assertRaisesRegex(ValueError, "digest"):
            study.build(b"unverified bytes")

    def test_all_ordered_pairs_and_zero_ties(self):
        binary = tuple(product((0, 1), repeat=3))
        for n in range(3, 6):
            for wrong in combinations(binary[1:], n):
                self.assertEqual(study.matched(wrong, binary[0]), enumerate_rates(wrong, binary[0]))
        rows = ((0, 1), (2, 0), (3, 1), (2, 1))
        self.assertEqual(study.matched(rows, (0, 0)), enumerate_rates(rows, (0, 0)))
        rates = study.matched(("01", "10", "11"), "00")
        self.assertEqual(rates, enumerate_rates(("01", "10", "11"), "00"))
        self.assertEqual(rates["held_out"]["original"], 1)
        # The common row 11 ties both positions. Each single-error target
        # therefore has detection 1/4 after averaging over the two removals.
        self.assertEqual(rates["held_out"]["replacement"], F(1, 2))
        self.assertEqual(rates["common_member"]["replacement"], 1)
        for invalid in (("01", "10"), ("01", "01", "10"), ("01", "10", "00")):
            with self.assertRaises(ValueError):
                study.matched(invalid, "00")

    def test_frozen_report_and_counts(self):
        data = json.loads((study.DATA / "cases.json").read_bytes())
        self.assertEqual(len(data["tasks"]), 424)
        for task in data["tasks"]:
            self.assertEqual(set(task), {"id", "cases"})
            cases = task["cases"]
            self.assertEqual(len({json.dumps(x) for x, _ in cases}), 3)
            self.assertEqual(len({(tuple(map(type, x)), type(y)) for x, y in cases}), 1)
        report = study.run(data)
        raw = study.serialize(report)
        self.assertEqual(sha256(raw).hexdigest(), (study.DATA / "report.sha256").read_text().split()[0])
        if study.OUT.is_file():
            self.assertEqual(raw, study.OUT.read_bytes())
        full = report["groups"]["full"]
        evaluation = report["groups"]["evaluation"]
        for root, totals in ((full, (424, 341, 360, 931, 324, 808, 269, 634, 151356)),
                             (evaluation, (226, 193, 189, 485, 172, 419, 143, 328, 73142))):
            self.assertEqual((root["problems"], root["empty"], root["all"]["problems"],
                              root["all"]["masks"], root["multiple"]["problems"],
                              root["multiple"]["masks"], root["matched"]["problems"],
                              root["matched"]["masks"], root["matched"]["pairs"]), totals)
            for name in ("all", "multiple", "matched"):
                for key in root[name].keys() & {"problems", "masks", "wrong", "pairs"}:
                    self.assertEqual(root[name][key], root["with_exact"][name][key]
                                     + root["without_exact"][name][key])
        matched = [t["matched"] for t in report["tasks"] if "matched" in t]
        for effect, expected_losses in (("insertion_minus_original", 71),
                                        ("replacement_minus_original", 105),
                                        ("replacement_minus_insertion", 112)):
            changes = [t["held_out"]["effects"][effect]["mean"] for t in matched]
            summary = full["matched"]["held_out"]["effects"][effect]
            self.assertEqual(summary["losses"], expected_losses)
            self.assertEqual(sum(c < 0 for c in changes), expected_losses)
            self.assertEqual(summary["mean"], mean(changes))
            self.assertNotEqual(summary["mean"], sum(c * t["pairs"] for c, t in zip(changes, matched))
                                / full["matched"]["pairs"])


if __name__ == "__main__":
    unittest.main()
