"""Independent small cases for all-source support and refitting."""
import unittest
from fractions import Fraction as F
from scripts import common_support as study


def task(*strings):
    return {'m':len(strings[0]), 'partitions':[list(map(int, s)) for s in strings]}


class SupportTests(unittest.TestCase):
    def test_gain_on_voters_can_hide_a_loss_on_the_target(self):
        item=study.frame({'a':task('010','020','011','022'),'b':task('001')},0)
        self.assertEqual(item['a']['member_before'],F(1,2))
        self.assertEqual(item['a']['member_after'],1)
        self.assertEqual(item['b']['removed'],1)
        self.assertEqual(item['b']['inserted'],0)
        self.assertEqual(item['b']['observed'],1)

    def test_same_task_survives_only_if_every_model_has_a_wrong_survivor(self):
        a=task('010','001')
        b=task('000','010')
        result=study.analyze({'q':{'a':a,'b':b},'t':{'a':a,'b':task('000')}})
        self.assertEqual((result['tasks'],result['masks']),(1,2))
        self.assertEqual(result['aligned'],2)
        self.assertIsNone(result['deletion'])
        self.assertEqual(result['rates']['learned'],result['rates']['uniform'])

    def test_duplicate_rows_do_not_count_as_additional_votes(self):
        a,b=task('000','011'),task('001','010')
        observed=study.analyze({'q':{'a':a,'b':b}})
        duplicate=study.analyze({'q':{'a':task('000','000','011','011'),'b':b}})
        self.assertEqual(observed,duplicate)

    def test_refit_removes_entire_question_for_every_target(self):
        tasks={'q':{'a':task('010','011'),'b':task('010')},
               't':{'a':task('001','001'),'b':task('001','002')},
               'r':{'a':task('021','010','000'),'b':task('011','021')}}
        result=study.analyze(tasks)
        gains=[]
        for q in tasks:
            reduced=study.analyze({k:rows for k,rows in tasks.items() if k!=q})
            gains.append(reduced['rates']['observed']-reduced['rates']['oracle'])
        self.assertEqual(result['deletion'],[min(gains),max(gains)])
        self.assertGreaterEqual(result['rates']['oracle'],result['rates']['uniform'])

    def test_intersection_requires_reciprocal_alignment(self):
        a=task('011')
        p={'a':{'b':[('q',a,a),('k',a,a)]},'b':{'a':[('k',a,a)]}}
        self.assertEqual(study.intersection(p),{'k':{'a':a,'b':a}})
        p['a']['b'][1]=('k',task('001'),a)
        with self.assertRaises(ValueError):
            study.intersection(p)
