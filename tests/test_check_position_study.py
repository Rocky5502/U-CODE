"""Hand-scored position policies and exact comparisons with the offline study."""

from fractions import Fraction as F
import json
import unittest

from scripts import check_position_study as check


def task(*rows):
    return dict(m=len(rows[0]), partitions=rows)


class PositionPolicyTests(unittest.TestCase):
    def test_problem_weighting_reverses_the_pooled_winner(self):
        a = task([0, 1, 1, 1], [0, 1, 2, 1])
        b = task([0, 0, 1, 0], [0, 0, 2, 0])
        pairs = [("a", a, task([0, 1, 0, 0])),
                 ("b", b, task([0, 0, 1, 0])),
                 ("c", b, task([0, 0, 1, 0]))]
        result = check.recompute(iter(pairs), 1)
        # For mask 0, A puts one unit on index 1. B and C put only 1/3
        # each on index 2. Pooling masks would choose index 2 by two to one.
        self.assertEqual((result["tasks"], result["masks"]), (3, 7))
        self.assertEqual(result["oracle_actions"], {"0": [1], "1": [2], "3": [2]})
        self.assertEqual(result["rates"], dict(gini=F(2, 3), uniform=F(1, 3),
                                               oracle=F(7, 9), learned=F(4, 9)))
        self.assertEqual(result["details"]["a"]["learned"], 0)
        self.assertEqual(result["details"]["b"]["learned"], F(2, 3))
        self.assertEqual(result["refitted_deletion_range"], dict(min=F(-1, 3), max=0))

    def test_three_visible_keep_original_indices_and_distinct_behaviors(self):
        # Only 0,2,4 can be shown. The four unique voters disagree on 4,5,5
        # pairs at 1,3,5. Counting the first row twice would break the tie.
        source = task([0, 1, 0, 1, 0, 1], [0, 1, 0, 1, 0, 1],
                      [0, 1, 0, 1, 0, 2], [0, 2, 0, 2, 0, 3], [0, 2, 0, 3, 0, 3])
        target = task([0, 0, 0, 1, 0, 0], [0, 0, 0, 2, 0, 0],
                      [0, 1, 0, 0, 0, 1], [0, 1, 0, 0, 0, 1],
                      [0, 0, 0, 0, 0, 0], [0, 0, 1, 0, 0, 0])
        result = check.recompute([("q", source, target)], 3)
        self.assertEqual(result["masks"], 1)
        self.assertEqual(result["oracle_actions"], {"0,2,4": [3]})
        self.assertEqual(result["rates"], dict(gini=F(1, 2), uniform=F(4, 9),
                                               oracle=F(2, 3), learned=F(4, 9)))
        self.assertIsNone(result["refitted_deletion_range"])

    def test_exact_source_votes_and_targets_are_averaged_within_masks(self):
        source = task([0, 0, 0], [0, 1, 0])
        target = task([0, 1, 0], [0, 1, 1])
        result = check.recompute([("q", source, target)], 1)
        # Uniform hits 3/4 with test 0 shown, 1/2 with test 2 shown.
        self.assertEqual(result["rates"], dict(gini=1, uniform=F(5, 8),
                                               oracle=1, learned=F(5, 8)))

    def test_optimal_tie_and_held_out_training_tie(self):
        source = task([0, 1, 1])
        pairs = [("a", source, task([0, 1, 0])), ("b", source, task([0, 0, 1]))]
        result = check.recompute(pairs, 1)
        self.assertEqual(result["oracle_actions"], {"0": [1, 2]})
        self.assertEqual(result["details"]["a"]["oracle"], F(1, 2))
        self.assertEqual(result["rates"]["learned"], 0)
        # Holding out A or C leaves a tie. Holding out B predicts index 1.
        result = check.recompute(pairs + [("c", source, task([0, 1, 0]))], 1)
        self.assertEqual(result["rates"]["learned"], F(1, 3))
        self.assertEqual(result["rates"]["gini"], F(1, 2))

    def test_empty_and_invalid_pairs(self):
        a, b = task([1, 1, 1]), task([0, 0, 0])
        result = check.recompute([("a", a, task([0, 1, 0])), ("b", b, b)], 1)
        self.assertEqual((result["tasks"], result["masks"]), (0, 0))
        self.assertEqual(result["rates"], dict.fromkeys(check.RATES))
        wide = task([0] * 4)
        for pairs, size in (([("a", a, b)] * 2, 1), ([("a", a, wide)], 1),
                            ([("a", a, b), ("b", wide, wide)], 1),
                            ([("a", a, b)], 2), ([], 0),
                            ([("a", a, task([1, 2, 3], [0]))], 1)):
            with self.subTest(pairs=pairs, size=size), self.assertRaises(ValueError):
                check.recompute(pairs, size)


class OfflinePositionTests(unittest.TestCase):
    def test_matching_requires_unique_problem_full_tests_and_order(self):
        left, right = task([0, 1, 1]), task([0, 0, 1])

        def record(q, prefix, tests="tests", order="order"):
            return dict(task_hash=q, test_hash=tests, prefix=prefix), order

        first = [record(q, left) for q in "abcd"] + [({"task_hash": "d"}, None)]
        second = [record("d", right), record("c", right, order="other"),
                  record("b", right, tests="other"), record("a", right)]
        self.assertEqual(check.ordered_pairs(first, second), [("a", left, right)])

    def test_rejects_unbound_or_missing_order_keys(self):
        orders = json.loads((check.DATA / "test_order.json").read_bytes())["files"]["Seed"]
        name = "CodeContests_00.json"
        for change in (dict(partition_sha256="0" * 64), dict(keys=[]),
                       dict(keys=[None] * len(orders[name]["keys"]))):
            with self.subTest(field=next(iter(change))), self.assertRaises(ValueError):
                check.load_model(check.DATA, "Seed", orders | {name: orders[name] | change})

    def test_rejects_changed_results_even_when_aggregate_rates_match(self):
        pair = ("q", task([0, 1, 1]), task([0, 0, 1]))
        expected = check.recompute([pair], 1)
        report = json.loads(json.dumps(expected, default=str))
        check.check_frame(expected, report)
        for part, key, wrong in ((report["details"]["q"], "learned", "0"),
                                 (report["details"]["q"], "masks", True),
                                 (report["oracle_actions"], "0", [1]),
                                 (report["rates"], "gini", 0.5),
                                 (report, "refitted_deletion_range", {})):
            original = part[key]
            part[key] = wrong
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                check.check_frame(expected, report)
            part[key] = original

    def test_all_eight_cases_from_bundled_data(self):
        from scripts import position_study
        report = json.loads(json.dumps(position_study.run(), default=str))
        results = check.verify(report)
        counts = {(name, direction, k): (row["tasks"], row["masks"])
                  for (name, direction, k), row in results.items()}
        self.assertEqual(counts, {
            ("CodeContests", "Seed_to_DeepSeek", 1): (117, 447),
            ("CodeContests", "Seed_to_DeepSeek", 3): (63, 1180),
            ("CodeContests", "DeepSeek_to_Seed", 1): (130, 492),
            ("CodeContests", "DeepSeek_to_Seed", 3): (69, 1218),
            ("LiveCodeBench", "Seed_to_DeepSeek", 1): (218, 1088),
            ("LiveCodeBench", "Seed_to_DeepSeek", 3): (167, 3371),
            ("LiveCodeBench", "DeepSeek_to_Seed", 1): (246, 1233),
            ("LiveCodeBench", "DeepSeek_to_Seed", 3): (193, 3875),
        })
        del report["LiveCodeBench"]["DeepSeek_to_Seed"]["3"]
        with self.assertRaisesRegex(ValueError, "LiveCodeBench.DeepSeek_to_Seed"):
            check.verify(report)


if __name__ == "__main__":
    unittest.main()
