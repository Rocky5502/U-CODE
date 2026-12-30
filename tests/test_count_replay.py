import unittest
from fractions import Fraction

from scripts import count_replay as study
from synthetic_two_draw import ColumnCase


class PartitionTests(unittest.TestCase):
    def test_distinct_entropy_and_gini_optima(self):
        # The first two partitions both have entropy cost 256. Their sums
        # of squares are 20 and 16. Only the latter minimizes the modal count.
        columns = [[4, 1, 1, 1, 1], [2, 2, 2, 2]] + [[8]] * 12
        choices = study.freeze(columns)
        self.assertEqual(choices["entropy"], (0, 1))
        self.assertEqual(choices["gini"], (1,))
        self.assertEqual(choices["least_confidence"], (1,))

    def test_unanimous_fallback_and_zero_denominator(self):
        task = {"votes": {"natural": [[1]] * 14}, "responses": [3, [0, 3] + [0] * 12]}
        score = study.score([task], "natural", "responses")
        self.assertEqual(score["first"], 0)
        self.assertEqual(score["fallback"], Fraction(1, 14))
        self.assertEqual(score["gini"], Fraction(1, 14))
        self.assertEqual(score["ceiling"], 1)
        self.assertEqual(study.score([], "natural", "responses"), {"denominator": 0})

    def test_shared_errors_outside_the_tie(self):
        # Two distinct behaviors split the first two inputs and agree on
        # twelve wrong outputs. One behavior occurs twice among the responses.
        task = {
            "votes": {"natural": [[1, 1], [1, 1]] + [[2]] * 12},
            "responses": [3, [1, 2] + [3] * 12],
        }
        score = study.score([task], "natural", "responses")
        self.assertEqual(score["uniform"], Fraction(13, 14))
        self.assertEqual(score["gini"], Fraction(1, 2))
        self.assertEqual(score["guarded"], Fraction(5, 7))
        self.assertEqual(score["first"], Fraction(1, 3))
        self.assertEqual(score["fallback"], Fraction(1, 3))
        self.assertEqual(score["ceiling"], 1)

    def test_invalid_partitions_and_mismatches(self):
        for columns in ([[1]] * 13, [[2]] + [[1]] * 13, [[True]] * 14, [[1, 0]] * 14):
            with self.subTest(columns=columns), self.assertRaises(ValueError):
                study.freeze(columns)
        for votes, hits in (([], [0] * 14), ([[1]] * 14, [2] * 14), ([[1]] * 14, [1] * 13)):
            with self.assertRaises(ValueError):
                study.score([{"votes": {"natural": votes}, "responses": [1, hits]}],
                            "natural", "responses")


class CountReplayTests(ColumnCase):
    def test_natural_panels(self):
        result = study.run()
        self.assertEqual(set(result), {"draw_1", "draw_2", "pooled"})
        # Draw 1 detects 3/2 responses in the AAB tie and 4/14 from
        # unanimous errors. Pooling changes the first committee's winner.
        for name, n, rate, guarded in [
            ('draw_1', 7, '25/98', '8/49'),
            ('draw_2', 10, '31/70', '9/35'),
            ('pooled', 17, '5/7', '11/28'),
        ]:
            s = result[name]['natural']['responses']
            self.assertEqual(s['denominator'], n)
            self.assertEqual(s['uniform'], Fraction(1, 14))
            self.assertEqual(s['gini'], Fraction(rate))
            self.assertEqual(s['guarded'], Fraction(guarded))
            self.assertEqual(s['entropy'], s['gini'])
            self.assertEqual(s['least_confidence'], s['gini'])

    def test_insertion(self):
        report = study.run()
        for group, n, absent, present in (
            ("draw_1", 4, Fraction(2, 7), Fraction(3, 4)),
            ("draw_2", 6, Fraction(8, 21), 1),
            ("pooled", 9, Fraction(4, 7), Fraction(7, 9)),
        ):
            for arm, rate in (("absent", absent), ("present", present)):
                row = report[group][arm]["behaviors"]
                self.assertEqual(row["denominator"], n)
                self.assertEqual(row["gini"], rate)
                self.assertEqual(row["uniform"], Fraction(1, 14))

    def test_no_raw_fields(self):
        for group in study.load().values():
            self.assertEqual(len(group), 24)
            for t in group:
                self.assertEqual(set(t), {'task', 'responses', 'behaviors', 'votes'})
                for columns in t['votes'].values():
                    self.assertIn(len(columns), (0, 14))
                    self.assertTrue(all(c and all(type(n) is int and n > 0 for n in c)
                                        for c in columns))
