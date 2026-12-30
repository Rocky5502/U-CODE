import unittest
from fractions import Fraction
from scripts import import_external_traces as source
from scripts import external_traces as study


class ExternalTraceTests(unittest.TestCase):
    def test_locked_cohort(self):
        report = study.run()
        self.assertEqual((report['kept'],report['one']['tasks'],report['three']['tasks']),
                         (832,49,8))
        self.assertEqual(report['one']['masks'],113)
        self.assertEqual(report['one']['counts']['occurrences'],321)
        self.assertAlmostEqual(float(report['one']['absent']),0.8766350826044703)
        self.assertAlmostEqual(float(report['one']['present']),0.9926303854875284)

    def fixture(self):
        return dict(test_input=['a','b','c'],test_output=['1','2','3'],
                    test_exe_results=[['1','3','3\n'] for _ in range(16)],
                    test_bool_table=[[True,False,True] for _ in range(16)])

    def test_exact_alignment_and_filters(self):
        r=self.fixture()
        r['test_exe_results'][0][2]='Timeout Error'
        r['test_bool_table'][1][1]=True
        result=source.reduce_record(r)
        self.assertEqual(result['partitions'],[[0,1,0]]*14)
        self.assertEqual(result['rejected'],{'flag_disagreement':1,'missing_or_error':1})
        r['test_exe_results'][2].pop()
        self.assertEqual(source.reduce_record(r)['excluded'],'unequal_lengths')

    def test_singleton_repetition_and_nonqualifying(self):
        r=source.reduce_record(self.fixture())
        report=study.evaluate([r],1)
        self.assertEqual(report['masks'],2)
        self.assertEqual(report['absent'],Fraction(1,2))
        self.assertEqual(report['present'],1)
        self.assertEqual(report['natural'],Fraction(1,2))
        self.assertIsNone(study.evaluate([r],3)['absent'])

    def test_duplicates_do_not_vote_twice(self):
        r=source.reduce_record(self.fixture())
        r['partitions'] += [[0,0,0]]*3
        self.assertEqual(study.evaluate([r],1)['natural'],1)
        self.assertEqual(study.evaluate([r],1)['present'],1)
