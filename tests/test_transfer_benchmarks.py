from fractions import Fraction as F
import unittest

from scripts import transfer_benchmarks as transfer


def task(key,rows):
    return dict(task_hash=key,test_hash=key,excluded='unequal_lengths',
                prefix=dict(m=len(rows[0]),partitions=rows))


class TransferTests(unittest.TestCase):
    def test_order_required(self):
        row=task('q',[[0,1,0],[0,0,1]])
        self.assertEqual(transfer.pair([row],[row],['x'],['y']),[])
        self.assertEqual(transfer.pair([row],[row],[None],[None]),[])
        self.assertEqual(transfer.pair([row,row],[row],['x','x'],['x']),[])
        self.assertEqual(len(transfer.pair([row],[row],['x'],['x'])),1)
        with self.assertRaises(ValueError):
            transfer.pair([row],[row],[],['x'])

    def test_one_common_visible_input(self):
        a=task('q',[[0,1,0,0],[0,0,1,0],[0,0,0,0],[0,0,1,0]])
        b=task('q',[[0,0,0,1],[0,0,0,0]])
        report=transfer.analyze([('q',a['prefix'],b['prefix'])],False)
        self.assertEqual(report['tasks'],1)
        self.assertEqual(report['masks'],1)
        self.assertEqual(report['replacements'],2)
        self.assertEqual(report['source_gain']['macro_mean'],F(1,2))
        self.assertEqual(report['target_gain']['macro_mean'],0)
        self.assertEqual(report['target_uniform'],F(1,3))
        self.assertEqual(report['target_before'],0)
        self.assertEqual(report['target_after'],0)

    def test_support_is_binary_and_uses_all_original_voters(self):
        a=task('q',[[0,1,0],[0,0,1]])
        b=task('q',[[0,7,0]])
        paired=[('q',a['prefix'],b['prefix'])]
        self.assertEqual(transfer.analyze(paired,False)['tasks'],1)
        self.assertEqual(transfer.analyze(paired,True)['tasks'],0)
        self.assertIsNone(transfer.analyze(paired,True)['target_gain'])

    def test_transfer_can_decline(self):
        # The original voters split only at the second hidden position.
        # Removing the voter wrong on both positions leaves the first as
        # the unique split. Removing the other voter gives a two-way tie.
        a=task('q',[[0,1,0],[0,1,1]])
        b=task('q',[[0,0,2]])
        result=transfer.analyze([('q',a['prefix'],b['prefix'])],True)
        self.assertEqual(result['source_gain']['macro_mean'],F(1,2))
        self.assertEqual(result['target_gain']['macro_mean'],-F(3,4))
        self.assertEqual(result['gap']['macro_mean'],F(5,4))

    def test_task_weighting(self):
        a=task('a',[[0,1,0],[0,1,1]])['prefix']
        b=task('a',[[0,0,2]])['prefix']
        c=task('b',[[0,1,0,0,0],[0,0,1,0,0]])['prefix']
        d=task('b',[[0,0,0,1,0]])['prefix']
        r=transfer.analyze([('a',a,b),('b',c,d)],True)
        self.assertEqual(r['tasks'],2)
        self.assertEqual(r['masks'],3)
        self.assertEqual(r['target_gain']['macro_mean'],-F(3,8))
        self.assertEqual(r['target_gain']['negative'],1)
        self.assertEqual(r['target_gain']['tied'],1)

    def test_condition_on_identical_masks_before_removing_shared_patterns(self):
        a=task('a',[[0,1,0],[0,1,1]])
        b=task('a',[[0,0,2],[0,7,0]])
        c=task('c',[[0,1,0],[0,1,1]])
        d=task('c',[[0,7,0]])
        arms=transfer.compare([a,c],[b,d],['x','y'],['x','y'])['directions']['Seed_to_DeepSeek']
        self.assertEqual(arms['all']['tasks'],2)
        self.assertEqual(arms['same_masks']['tasks'],1)
        self.assertEqual(arms['same_masks']['target_gain']['macro_mean'],0)
        self.assertEqual(arms['disjoint']['target_gain']['macro_mean'],-F(3,4))
        for key in ('source_before','source_after','masks','tasks','replacements'):
            self.assertEqual(arms['same_masks'][key],arms['disjoint'][key])
