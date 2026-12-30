from fractions import Fraction as F
from unittest import TestCase
from scripts import balanced_donors


class BalancedDonorsTests(TestCase):
    def test_nonuniform_marginals_and_zero_self_mass(self):
        weights={0:3,1:2,2:2,3:1,4:1,5:1}
        transition=balanced_donors.transport(weights)
        for target,w in weights.items():
            self.assertNotIn(target,transition[target])
            self.assertEqual(sum(weights[k]*q.get(target,0) for k,q in transition.items()),w)
            self.assertTrue(all(x>0 for x in transition[target].values()))
        for k,row in transition.items():
            for key,val in row.items():
                self.assertGreaterEqual(val,F(weights[key],sum(weights.values())))
                self.assertEqual(val*weights[k],transition[key][k]*weights[key])

    def test_impassable_and_exactly_half(self):
        with self.assertRaises(ValueError):
            balanced_donors.transport({"a":5,"b":1,"c":1})
        self.assertEqual(balanced_donors.transport({0:1,1:1}),{0:{1:1},1:{0:1}})
