import unittest
from fractions import Fraction as F
import json
from scripts import check_extension_pairs as independent
from scripts import benchmark_extension as be


class ExtensionTests(unittest.TestCase):
    def test_codecontests_locked_primary(self):
        for model, counts, fractions in [
            ('Seed',(143,561,55),(F(12722753,84942000),F(926657,36036000))),
            ('DeepSeek',(128,522,51),(F(7563379,53978400),F(1222891,30844800)))]:
            tasks=independent.load_tasks(be.src.directory(model),'CodeContests')
            self.assertEqual(len(tasks),239)
            self.assertEqual(be.cohort(tasks)['one']['tasks'],0)
            prefix=be.views(tasks,'prefix')
            observed=be.cohort(prefix)
            direct=independent.recompute(prefix)
            independent.check_primary(json.loads(json.dumps(observed,default=str)),direct)
            self.assertEqual((direct['tasks'],direct['masks'],direct['eligible']),counts)
            self.assertEqual((direct['common_member_gain'],direct['nonvoter_gain']),fractions)

    def record(self):
        return dict(m=4, partitions=[[0,0,1,0]]*14+[[0,1,0,0],[0,0,0,1]],
                    rejected={},attempted=16, task_hash='q', normalized='n',test_hash='t')

    def test_undefined_when_empty(self):
        r=be.cohort([dict(m=10,excluded='unequal_lengths',attempted=16)])
        self.assertEqual(r['one']['tasks'],0)
        self.assertIsNone(r['one']['natural'])
        self.assertIsNone(r['swap']['held_out'])

    def test_equal_weights_and_cardinality(self):
        t=self.record()
        out=be.cohort([t])
        self.assertEqual(out['one']['counts']['occurrences'],9)
        self.assertEqual(out['three']['tasks'],0)
        self.assertEqual(out['one']['natural'],out['one']['absent'])
        self.assertEqual(out['swap']['held_out']['choices'],6)
        self.assertEqual(out['swap']['held_out']['tasks']['0']['wrong_vote'],0)
        self.assertEqual(out['swap']['held_out']['tasks']['0']['member_wrong_vote'],F(1,2))

    def test_prefix_does_not_replace_strict(self):
        t=self.record()
        rec=dict(m=10,attempted=16,excluded='unequal_lengths',prefix=t)
        self.assertEqual(be.views([rec,t],'strict')[0]['m'],10)
        self.assertEqual(be.views([rec,t],'prefix'),[t])

    def test_overlap(self):
        a=self.record()
        b=dict(a,task_hash='r',test_hash='s')
        data={'a':[a],'b':[b]}
        report,flags=be.overlap(data,{'q'})
        self.assertEqual(flags,{'a':{0},'b':{0}})
        self.assertEqual(report['a']['exact_codeforces'],1)
        self.assertEqual(report['b']['normalized'],1)
        self.assertEqual(report['a']['test_hash'],0)

    def test_counts_to_rates(self):
        t=self.record()
        out=be.cohort([t])
        self.assertEqual(out['one']['present'],out['one']['absent'])
        self.assertEqual(out['one']['counts']['attempted_masks'],4)
        self.assertEqual(out['one']['tasks'],1)
        self.assertEqual(out['one']['ties'],1)
