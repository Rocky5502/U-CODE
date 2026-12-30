import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from ucode.contract_benchmark import build_tasks

ROOT = Path(__file__).resolve().parents[1]


class FrameworkCLITests(unittest.TestCase):
    def test_preview_and_frozen_audit(self):
        tasks = build_tasks()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = root / 'sparse.json'
            audit = root / 'full.json'
            candidates = ROOT / 'data/formal_verification/contract_pairs/example_candidates.json'
            task.write_text(json.dumps(tasks[1]))
            audit.write_text(json.dumps(tasks[0]))
            proc = subprocess.run([
                sys.executable, '-m', 'scripts.verify_candidate',
                '--task', str(task), '--candidates', str(candidates),
                '--audit-task', str(audit),
            ], cwd=ROOT, env={'PYTHONPATH': 'src'}, text=True, capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(proc.stdout)
            self.assertEqual(report['proved_candidates'], 2)
            self.assertEqual(report['wrong'], 1)
            self.assertEqual(report['expected_hits']['uniform_random'], '1/14')
            self.assertEqual(report['expected_hits']['max_gini_disagreement'], '1/1')
            self.assertEqual(report['expected_hits']['guarded_frontier_lambda_0_5'], '15/28')

    def test_invalid_input_fails_without_partial_output(self):
        proc = subprocess.run([
            sys.executable, '-m', 'scripts.verify_candidate', '--task', '/missing',
            '--candidates', '/missing',
        ], cwd=ROOT, env={'PYTHONPATH': 'src'}, text=True, capture_output=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, '')
