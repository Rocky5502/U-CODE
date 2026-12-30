"""Check a batch distribution against independently enumerated pair and error counts."""
from fractions import Fraction as F
import unittest
from scripts import run_batch_frontier as batch


class BatchTests(unittest.TestCase):
    def test_same_marginals_different_observations(self):
        rows = batch.compare(14, 2, F(1, 2))
        expected = {
            "separation": (F(15, 7), F(9, 7)),
            "mixture": (F(162, 91), F(245, 182)),
            "detection": (F(12, 7), F(19, 14)),
        }
        for name, (pairs, wrong) in expected.items():
            self.assertEqual(rows[name]["pairs"], pairs)
            self.assertEqual(rows[name]["worst_detected"], wrong)
            self.assertEqual(rows[name]["min_inclusion"], F(1, 14))
            self.assertEqual(rows[name]["max_inclusion"], F(4, 7))

    def test_distinct_budgets_and_floor_endpoints(self):
        for m in range(3, 9):
            for k in range(1, m):
                for floor in (F(0), F(1, 2), F(1)):
                    with self.subTest(m=m, k=k, floor=floor):
                        rows = batch.compare(m,k,floor)
                        a, b, c = (rows[key] for key in ("separation", "mixture", "detection"))
                        self.assertGreaterEqual(a["pairs"], b["pairs"])
                        self.assertGreaterEqual(b["pairs"], c["pairs"])
                        self.assertLessEqual(a["worst_detected"], b["worst_detected"])
                        self.assertLessEqual(b["worst_detected"], c["worst_detected"])
                        self.assertEqual(a["min_inclusion"], floor*k/m)
                        if k == 1 or m-k == 1 or floor == 0:
                            self.assertEqual(a, c)

    def test_no_extra_queries_or_probability_loss(self):
        for policy in batch.POLICIES:
            probs = batch.design(7, 3, F(3,4), policy)
            self.assertEqual(sum(probs.values()), 1)
            self.assertTrue(all(len(set(q)) == len(q) == 3 and p > 0 for q,p in probs.items()))
            for i in range(7):
                self.assertEqual(sum(p for q,p in probs.items() if i in q),
                                 F(9,28) if i >= 3 else F(4,7))

    def test_invalid_design_is_rejected(self):
        for args in [(2,0,F(1)), (3,3,F(1)), (2,1,F(-1)), (3,1,F(3,2))]:
            with self.assertRaises(ValueError):
                batch.compare(*args)
        with self.assertRaises(ValueError):
            batch.design(4,2,F(1,2),"invalid")

    def test_binary_census_hides_labels_and_recovers_truth_present_control(self):
        rows = batch.binary_census()
        self.assertEqual(rows["present"]["support_sets"], 455)
        self.assertEqual(rows["absent"]["support_sets"], 1365)
        self.assertEqual(rows["present"]["uniform"], F(1,3))
        self.assertEqual(rows["absent"]["uniform"], F(1,3))
        self.assertEqual(round(float(rows["present"]["greedy"]), 4), 0.6117)
        self.assertEqual(round(float(rows["present"]["guarded"]), 4), 0.4725)
        self.assertEqual(rows["present"]["shared"], 0)
        self.assertEqual(rows["absent"]["shared"], 25)

if __name__ == "__main__":
    unittest.main()
