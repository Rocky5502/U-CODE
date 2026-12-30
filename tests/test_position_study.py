"""Small examples with competing signals from position and source predictions."""
from fractions import Fraction as F
import unittest
from scripts import position_study as study


def task(*rows):
    return dict(m=len(rows[0]),partitions=[list(x) for x in rows])


class PositionTests(unittest.TestCase):
    def test_query_only_observes_agreement_and_hidden_source_classes(self):
        source=task([0,0,0],[0,1,0],[0,1,0])
        recoded=task([0,4,3],[0,7,3],[0,7,3])
        self.assertEqual(study.choices(source,(0,)),study.choices(recoded,(0,)))
        self.assertEqual(study.choices(source,(0,))['gini'],(1,))
        self.assertIsNone(study.choices(task([1,0,0]),(0,)))

    def test_uniform_ties_and_unknown_fallback(self):
        s=task([0,0,0])
        t=task([0,1,1],[0,1,0])
        r=study.analysis([('q',s,t)],1)
        self.assertEqual(r['masks'],2)
        self.assertEqual(r['rates']['uniform'],F(5,8))
        self.assertEqual(r['rates']['learned'],F(5,8))
        self.assertEqual(r['rates']['gini'],F(5,8))
        self.assertEqual(r['rates']['oracle'],1)
        self.assertEqual(r['differences']['oracle']['negative'],1)
        self.assertIsNone(r['refitted_deletion_range'])

    def test_every_position_only_rule_loses_to_a_task_specific_vote(self):
        # Both have one common visible mask. Exclude masks where the other
        # unobserved position would pass by using source rows wrong there.
        a=task([0,1,1],[0,4,1])
        b=task([0,3,3],[0,3,6])
        r=study.analysis([('a',a,task([0,2,0])),('b',b,task([0,0,2]))],1)
        self.assertEqual(r['masks'],2)
        self.assertEqual(r['rates']['gini'],1)
        self.assertEqual(r['rates']['learned'],0)
        self.assertEqual(r['rates']['oracle'],F(1,2))
        self.assertEqual(r['refitted_deletion_range'],{'min':0,'max':0})
        self.assertEqual(r['oracle_actions'],{'0':[1,2]})

    def test_masks_have_unequal_weights_and_held_out_question_is_excluded(self):
        a=task([0,1,1],[0,1,2])
        b=task([0,0,3],[0,0,2])
        # Task A contributes only mask 0. B contributes masks 0 and 1.
        # At mask 0 index 1 earns 1 whole point, index 2 only half.
        r=study.analysis([('a',a,task([0,1,0])),('b',b,task([0,0,1]))],1)
        self.assertEqual(r['oracle_actions']['0'],[1])
        self.assertEqual(r['rates']['oracle'],F(3,4))
        self.assertEqual(r['rates']['learned'],F(1,8))
        self.assertEqual(r['rates']['gini'],F(1,2))

    def test_empty_and_bad_inputs(self):
        self.assertEqual(study.analysis([],1)['tasks'],0)
        with self.assertRaises(ValueError):
            study.analysis([('q',task([0,1,1]),task([0,1,1,1]))],1)
        with self.assertRaises(ValueError):
            study.analysis([('q',task([0,1,1]),task([0,1,1]))],2)
