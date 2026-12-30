"""Offline checks with hand-computed equality partitions."""

import importlib.util
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_extension_pairs.py"
spec = importlib.util.spec_from_file_location("check_extension_pairs", SCRIPT)
verifier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verifier)


def task(*rows):
    return {"m": len(rows[0]), "partitions": rows}


class PairTests(unittest.TestCase):
    def test_disagreement_counts_include_distinct_wrong_outputs(self):
        # Columns have 3, 2 and 3 disagreeing pairs, respectively.
        voters = [(0, 0, 3), (1, 1, 1), (2, 1, 2)]
        self.assertEqual(verifier.maximizers(voters), [0, 2])

    def test_singleton_ties_duplicates_and_natural_reference(self):
        wrong, correct = [0, 1, 0], [0, 0, 0]
        for extra, natural in [([], Fraction(1, 2)), ([correct, correct], 1)]:
            result = verifier.recompute([task(wrong, wrong, *extra)])
            self.assertEqual(result, {
                "tasks": 1, "masks": 2, "eligible": 0,
                "absent": Fraction(1, 2), "present": 1,
                "natural": natural, "uniform": Fraction(1, 2),
                "common_member_gain": None, "nonvoter_gain": None,
            })

    def test_ordered_replacements_score_the_same_queries(self):
        # Common gains are 1, 1/2, 0, 0, 1/2, 1 in (common, replaced)
        # order. The other row loses 1, 0, 1/2, 1/2, 0, 1 respectively.
        gains = verifier.fixed_gains([(1, 0), (1, 1), (0, 1)], (0, 0))
        self.assertEqual(gains, (Fraction(1, 2), Fraction(-1, 2)))

    def test_equal_task_weights_with_different_mask_and_pair_counts(self):
        # First task has two three-voter masks and two singleton masks.
        first = task([0, 0, 1, 0], [0, 0, 1, 1], [0, 0, 0, 1], [0, 0, 0, 0])
        # Second task has one four-voter mask. Every query detects every row.
        second = task([0, 1, 1], [0, 2, 1], [0, 3, 1], [0, 4, 1])
        self.assertEqual(verifier.recompute([first, second]), {
            "tasks": 2, "masks": 5, "eligible": 2,
            "absent": Fraction(3, 4), "present": Fraction(11, 12),
            "natural": Fraction(11, 12), "uniform": Fraction(25, 36),
            "common_member_gain": Fraction(1, 4), "nonvoter_gain": Fraction(-1, 4),
        })

    def test_only_explicit_prefix_and_no_eligible_strict_mask(self):
        tasks = [
            {"excluded": "unequal_lengths", "prefix": task([0, 1, 1])},
            task([0, 1]), task([0, 0, 0], [1, 1, 1]), task([1, 1, 1]),
        ]
        frames = {key: verifier.recompute(rows) for key, rows in verifier.frames(tasks)}
        self.assertEqual(frames["strict"]["tasks"], 0)
        self.assertTrue(all(frames["strict"][k] is None
                            for k in verifier.ARMS + verifier.GAINS))
        self.assertEqual(frames["prefix"]["tasks"], 1)
        self.assertEqual(frames["prefix"]["absent"], 1)

    def test_invalid_partitions_are_not_silently_truncated(self):
        for bad in ([0, 1], [0, True, 1], [0, -1, 1]):
            with self.assertRaises(ValueError):
                verifier.recompute([task([0, 1, 0], bad)])


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.strict = {
            "one": {"tasks": 1, "masks": 3, "absent": "5/9", "present": "8/9",
                    "natural": "5/9", "uniform": "5/9"},
            "effects": {"eligible": 1, "common_member_gain": {"macro_mean": "1/2"},
                        "nonvoter_gain": {"macro_mean": "-1/2"}},
            "three": "ignored",
        }
        self.prefix = {
            "one": {"tasks": 0, "masks": 0, "absent": None, "present": None,
                    "natural": None, "uniform": None},
            "effects": {"eligible": 0},
        }

    def run_cli(self):
        samples = {"strict": {"primary": self.strict, "nonoverlap": "ignored"},
                   "prefix": {"primary": self.prefix, "all_16": "ignored"}}
        report = {"datasets": {"CodeContests": {"samples": samples}}}
        rows = task([0, 1, 0], [0, 1, 1], [0, 0, 1])
        with patch.object(verifier, "load_tasks", return_value=[rows]), \
             patch.object(Path, "read_text", return_value=json.dumps(report)), \
             redirect_stdout(io.StringIO()):
            verifier.main(["--dataset", "CodeContests"])

    def test_primary_only_and_equivalent_fractions(self):
        self.strict["one"]["present"] = "16/18"
        self.run_cli()

    def test_detects_incorrect_counts_rates_and_gains(self):
        for key in ("tasks", "masks") + verifier.ARMS + verifier.GAINS:
            with self.subTest(key=key):
                if key in verifier.GAINS:
                    section, field = self.strict["effects"][key], "macro_mean"
                else:
                    section, field = self.strict["one"], key
                with patch.dict(section, {field: 0}), redirect_stderr(io.StringIO()) as err:
                    with self.assertRaises(SystemExit) as raised:
                        self.run_cli()
                    self.assertEqual(raised.exception.code, 1)
                    self.assertIn(f"CodeContests strict: {key}", err.getvalue())

    def test_undefined_is_different_from_zero(self):
        self.prefix["one"]["natural"] = "0"
        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            self.run_cli()
        self.assertIn("CodeContests prefix: natural", err.getvalue())

    def test_invalid_fraction_identifies_field(self):
        self.strict["effects"]["nonvoter_gain"]["macro_mean"] = "1/0"
        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            self.run_cli()
        self.assertIn("CodeContests strict: nonvoter_gain", err.getvalue())

    def test_compute_only_needs_no_report_and_identifies_bad_prefix(self):
        tasks = [{"excluded": "unequal_lengths", "prefix": task([0, 1, 0], [0])}]
        with patch.object(verifier, "load_tasks", return_value=tasks), \
             patch.object(Path, "read_text", side_effect=AssertionError), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err, \
             self.assertRaises(SystemExit):
            verifier.main(["--compute-only", "--dataset", "CodeContests"])
        self.assertIn("CodeContests prefix: invalid partition row", err.getvalue())

    def test_partial_dataset_is_rejected(self):
        with patch.object(Path, "glob", return_value=[Path("CodeContests_00.json")]):
            with self.assertRaisesRegex(ValueError, "shards for CodeContests"):
                verifier.load_tasks(Path("."), "CodeContests")


if __name__ == "__main__":
    unittest.main()
