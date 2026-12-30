import unittest
from fractions import Fraction
from scripts import matched_benchmarks as matched


class MatchedTests(unittest.TestCase):
    def record(self,key):
        return dict(task_hash=key,test_hash=key,normalized=key,excluded='unequal_lengths',m=10,
                    prefix=dict(m=8,attempted=16,rejected={},partitions=[
                        [0,0,0,0,0,1,0,0],[0,0,0,0,0,0,1,0],[0,0,0,0,0,0,0,1]]))

    def test_pair_keys(self):
        first=[self.record(k) for k in 'abcdef']
        second=[self.record(k) for k in 'abcdef']
        second[1]['test_hash']='x'
        second[2]['task_hash']='y'
        second[3].pop('prefix')
        second[4]['prefix']['partitions']=[]
        second.append(self.record('f'))
        result=matched.match(first,second)
        self.assertEqual(result['paired_problems'],2)
        self.assertEqual(result['insertion']['n'],1)
        self.assertEqual(result['replacement']['n'],1)
        self.assertEqual(result['replacement']['Seed']['nonvoter_gain']['macro_mean'],0)
        # Two distinct one-point errors split two columns. After the swap
        # only the remaining member's error splits, moving from 1/2 to 1.
        self.assertEqual(result['replacement']['DeepSeek']['common_member_gain']['macro_mean'],
                         Fraction(1,2))

    def test_unmatched(self):
        r=matched.match([self.record('a')],[self.record('b')])
        self.assertEqual(r['replacement'],{'n':0})
        self.assertEqual(r['insertion'],{'n':0})

    def test_intersection(self):
        a,b=self.record('a'),self.record('a')
        b['prefix']['partitions']=b['prefix']['partitions'][:2]
        r=matched.match([a],[b])
        self.assertEqual(r['replacement']['n'],0)
        self.assertEqual(r['insertion']['n'],1)
        self.assertIsInstance(r['insertion']['DeepSeek']['gain']['macro_mean'],Fraction)
