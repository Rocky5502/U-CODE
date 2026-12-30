"""Synthetic prefix panels only. No assembled files or model sweep are needed."""
import csv
from fractions import Fraction as F
from itertools import permutations
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import exposure_sweep as sweep


def panel(*rows, **flags):
    exposure = dict(examples=[], pairs=[], prompt=[], question=[])
    exposure.update(flags)
    return dict(m=8, partitions=[list(map(int, row)) for row in rows], exposure=exposure)


class ExposureTests(unittest.TestCase):
    def test_union_preserves_original_indices_and_counts_overlaps_once(self):
        a = panel('00000000', examples=[0, 1], pairs=[0], question=[3], prompt=[1, 4])
        b = panel('00000001', examples=[0], pairs=[0], question=[3], prompt=[4, 5])
        result = sweep.analysis([('q', a, b)])
        audit = result['fields']
        self.assertEqual(audit['prompt']['source']['by_position'], [0, 1, 0, 0, 1, 0, 0, 0])
        self.assertEqual(audit['prompt']['target']['by_position'], [0, 0, 0, 0, 1, 1, 0, 0])
        self.assertEqual(audit['prompt']['union']['flagged_positions'], 3)
        self.assertEqual(audit['pairs']['union']['flagged_positions'], 1)
        strict = result['screens']['conservative']
        self.assertEqual(strict['by_position'], [1, 1, 0, 1, 1, 1, 0, 0])
        self.assertEqual((strict['flagged_tasks'], strict['flagged_positions']), (1, 5))
        self.assertEqual(strict['details']['q'], dict(kept=[2, 6, 7], visible=[2, 6],
                                                     masks=2, gini=F(1, 2), uniform=F(1, 2)))
        text = result['screens']['prompt_question']
        self.assertEqual(text['details']['q']['kept'], [0, 2, 6, 7])
        self.assertEqual(text['gini'], F(1, 3))
        self.assertEqual(text['gain']['tied'], 1)
        self.assertEqual(a['m'], 8)
        self.assertEqual(b['partitions'], [[0, 0, 0, 0, 0, 0, 0, 1]])

    def test_unknown_is_field_and_panel_specific(self):
        source, target = panel('00000000'), panel('01000000')
        cases = [('known', source, target),
                 ('examples', panel('00000000', examples=None, pairs=None), target),
                 ('prompt', source, panel('01000000', prompt=None)),
                 ('question', panel('00000000', question=None), target),
                 ('missing', source, dict(m=8, partitions=[]))]
        result = sweep.analysis(iter(cases))
        self.assertEqual(result['matched'], 5)
        prompt = result['fields']['prompt']
        self.assertEqual([prompt[k]['unknown'] for k in ('source', 'target', 'union')], [0, 2, 2])
        self.assertEqual(result['fields']['question']['union']['unknown'], 2)
        strict = result['screens']['conservative']
        self.assertEqual(strict['unknown'], 4)
        self.assertEqual(set(strict['details']), {'known'})
        text = result['screens']['prompt_question']
        self.assertEqual(text['unknown'], 3)
        self.assertEqual(set(text['details']), {'known', 'examples'})
        self.assertEqual(text['masks'], 14)

    def test_project_before_deciding_exact_and_wrong(self):
        # Only 0, 1, 2 remain. One source becomes exact. The target has one
        # newly exact row and three distinct wrong behaviors (010, 001, 011).
        a = panel('00010000', '01020000', prompt=[3, 4, 5, 6, 7])
        b = panel('01010000', '01020000', '00110000', '01110000', '00030000')
        result = sweep.analysis([('q', a, b)])['screens']['conservative']
        self.assertEqual(result['details']['q']['visible'], [0, 1, 2])
        # Mask rates for Gini are 2/3, 1/2 and 1. Uniform gets 2/3, 1/2 and 1/2.
        self.assertEqual(result['gini'], F(13, 18))
        self.assertEqual(result['uniform'], F(5, 9))
        self.assertEqual(result['gain']['macro_mean'], F(1, 6))
        self.assertIsNone(result['gain']['leave_one_task_out_mean'])

    def test_source_duplicates_after_projection_do_not_break_a_gini_tie(self):
        a = panel('01100000', '01200000', '01210000', '02100000')
        b = panel('01000000', question=[3, 4, 5, 6, 7])
        result = sweep.analysis([('q', a, b)])['screens']['conservative']
        self.assertEqual(result['masks'], 1)
        self.assertEqual(result['gini'], F(1, 2))

    def test_average_masks_then_tasks_with_both_signs(self):
        a = panel('01100000', '02100000', prompt=[3, 4, 5, 6, 7])
        b = panel('00000000', '01000000', prompt=[3, 4, 5, 6, 7])
        pairs = [('win', a, panel('01000000')), ('loss', b, panel('00100000'))]
        stats = sweep.analysis(pairs)['screens']['conservative']
        self.assertEqual((stats['tasks'], stats['masks']), (2, 3))
        self.assertEqual(stats['gini'], F(5, 8))
        self.assertEqual(stats['uniform'], F(1, 2))
        effect = stats['gain']
        self.assertEqual(effect['macro_mean'], F(1, 8))
        self.assertEqual((effect['positive'], effect['tied'], effect['negative']), (1, 0, 1))
        self.assertEqual(effect['leave_one_task_out_mean'], dict(min=F(-1, 4), max=F(1, 2)))

    def test_exclusions_are_disjoint_and_empty_rates_undefined(self):
        a = panel('00000000')
        b = panel('01000000')
        pairs = [('unknown', a, panel('01000000', question=None)),
                 ('two', a, panel('01000000', prompt=[2, 3, 4, 5, 6, 7])),
                 ('exact', a, panel('01000000', question=[1])),
                 ('no voter', panel(), b)]
        result = sweep.analysis(pairs)
        for stats in result['screens'].values():
            self.assertEqual((stats['unknown'], stats['too_few'], stats['no_masks']), (1, 1, 2))
            self.assertEqual(stats['flagged_positions'], 7)
            self.assertEqual((stats['tasks'], stats['masks']), (0, 0))
            self.assertIsNone(stats['gini'])
            self.assertIsNone(stats['uniform'])
            self.assertIsNone(stats['gain'])

    def test_invalid_prefix_or_index_cannot_be_hidden_by_filtering(self):
        b = panel('00000000', question=[7])
        for invalid in (panel('0000000'), dict(b, m=7), panel(prompt=[-1]),
                        panel(examples=[8]), panel(question=[True])):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                sweep.analysis([('q', invalid, b)])
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            sweep.analysis([('q', b, b), ('q', b, b)])


def directions():
    models = ('Seed', 'DeepSeek', 'Qwen', 'ReasonFlux', 'AZR')
    for dataset in ('CodeContests', 'LiveCodeBench'):
        for a, b in permutations(models, 2):
            yield dataset, a, b, [('q', panel('00000000'), panel('01000000'))]


class ReportTests(unittest.TestCase):
    def test_missing_or_repeated_directions_fail(self):
        first = next(directions())
        for rows in ([first], [first, first]):
            stub = SimpleNamespace(sets=lambda: iter(rows))
            with patch.dict(sys.modules, {'scripts.model_sweep': stub}), self.assertRaises(ValueError):
                sweep.run()

    def test_cli_writes_and_checks_every_direction_and_both_screens(self):
        stub = SimpleNamespace(sets=directions)
        with TemporaryDirectory() as tmp, patch.dict(sys.modules, {'scripts.model_sweep': stub}), \
                patch.object(sweep, 'OUT', Path(tmp) / 'study' / 'exposure_sweep.json'), \
                patch('builtins.print'):
            out = sweep.OUT
            table = out.with_suffix('.csv')
            with self.assertRaisesRegex(ValueError, 'exposure_sweep.json'):
                sweep.main(['--check'])
            self.assertFalse(out.parent.exists())
            sweep.main([])
            sweep.main(['--check'])
            report = json.loads(out.read_bytes())
            self.assertEqual({d: len(r) for d, r in report.items()},
                             {'CodeContests': 20, 'LiveCodeBench': 20})
            stats = report['LiveCodeBench']['AZR_to_Seed']['screens']['conservative']
            self.assertEqual(stats['uniform'], '1/7')
            with table.open(newline='') as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 80)
            self.assertEqual({r['screen'] for r in rows}, {'conservative', 'prompt_question'})
            for screen in sweep.SCREENS:
                group = [r['group'] for r in rows if r['screen'] == screen]
                self.assertEqual((group.count('original'), group.count('new')), (4, 36))
            self.assertTrue(all(r['gini'] == '1/7' and r['gini_minus_uniform'] == '0'
                                and r['loo_min'] == '' for r in rows))
            for path in (out, table):
                original = path.read_bytes()
                path.write_bytes(b'changed')
                with self.assertRaisesRegex(ValueError, path.name):
                    sweep.main(['--check'])
                self.assertEqual(path.read_bytes(), b'changed')
                path.write_bytes(original)
