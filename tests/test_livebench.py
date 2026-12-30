"""Integrity and negative coverage checks for the additional release label."""
from fractions import Fraction
from unittest import TestCase
from unittest.mock import patch
from scripts import livebench as lb


class OverlapTests(TestCase):
    def test_joint_matches_precede_disjoint_exclusions(self):
        data = dict(attempted=16, task_hash="a"*64, normalized="b"*64, test_hash="c"*64,
                    m=5, excluded="schema")
        earlier = {"task_hash": {"a"*64}, "test_hash": {"c"*64}}
        joint = {("a"*64,"b"*64,"c"*64)}
        rows = [{"data":data}, {"data":data},
                {"data":dict(data, task_hash="d"*64)}]
        _,diag=lb.index(rows,(earlier,joint))
        self.assertEqual(diag["joint_livecodebench"],2)
        self.assertEqual(diag["excluded"],{"nonunique":2,"prior_match":1})

    def test_width_strata_and_empty_groups(self):
        # A single fault is caught with probability 1/(m-1) by uniform.
        groups={}
        for n,count in ((3,1),(4,2)):
            panel=dict(m=n,partitions=[[0]*n,[1]+[0]*(n-1)])
            groups[n]=[(f"p{n}-{i}",panel,panel) for i in range(count)]
        v=lb.score(groups)
        self.assertEqual((v['tasks'],v['masks']),(3,8))
        self.assertEqual(v['rates']['gini'],1)
        self.assertEqual(v['rates']['uniform'],Fraction(7,18))
        self.assertIsNone(lb.score({})['gini_minus_oracle'])

    def test_hash_failure_is_not_an_empty_study(self):
        with patch.object(lb,'DIGEST','x'*64), self.assertRaisesRegex(ValueError,'unrecognized'):
            list(lb.load())

    def test_all_runs_and_all_duplicate_records(self):
        v=lb.run()
        self.assertEqual(len(v),3)
        counts=[c for run in v.values() for c in run['counts'].values()]
        self.assertEqual(len(counts),15)
        for c in counts:
            self.assertEqual((c["tasks"],c["distinct_questions"],c["joint_livecodebench"]),
                             (128,96,128))
            self.assertEqual(c["multiplicities"],{"2":32,"1":64})
            self.assertEqual(c["excluded"],{"nonunique":64,"prior_match":64})
        for r in lb.rows(v):
            self.assertEqual((r["matched"],r["tasks"],r["vs_position_pp"]),(0,0,''))
