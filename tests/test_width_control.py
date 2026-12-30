from fractions import Fraction as F

from scripts import width_control as wc
from scripts.derive_column_counts import derive
from synthetic_two_draw import SnapshotCase


class WidthTests(SnapshotCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.report = wc.calculate()

    def test_draws_and_subsets(self):
        # Passing widths are 5,5,3,1,1 and 3,5,2,2,2,2. Repeated rows
        # occupy separate slots when counting the subsets of each width.
        expected = {
            "draw_1": [(5, 15), (3, 23), (3, 21), (2, 10), (2, 2)],
            "draw_2": [(6, 16), (6, 17), (2, 11), (1, 5), (1, 1)],
        }
        self.assertEqual(self.report.keys(), expected.keys())
        for group, tables in self.report.items():
            self.assertEqual(set(tables), set(range(1, 6)))
            for size, (eligible, subsets) in enumerate(expected[group], 1):
                rows = tables[size]
                self.assertEqual((rows["eligible"], rows["subsets"]), (eligible, subsets))
                self.assertEqual(rows["excluded"], 24 - eligible)
                self.assertTrue(0 <= rows["unanimous"] <= 1)
            self.assertEqual(tables[1]['unanimous'], 1)
            self.assertEqual(tables[1]['gain'], 0)
        self.assertIsNone(self.report["draw_2"][5]["gain"])

    def test_gain_averages_subsets_per_task_before_pooling(self):
        row = self.report["draw_1"][2]
        # AABTT yields AA, TT, two AB and six wrong/exact pairs.
        # AB detects one of two wrong responses. A wrong/exact pair catches one of one.
        self.assertEqual(row["by_task"], {
            "t01": (F(6, 5), F(51, 140), F(1, 5)),
            "t02": (0, 0, 1),
            "t05": (2, 0, 1),
        })
        self.assertEqual(row["unanimous"], F(11, 15))
        self.assertEqual(row["gain"], F(51, 448))
        self.assertCountEqual(row["leave_family_out"].values(), [0, F(17, 56)] + [F(51, 448)] * 10)

    def test_match_column_results(self):
        counts = derive()
        # Pooled AABTT + ACC has four distinct voters, but six wrong responses.
        first = counts["pooled"][0]
        self.assertEqual(first["responses"], [6, [5, 1] + [0] * 12])
        self.assertEqual(first["behaviors"], [3, [2, 1] + [0] * 12])
        with_truth = [[1, 1, 2], [1, 3]] + [[4]] * 12
        self.assertEqual(first["votes"], {
            "natural": with_truth,
            "absent": [[1, 1, 1], [1, 2]] + [[3]] * 12,
            "present": with_truth,
        })
        self.assertEqual(counts["draw_1"][1]["votes"],
                         {"natural": [[1]] * 14, "absent": [], "present": []})
        self.assertEqual(counts["draw_1"][2]["votes"],
                         {"natural": [], "absent": [], "present": []})
