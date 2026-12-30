"""Cross-check the fast path by forming full panels and enumerating pairs."""
import itertools
import unittest
from fractions import Fraction as F
from statistics import mean
from scripts import voter_swap as swap


def brute(rows, truth, held, retained=False):
    def detect(votes, scored):
        gains = [sum(a[i]!=b[i] for a,b in itertools.combinations(votes,2))
                 for i in range(len(truth))]
        return mean(F(row[i]!=truth[i]) for i, g in enumerate(gains)
                    if g == max(gains) for row in scored)
    before, after = [], []
    for h in rows if held else [None]:
        voters = tuple(r for r in rows if r != h)
        for decoy in voters:
            base = tuple(r for r in voters if r != decoy)
            scored = (h,) if held and not retained else base
            before.append(detect(voters, scored))
            after.append(detect(base+(truth,), scored))
    return mean(before), mean(after)


class SwapTests(unittest.TestCase):
    def test_binary_width_three_separately_for_each_replacement(self):
        choices = tuple(v for v in itertools.product(range(2),repeat=5) if 1 <= sum(v) <= 2)
        truth = (0,)*5
        tested = 0
        for group in itertools.combinations(choices,3):
            for retained in itertools.combinations(group,2):
                hits = tuple(map(sum,zip(*retained)))
                old = swap.rate(swap.split(group),hits,2)
                new = swap.rate(swap.split(retained+(truth,)),hits,2)
                self.assertGreaterEqual(new,old)
                tested += 1
        self.assertEqual(tested,1365)

    def test_direct_enumeration(self):
        rows = list(itertools.product(range(2), repeat=3))
        for n in [3,4,5,6]:
            for wrong in itertools.combinations(rows[1:], n):
                for held in [True,False]:
                    expected = brute(wrong,rows[0],held)
                    answer = swap.compare(wrong,rows[0],held)
                    self.assertEqual(expected,(answer['wrong_vote'],answer['correct_vote']))
                    self.assertEqual(answer,swap.compare(wrong[::-1],rows[0],held))
                    if held:
                        self.assertEqual(brute(wrong,rows[0],held,True),
                            (answer['member_wrong_vote'],answer['member_correct_vote']))

    def test_multivalued(self):
        wrong = ('201', '011','111','112','110')
        for held in [False,True]:
            d = swap.compare(wrong,'000',held)
            self.assertEqual(brute(wrong,'000',held),(d['wrong_vote'], d['correct_vote']))

    def test_reversal(self):
        d = swap.compare(('011','101','110','111'),'000',False)
        self.assertEqual((d['wrong_vote'],d['correct_vote']),(F(3,4),F(2,3)))

    def test_invalid(self):
        for rows in [('11',), ('11','11'), ('11','00'), ('11','1')]:
            with self.assertRaises(ValueError):
                swap.compare(rows,'00',False)
        with self.assertRaises(ValueError):
            swap.compare(('11','10'),'00',True)
