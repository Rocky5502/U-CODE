"""Independent enumeration of matched changes with two questions left."""
from fractions import Fraction as F
from itertools import combinations, product
from statistics import mean
import unittest
from scripts import mbpp_balance as study


def gains(rows, answers):
    scores = [sum(a!=b for a,b in combinations(col, 2)) for col in zip(*rows)]
    return mean(F(answers[i]) for i,s in enumerate(scores) if s==max(scores))


class BalanceTests(unittest.TestCase):
    def test_all_ternary_panels(self):
        truth=(0,0)
        vectors=list(product(range(3),repeat=2))[1:]
        for n in range(3,len(vectors)+1):
            for wrong in combinations(vectors,n):
                group,x=study.panel(wrong,truth)
                change=[]
                for h in wrong:
                    votes=tuple(w for w in wrong if w!=h)
                    failed=tuple(int(j!=0) for j in h)
                    change.append(gains(votes+(truth,),failed)-gains(votes,failed))
                self.assertEqual(x['held'],mean(change))
                if group=='equal':
                    self.assertLessEqual(max(change),0)
                    self.assertEqual(x['protected'],0)

    def test_reduced_assertions(self):
        import json
        data = json.loads((study.mb.DATA / 'cases.json').read_bytes())
        z=study.analyze(data)
        self.assertEqual((z['tasks'],z['masks']),(269,634))
        self.assertEqual(z['groups']['equal']['masks'],291)
        self.assertEqual(z['held_out'],F(-3762183619,64656872280))
        self.assertGreater(z['groups']['unequal']['contribution']['held'],0)
