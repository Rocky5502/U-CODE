from contextlib import redirect_stderr, redirect_stdout
import csv
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from scripts import benchmark_extension as study
from scripts import report_benchmarks as report


class ReportTests(unittest.TestCase):
    def fixture(self):
        observed = dict(m=4, attempted=16, partitions=[[0,0,0,1],[0,0,1,0],[0,1,0,0]]*5,
                        rejected={'missing_or_error':1})
        def task(k):
            return [dict(task_hash=k,normalized=k,test_hash=k,attempted=16,m=9,
                         excluded='unequal_lengths',prefix=observed)]
        return study.summarize({'CodeContests':task('a'),'LiveCodeBench':task('b')},set())

    def test_export_counts_and_empty(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'results.csv'
            report.write_csv(self.fixture(),p)
            with p.open() as f:
                rows=list(csv.DictReader(f))
            self.assertEqual(len(rows),24)
            self.assertEqual(rows[0]['tasks'],'0')
            self.assertEqual(rows[0]['uniform_pct'],'')
            self.assertEqual(rows[6]['tasks'],'1')
            self.assertEqual(rows[6]['swap_tasks'],'1')
            self.assertEqual(rows[6]['nonvoter_gain_pp'],'0.000000')
            self.assertEqual(rows[6]['nonvoter_gain_loo_max_pp'],'')
            self.assertEqual(report.as_percent('-1/4'),'-25.000000')

    def test_check_replays_both_saved_json_exports_byte_for_byte(self):
        with tempfile.TemporaryDirectory() as d:
            fixture = self.fixture()
            for model, stem in [('Seed', 'benchmark_extension'), ('DeepSeek', 'benchmark_deepseek')]:
                with self.subTest(model=model):
                    src = Path(d) / (stem + '.json')
                    dest = src.with_suffix('.csv')
                    src.write_text(json.dumps(dict(fixture, model=model), sort_keys=True, default=str))
                    args = ['--report', str(src)]
                    report.main(args)
                    original = dest.read_bytes()
                    self.assertEqual(original.count(b'\r\n'), 25)
                    self.assertIn(b'CodeContests,prefix,primary,', original)
                    with redirect_stdout(io.StringIO()):
                        report.main([*args, '--check'])
                    for changed in (original.replace(b'\r\n', b'\n'),
                                    original.replace(b'CodeContests', b'Changed', 1)):
                        dest.write_bytes(changed)
                        errors = io.StringIO()
                        with redirect_stderr(errors), self.assertRaises(SystemExit) as failure:
                            report.main([*args, '--check'])
                        self.assertEqual(failure.exception.code, 1)
                        self.assertIn(dest.name, errors.getvalue())
                        self.assertEqual(dest.read_bytes(), changed)

    def test_check_never_creates_missing_csv_or_figure(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / 'report.json'
            src.write_text(json.dumps(self.fixture(), default=str))
            for extra, code in [([], 1), (['--figure', str(Path(d) / 'plots' / 'test')], 2)]:
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as failure:
                    report.main(['--report', str(src), '--check', *extra])
                self.assertEqual(failure.exception.code, code)
                self.assertEqual(list(Path(d).iterdir()), [src])

    @unittest.skipUnless(importlib.util.find_spec('matplotlib'),'optional plotting dependency')
    def test_vector_export(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'figure'
            report.draw(json.loads(json.dumps(self.fixture(),default=str)),p)
            self.assertTrue(p.with_suffix('.pdf').read_bytes().startswith(b'%PDF'))
            self.assertIn('Held-out task counts',p.with_suffix('.svg').read_text())

    @unittest.skipUnless(importlib.util.find_spec('matplotlib'),'optional plotting dependency')
    def test_combined_plot_preserves_sign_and_labels(self):
        a=dict(json.loads(json.dumps(self.fixture(),default=str)),model='Seed')
        b=dict(json.loads(json.dumps(a)),model='DeepSeek')
        arm=b['datasets']['LiveCodeBench']['samples']['prefix']['primary']['effects']
        arm['nonvoter_gain'].update(macro_mean='-1/40',positive=0,tied=0,negative=1)
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'combined'
            report.draw(a,p,b)
            svg=p.with_suffix('.svg').read_text()
            for label in ('-2.50','CodeContests','LiveCodeBench','Seed-Coder','DeepSeek'):
                self.assertIn(label,svg)
            with self.assertRaisesRegex(ValueError,'different models'):
                report.draw(a,p,a)
            del b['datasets']['LiveCodeBench']
            with self.assertRaisesRegex(ValueError,'same benchmarks'):
                report.draw(a,p,b)
