"""Standalone checks of verified, incremental reduction."""
from io import BytesIO
from hashlib import sha256
import json
import unittest

from scripts import import_benchmarks as imp


class BenchmarkImportTests(unittest.TestCase):
    def test_source_names(self):
        self.assertEqual(len(imp.sources()),16)
        self.assertEqual(len(imp.sources('DeepSeek')),16)
        self.assertNotEqual(imp.directory('Seed'),imp.directory('DeepSeek'))
        for model in ['DeepSeek','Seed']:
            for source in imp.sources(model):
                p=imp.path_for(source['dataset'],source['chunk'],model)
                self.assertIn('DeepSeek-Coder' if model=='DeepSeek' else 'Seed-Coder',p)
                self.assertTrue(p.endswith(f"{source['dataset']}_chunk_{source['chunk']}.json"))

    def test_incremental(self):
        ds = [{'question':'\u03c0]*,"\\'},{'b':True}]
        raw = json.dumps(ds,ensure_ascii=False).encode()
        self.assertEqual(list(imp.array_items(BytesIO(raw),block=1)),ds)
        for bad in (raw[:-1],raw+b'{}',b'{}',b'[{},]',b'[1]',b'[{}{}]'):
            with self.assertRaises(ValueError):
                list(imp.array_items(BytesIO(bad),block=2))

    def test_checked(self):
        raw = b'[{"question":"x"}]'
        meta = {'size':len(raw),'sha256':sha256(raw).hexdigest()}
        self.assertEqual(list(imp.verified(BytesIO(raw),meta)),[{'question':'x'}])
        for bad in (raw[:3], raw+b' ',raw.replace(b'x',b'y')):
            with self.assertRaises(ValueError):
                list(imp.verified(BytesIO(bad),meta))

    def test_derived_only(self):
        row = dict(test_input=['alpha','beta','gamma'],test_output=['1','2','3'],
                   test_exe_results=[['0','2','3'] for _ in range(16)],
                   test_bool_table=[[False,True,True] for _ in range(16)],
                   question='A   title!', generated_code='private example')
        item = imp.project(row)
        self.assertEqual(item['partitions'],[[1,0,0]]*16)
        self.assertNotIn('alpha',json.dumps(item))
        self.assertNotIn('private example',json.dumps(item))
        self.assertEqual(item['normalized'],imp.project(dict(row,question='a title!'))['normalized'])
        self.assertNotEqual(item['task_hash'],imp.project(dict(row,question='a title!'))['task_hash'])

    def test_bad_alignment(self):
        r = dict(question='q',test_input=['a','b','c'],test_output=['1','2','3'],
                 test_exe_results=[['0','2'] for _ in range(16)],
                 test_bool_table=[[False,True] for _ in range(16)])
        self.assertEqual(imp.project(r)['excluded'],'unequal_lengths')
        self.assertEqual(imp.project(dict(r,test_input=[{},'b','c']))['excluded'],'schema')

    def test_prefix_is_separate_and_fixed(self):
        r = dict(question='q',test_input=list('abcdefghij'),test_output=['1']*10,
                 test_exe_results=[['1']*8 for _ in range(16)],
                 test_bool_table=[[True]*8 for _ in range(16)])
        t = imp.project(r)
        self.assertEqual(t['excluded'],'unequal_lengths')
        self.assertEqual(t['prefix']['partitions'],[[0]*8]*16)
        r['test_exe_results'][0].pop()
        self.assertNotIn('prefix',imp.project(r))
