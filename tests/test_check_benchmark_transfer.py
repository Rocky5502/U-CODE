"""Hand-scored transfer examples and offline integrity checks."""

from fractions import Fraction as F
from hashlib import sha256
import json
import unittest

from scripts import check_benchmark_transfer as check


def record(question, *rows, tests="tests", order="order"):
    return (dict(task_hash=question, test_hash=tests,
                 prefix=dict(m=len(rows[0]), partitions=rows)), order)


SEED = ([0, 1, 0, 0], [0, 1, 1, 0])
NOVEL = [0, 0, 2, 8]
SHARED = [0, 7, 0, 0]


class TransferTests(unittest.TestCase):
    def test_different_wrong_classes_and_tied_maxima(self):
        # The three positions split 4, 5 and 5 of the six unordered pairs.
        votes = [(1, 0, 1), (1, 0, 2), (2, 1, 3), (2, 2, 3)]
        self.assertEqual(check.best_queries(votes, range(3)), [1, 2])

    def test_mask_restriction_and_reversed_direction(self):
        a = record("a", *SEED, SEED[0], [0] * 4)
        b = record("a", NOVEL, SHARED, NOVEL, [0] * 4)
        directions = check.recompute([a], [b])["directions"]
        forward = directions["Seed_to_DeepSeek"]
        # Revealing column 3 leaves only the shared target. Revealing column 0
        # leaves both. Replacement shifts 3/4 of the query mass from 2 to 1.
        for scope, masks, targets, gain, uniform in (
                ("all", 2, 3, F(3, 8), F(5, 12)),
                ("same_masks", 1, 2, 0, F(1, 2)),
                ("disjoint", 1, 1, F(-3, 4), F(2, 3))):
            row = forward[scope]
            self.assertEqual((row["masks"], row["target_occurrences"], row["replacements"]),
                             (masks, targets, 2 * masks))
            self.assertEqual((row["source_before"], row["source_after"]), (F(1, 2), 1))
            self.assertEqual(row["target_uniform"], uniform)
            self.assertEqual(row["target_gain"]["macro_mean"], gain)
            self.assertEqual(row["gap"]["macro_mean"], F(1, 2) - gain)
        reverse = directions["DeepSeek_to_Seed"]["all"]
        self.assertEqual(reverse["masks"], 1)
        self.assertEqual(reverse["target_gain"]["macro_mean"], F(1, 8))

    def test_equal_task_weights_and_signs(self):
        result = check.recompute([record("a", *SEED), record("b", *SEED)],
                                 [record("b", NOVEL), record("a", NOVEL, SHARED)])
        row = result["directions"]["Seed_to_DeepSeek"]["all"]
        self.assertEqual((row["tasks"], row["masks"]), (2, 3))
        gain = row["target_gain"]
        self.assertEqual(gain["macro_mean"], F(-3, 16))
        self.assertEqual((gain["positive"], gain["tied"], gain["negative"]), (1, 0, 1))
        self.assertEqual(gain["leave_one_task_out_mean"], dict(min=F(-3, 4), max=F(3, 8)))

    def test_match_requires_unique_question_full_tests_and_order(self):
        a = [record(q, *SEED) for q in "abcd"] + [({"task_hash": "d"}, None)]
        b = [record("a", SHARED), record("b", NOVEL, tests="other"),
             record("c", NOVEL, order="other"), record("d", NOVEL)]
        report = check.recompute(a, b)
        self.assertEqual(report["matched"], 1)
        scopes = report["directions"]["Seed_to_DeepSeek"]
        self.assertEqual(scopes["all"]["details"][0]["question"], "a")
        for scope in ("same_masks", "disjoint"):
            self.assertEqual(scopes[scope]["tasks"], 0)
            self.assertIsNone(scopes[scope]["target_gain"])

    def test_rejects_incorrect_order_binding_or_missing_key(self):
        source = dict(dataset="CodeContests", chunk=0)
        prefix = dict(m=8, attempted=16, partitions=[[0] * 8], rejected={"missing": 15})
        task = dict(task_hash="a" * 64, test_hash="b" * 64, prefix=prefix)
        data = json.dumps(dict(source=source, revision=check.REVISION, tasks=[task])).encode()
        order = dict(source=source, partition_sha256=sha256(data).hexdigest(), keys=["c" * 64])
        self.assertEqual(check.checked_records(data, order, source), [(task, "c" * 64)])
        for changed in (dict(keys=[]), dict(keys=[None]), dict(partition_sha256="d" * 64)):
            with self.assertRaises(ValueError):
                check.checked_records(data, order | changed, source)

    def test_report_rejects_wrong_sign_float_and_swapped_directions(self):
        expected = check.recompute([record("a", *SEED)], [record("a", NOVEL)])
        report = json.loads(json.dumps(expected, default=str))
        check.check_report(expected, report, "CodeContests")
        directions = report["directions"]
        row = directions["Seed_to_DeepSeek"]["all"]
        for section, key, wrong in ((row["target_gain"], "negative", 0),
                                    (row["details"][0], "target_after", 0.25),
                                    (directions, "Seed_to_DeepSeek", directions["DeepSeek_to_Seed"])):
            original = section[key]
            section[key] = wrong
            with self.assertRaisesRegex(ValueError, key):
                check.check_report(expected, report, "CodeContests")
            section[key] = original


if __name__ == "__main__":
    unittest.main()
