import itertools
import unittest
from fractions import Fraction

from scripts import literal_control as lc


class LiteralControlTests(unittest.TestCase):
    def test_skip_dynamic_branches_and_untyped_values(self):
        source = """def check(candidate):
    assert candidate([1], -1) == True
    assert candidate([1], -1) == True
    assert candidate(x, -1) == False
    assert candidate([2], -1) == compute()
    if True:
        assert candidate([3], -1) == False
    assert candidate([True], -1) == True
    assert candidate([2], -1)
"""
        self.assertEqual(lc.extract(source), [([[1], -1], True)])

    def test_literal_conflict(self):
        with self.assertRaises(ValueError):
            lc.extract("def check(candidate):\n assert candidate(0)==1\n assert candidate(0)==2")

    def test_argmax_by_pairs(self):
        for rows in itertools.combinations(itertools.product(range(2), repeat=3), 3):
            votes = [sum(a[i] != b[i] for a,b in itertools.combinations(rows, 2))
                     for i in range(3)]
            self.assertEqual(lc.choose(rows), tuple(i for i in range(3) if votes[i] == max(votes)))

    def test_identities_and_fixed_scoring(self):
        wrong = ((1, 1, 0), (0, 1, 0), (0, 1, 1))
        rates = lc.compare(wrong, (0, 0, 0))
        self.assertEqual(rates['uniform'], Fraction(5, 9))
        self.assertEqual(rates['absent'], Fraction(1, 3))
        self.assertEqual(rates['present'], Fraction(5, 9))
        self.assertEqual(rates['ceiling'], 1)

    def test_no_reserved_task(self):
        dataset = lc.load_data()
        self.assertTrue(dataset['tasks'])
        for task in dataset["tasks"]:
            self.assertNotIn(task["id"], lc.RESERVED)
            self.assertGreaterEqual(len(task["cases"]), 5)
            self.assertEqual(len({len(lc.features(x)) for x, _ in task["cases"]}), 1)

    def test_report_and_counts(self):
        import json
        result = lc.run()
        saved = json.loads((lc.DATA / 'report.json').read_text())
        self.assertEqual(saved, json.loads(json.dumps(result, default=str)))
        all_masks = result['all_masks']
        self.assertEqual((all_masks['tasks'], all_masks['cases'], all_masks['masks']),
                         (52, 428, 6612))
        self.assertEqual((all_masks['wins'], all_masks['ties'], all_masks['losses']),
                         (12, 10, 16))

    def test_unique_optima_greedy_reversal(self):
        rows = ('001','022','023','111','211','311')
        def greedy(panel):
            pairs = list(itertools.combinations(panel, 2))
            chosen = []
            for _ in range(2):
                gains = [sum(a[i] != b[i] for a,b in pairs) for i in range(3)]
                self.assertEqual(gains.count(max(gains)), 1)
                i = gains.index(max(gains))
                chosen.append(i)
                pairs = [(a,b) for a,b in pairs if a[i] == b[i]]
            return chosen, sum(any(v[j] != '0' for j in chosen) for v in rows)
        self.assertEqual(greedy(rows), ([0,2],6))
        self.assertEqual(greedy(rows+('000',)), ([1,0],5))
