import unittest
from fractions import Fraction as F
from scripts import benchmark_controls as bc
from scripts import check_benchmark_transfer as independent
from scripts import benchmark_order as audit
from scripts import transfer_benchmarks as tr
from scripts import benchmark_extension as be
from statistics import mean


def task(rows):
    return {'partitions':rows,'m':len(rows[0])}


class Controls(unittest.TestCase):
    def test_original_vote_targets_by_direct_pair_enumeration(self):
        keys=audit.load()
        data={m:be.load(m) for m in audit.MODELS}
        for name in be.src.SIZES:
            for a,b in (audit.MODELS,tuple(reversed(audit.MODELS))):
                pairs=tr.pair(data[a][name],data[b][name],keys[a][name],keys[b][name])
                expected={}
                for identity,src,dst in pairs:
                    rates=[]
                    for x in range(8):
                        source={tuple(v) for v in src['partitions'] if not v[x]}
                        target={tuple(v) for v in dst['partitions'] if not v[x] and any(v)}
                        if source and target:
                            hidden=[i for i in range(8) if i!=x]
                            choices=independent.best_queries(source,hidden)
                            rates.append((independent.hits(target,choices),
                                          independent.hits(target,hidden)))
                    if rates:
                        expected[identity]=dict(natural=mean(r[0] for r in rates),
                                                uniform=mean(r[1] for r in rates))
                self.assertEqual(bc.natural(pairs)['nonempty']['details'],expected)

    def test_two_voters_give_mechanical_detection(self):
        values=bc.width([task([[0,1,0,0],[0,0,1,0],[0,0,0,1]])])
        self.assertEqual(values['two']['masks'],1)
        self.assertEqual(values['two']['member_after'],1)
        self.assertEqual(values['two']['held_after'],0)
        self.assertEqual(values['wider']['tasks'],0)
        self.assertEqual(values['multiple']['masks'],4)

    def test_wide_and_solo_exclusions(self):
        rows=[[0,1,0],[0,2,0],[0,3,0],[0,4,0],[7,0,1]]
        stats=bc.width([task(rows)])
        self.assertEqual(stats['wider']['masks'],2)
        self.assertEqual(stats['multiple']['masks'],2)
        self.assertEqual(stats['two']['masks'],0)
        self.assertEqual(stats['wider']['tasks'],1)

    def test_natural_voting_keeps_exact_and_avoids_target_leakage(self):
        voters=task([[0,1,0],[0,0,0],[0,0,0]])
        scored=task([[0,0,1]])
        rows=bc.natural([('a',voters,scored)])
        self.assertEqual(rows['nonempty']['masks'],2)
        self.assertEqual(rows['nonempty']['uniform'],F(1,2))
        # Visible 0 gives a unique split that misses. Visible 1 leaves a
        # unanimous committee that catches the error half the time.
        self.assertEqual(rows['nonempty']['natural'],F(1,4))
        self.assertEqual(rows['all']['tasks'],0)

    def test_intersection_and_duplicate_behaviors(self):
        voters=task([[0,1,0],[0,1,1],[0,1,1]])
        scored=task([[0,0,1],[0,1,0],[0,0,1]])
        results=bc.natural([('q',voters,scored)])
        self.assertEqual(results['same_masks']['natural'],F(1,2))
        self.assertEqual(results['disjoint']['natural'],1)
        self.assertEqual(results['all']['natural'],F(1,2))
        self.assertEqual(results['all']['uniform'],F(1,2))
        self.assertEqual(results['nonempty']['masks'],2)
