"""Independent permutation checks for deterministic Gini tie breaking."""
from fractions import Fraction
from itertools import permutations
import unittest

from scripts import tie_bounds as study
from synthetic_two_draw import ColumnCase


def score(tasks, unit, order):
    """Replay one order by directly counting disagreeing pairs of voters."""
    totals = {"natural": 0, "absent": 0, "present": 0}
    for task in tasks:
        count, hits = task[unit]
        if not count:
            continue
        for arm in totals:
            columns = task["votes"][arm]
            pairs = [sum(c * (sum(col) - c) for c in col) for col in columns]
            chosen = max(order, key=pairs.__getitem__)
            totals[arm] += hits[chosen]
    totals["present_minus_absent"] = totals["present"] - totals["absent"]
    return totals


class SmallOrderTests(unittest.TestCase):
    def check_all_orders(self, tasks, width):
        result = study.analyze(tasks, width)
        for unit in ("responses", "behaviors"):
            denominator = sum(task[unit][0] for task in tasks)
            self.assertEqual(result[unit]["denominator"], denominator)
            scores = {p: score(tasks, unit, p) for p in permutations(range(width))}
            for arm in scores[tuple(range(width))]:
                row = result[unit][arm]
                counts = [s[arm] for s in scores.values()]
                self.assertEqual(row["file_order"]["detections"], counts[0])
                self.assertEqual(Fraction(row["mean_rate_over_orders"]),
                                 Fraction(sum(counts), denominator * len(counts)))
                for key, expected in (("min", min(counts)), ("max", max(counts))):
                    endpoint = row[key]
                    self.assertEqual(endpoint["detections"], expected)
                    self.assertEqual(Fraction(endpoint["rate"]), Fraction(expected, denominator))
                    self.assertEqual(scores[tuple(endpoint["order"])][arm], expected)
        return result

    def test_opposing_zero_gain_ties_share_one_order(self):
        tasks = []
        for hits in ([1, 0], [0, 1]):
            tasks.append({
                "responses": [1, hits], "behaviors": [1, hits],
                "votes": {"natural": [[1], [1]], "absent": [[1], [1]],
                          "present": [[1, 1] if h else [2] for h in hits]},
            })
        row = self.check_all_orders(tasks, 2)["behaviors"]
        # Either task alone could detect zero or one. Together they always detect one.
        for key in ("min", "max"):
            self.assertEqual(row["natural"][key]["detections"], 1)
            self.assertEqual(row["present_minus_absent"][key]["detections"], 1)

    def test_overlapping_ties_and_paired_cancellation(self):
        first = {
            "responses": [4, [3, 1, 1, 0]], "behaviors": [2, [1, 1, 1, 0]],
            "votes": {"natural": [[1, 1], [1, 1], [1, 1], [2]],
                      "absent": [[1, 1], [1, 1], [1, 1], [2]],
                      "present": [[1, 2], [1, 2], [1, 2], [3]]},
        }
        second = {
            "responses": [5, [0, 5, 2, 3]], "behaviors": [2, [0, 2, 1, 1]],
            "votes": {"natural": [[3], [1, 1, 1], [1, 2], [1, 2]],
                      "absent": [[2], [1, 1], [1, 1], [1, 1]],
                      "present": [[3], [1, 1, 1], [1, 2], [1, 2]]},
        }
        row = self.check_all_orders([first, second], 4)["responses"]
        # The first task contributes the same variable count to both arms.
        delta = row["present_minus_absent"]
        self.assertEqual((delta["min"]["detections"], delta["max"]["detections"]), (0, 3))
        self.assertLess(row["present"]["min"]["detections"] - row["absent"]["max"]["detections"], 0)

    def test_empty_and_exact_only_committees(self):
        tasks = [{"votes": {"natural": natural, "absent": [], "present": []},
                  "responses": [0, [0, 0]], "behaviors": [0, [0, 0]]}
                 for natural in ([], [[1], [1]])]
        row = study.analyze(tasks, 2)["responses"]
        self.assertEqual(row["denominator"], 0)
        self.assertIsNone(row["natural"]["min"]["rate"])
        self.assertIsNone(row["present_minus_absent"]["mean_rate_over_orders"])

    def test_invalid_votes_and_counts(self):
        for columns in ([[1]], [[1], [2]], [[1], [0, 1]], [[True], [1]]):
            with self.assertRaises(ValueError):
                study.gini_ties(columns, 2)
        task = {"votes": {arm: [[1], [1]] for arm in study.ARMS},
                "responses": [1, [2, 0]], "behaviors": [1, [1, 0]]}
        with self.assertRaises(ValueError):
            study.analyze([task], 2)
        task["responses"] = task["behaviors"]
        task["votes"]["present"] = []
        with self.assertRaises(ValueError):
            study.analyze([task], 2)


class TwoDrawOrderTests(ColumnCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.report = study.run()

    def test_denominators_and_natural_randomized_tie_rates(self):
        for name, responses, behaviors, rate in (
            ("draw_1", 7, 4, "25/98"),
            ("draw_2", 10, 6, "31/70"),
            ("pooled", 17, 9, "5/7"),
            ("both_draws", 17, 10, "87/238"),
        ):
            group = self.report["groups"][name]
            self.assertEqual(group["responses"]["denominator"], responses)
            self.assertEqual(group["behaviors"]["denominator"], behaviors)
            self.assertEqual(group["responses"]["natural"]["mean_rate_over_orders"], rate)

    def test_pooled_difference_requires_common_order(self):
        row = self.report["groups"]["pooled"]["responses"]
        # The split on t05 contributes the same one or three to both arms.
        # An order can rescue only one of the two unanimous errors on t03 and t07.
        self.assertEqual(row["present"]["min"]["detections"], 13)
        self.assertEqual(row["absent"]["max"]["detections"], 13)
        self.assertEqual(row["present_minus_absent"]["min"]["detections"], 2)
        self.assertEqual(row["present_minus_absent"]["max"]["detections"], 4)

    def test_every_endpoint_replays_on_its_full_order(self):
        counts = dict(self.counts, both_draws=self.counts["draw_1"] + self.counts["draw_2"])
        # Only columns 0 and 1 can split voters. Every permutation is
        # represented by its first column and the relative order of 0 and 1.
        # If either is first, both priorities give the same result.
        orders = [tuple(dict.fromkeys((first, *pair, *range(14))))
                  for first in range(14) for pair in ((0, 1), (1, 0))]
        for name, tasks in counts.items():
            group = self.report["groups"][name]
            self.assertEqual(group["committees"], len(tasks))
            for unit in ("responses", "behaviors"):
                row = group[unit]
                scores = [score(tasks, unit, order) for order in orders]
                for arm in ("natural", "absent", "present", "present_minus_absent"):
                    totals = [s[arm] for s in scores]
                    self.assertEqual(Fraction(row[arm]["mean_rate_over_orders"]),
                                     Fraction(sum(totals), len(orders) * row["denominator"]))
                    self.assertEqual(row[arm]["file_order"]["detections"], totals[0])
                    for key in ("min", "max"):
                        with self.subTest(group=name, unit=unit, arm=arm, bound=key):
                            endpoint = row[arm][key]
                            order = endpoint["order"]
                            self.assertEqual(sorted(order), list(range(14)))
                            total = score(tasks, unit, order)[arm]
                            self.assertEqual(total, min(totals) if key == "min" else max(totals))
                            self.assertEqual(endpoint["detections"], total)
                            self.assertEqual(Fraction(endpoint["rate"]),
                                             Fraction(total, row["denominator"]))
