"""Exact counterexamples and report checks for the one-visible replay."""
import csv
from fractions import Fraction as F
import io
from itertools import permutations
import json
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import common_support, order_sensitivity as study, position_study


def panel(*rows, **exposure):
    return dict(m=len(rows[0]), partitions=[list(map(int, row)) for row in rows],
                exposure={"prompt": [], "question": [], **exposure})


class OrderTests(unittest.TestCase):
    def test_choose_only_among_maximizers_and_keep_zero_disagreement(self):
        # Only position 0 can be shown. Positions 2 and 3 tie for best split.
        source = panel("01111", "01221", "01221")
        target = panel("01010", "01010", "00000")
        result, full, kept = study.analysis([("a", source, target)])
        self.assertEqual(full, kept)
        scores = result["results"]
        self.assertEqual([scores[k]["gini"] for k in study.TIES], [0, F(1, 2), 1])
        self.assertEqual(scores["first"]["uniform"], F(1, 2))
        self.assertEqual(scores["first"]["gini_minus_uniform_ties"], F(-1, 2))
        self.assertEqual(scores["last"]["position_sign"], "tied")
        # A lone exact source votes. Both target errors survive at index 0,
        # only the first wrong target at index 2. Duplicates have no weight.
        pairs = [("q", panel("000"), panel("010", "011", "011", "000"))]
        scores = study.analysis(pairs)[0]["results"]
        self.assertEqual([scores[k]["gini"] for k in study.TIES], [F(1, 2), F(5, 8), F(3, 4)])
        self.assertEqual((scores["uniform"]["tied_masks"], scores["uniform"]["tie_rate"]), (2, 1))

    def test_unequal_mask_counts_and_position_ties_match_position_study(self):
        pairs = [("a", panel("011", "012"), panel("010")),
                 ("b", panel("003", "002"), panel("001"))]
        for source in (panel("003", "002"), panel("013", "012")):
            pairs[1] = ("b", source, panel("001"))
            reference = position_study.analysis(pairs, 1)
            row = study.analysis(pairs)[0]["results"]["uniform"]
            self.assertEqual(row["masks"], reference["masks"])
            self.assertEqual(row["gini"], reference["rates"]["gini"])
            for name, key in (("position", "oracle"), ("uniform", "uniform")):
                self.assertEqual(row[name], reference["rates"][key])
                effects = reference["differences"][key]
                self.assertEqual(row["gini_minus_" + name], effects["macro_mean"])
                for sign in ("positive", "tied", "negative"):
                    self.assertEqual(row[name + "_" + sign], effects[sign])

    def test_drop_whole_problems_on_either_side_and_refit_the_ceiling(self):
        # Four flagged problems favor index 1. The only clear problem needs
        # index 2, so reusing the full position fit would score zero on it.
        pairs = [("keep", panel("011", "012", examples=[2]), panel("001")),
                 ("unknown", panel("011"), panel("010", question=None)),
                 ("no-mask", panel("111", question=[0]), panel("010"))]
        for field in ("prompt", "question"):
            pairs.extend([("left-" + field, panel("011", **{field: [2]}), panel("010")),
                          ("right-" + field, panel("011"), panel("010", **{field: [0]}))])
        result, full, kept = study.analysis(pairs)
        self.assertEqual((len(full), kept), (6, {"keep"}))
        self.assertEqual((result["flagged_matched"], result["flagged_tasks"]), (5, 4))
        self.assertEqual((result["unknown_matched"], result["unknown_tasks"]), (1, 1))
        self.assertEqual(result["results"]["uniform"]["position"], F(5, 6))
        clean = result["results"]["screened"]
        self.assertEqual((clean["tasks"], clean["masks"]), (1, 1))
        self.assertEqual((clean["gini"], clean["position"], clean["uniform"]), (1, 1, F(1, 2)))

    def test_unknown_empty_and_duplicate_problems(self):
        row = panel("001")
        del row["exposure"]["prompt"]
        pair = ("q", row, panel("011"))
        result = study.analysis([pair])[0]["results"]["screened"]
        self.assertEqual(result["tasks"], 0)
        self.assertIsNone(result["gini_minus_position"])
        self.assertIsNone(result["uniform_sign"])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            study.analysis([pair, pair])


class SharedTests(unittest.TestCase):
    def test_fixed_support_exact_vote_and_target_specific_fit(self):
        first = {name: panel("010") for name in study.MODELS}
        first["Seed"] = panel("010", "020", "011", "022", "000", "000")
        first["Qwen"] = panel("001")
        second = {name: panel("001") for name in study.MODELS}
        # The fifth model precludes mask 1 on the second problem and
        # excludes a third problem even though its exact behavior passes.
        second["AZR"] = panel("011")
        tasks = dict(a=first, b=second, excluded=dict(first, AZR=panel("000")))
        counts, directions = study.shared(tasks)
        self.assertEqual(counts, dict(aligned=3, tasks=2, masks=2))
        self.assertEqual(len(directions), 20)
        # Removing both exact copies selects position 2, inserting one
        # selects position 1. On problem b, removal ties the two positions.
        pair = directions["Seed", "Qwen"]
        self.assertEqual([pair["shared_" + k]["gini"] for k in study.VOTES],
                         [F(1, 4), F(3, 4), F(1, 2)])
        inserted = pair["shared_inserted"]
        self.assertEqual(inserted["gini_minus_shared_removed"], F(-1, 4))
        self.assertEqual(inserted["gini_minus_shared_observed"], F(1, 4))
        self.assertEqual((inserted["shared_removed_positive"],
                          inserted["shared_removed_negative"]), (1, 1))
        reference = common_support.analyze(tasks)
        for arm in study.VOTES:
            rows = [v["shared_" + arm] for v in directions.values()]
            self.assertTrue(all((r["tasks"], r["masks"]) == (2, 2) for r in rows))
            for name, key in (("gini", arm), ("position", "oracle"), ("uniform", "uniform")):
                self.assertEqual(mean(r[name] for r in rows), reference["rates"][key])
            for (src, target), results in directions.items():
                row = results["shared_" + arm]
                if target in ("Qwen", "DeepSeek"):
                    self.assertEqual(row["position"], 1 if target == "Qwen" else F(1, 2))


def jobs():
    # The same problem contributes in many directions. A second problem
    # contributes only with Seed as source and a third never contributes.
    for dataset in study.model_sweep.src.SIZES:
        for source, target in permutations(study.MODELS, 2):
            rows = [("all", panel("010"), panel("010")),
                    ("empty", panel("111"), panel("111"))]
            if "Seed" in (source, target):
                rows.append(("one", panel("000" if source == "Seed" else "011"),
                             panel("000" if target == "Seed" else "011")))
            yield dataset, source, target, rows


class ReportTests(unittest.TestCase):
    def test_require_complete_and_unique_directions(self):
        data = list(jobs())
        for invalid in (data[:-1], data + data[:1]):
            with patch.object(study.model_sweep, "sets", return_value=invalid), \
                    self.assertRaises(ValueError):
                study.run()

    def test_count_questions_once_and_check_both_files_without_rewriting(self):
        with patch.object(study.model_sweep, "sets", side_effect=jobs):
            report = study.run()
        for data in report["datasets"].values():
            self.assertEqual(data["unique_questions"], 2)
            self.assertEqual(data["shared"], dict(aligned=2, tasks=1, masks=2))
        self.assertEqual(report["summary"]["uniform"]["directions"], 40)
        with TemporaryDirectory() as tmp, patch.object(study, "OUT", Path(tmp) / "report.json"):
            study.write(report)
            study.write(report, check=True)
            saved = json.loads(study.OUT.read_bytes())
            rows = list(csv.DictReader(io.StringIO(study.OUT.with_suffix(".csv").read_text())))
            self.assertEqual(len(rows), 40 * 7)
            for row in rows:
                data = saved["datasets"][row["dataset"]]["directions"][row["direction"]]
                entry = data["results"][row["condition"]]
                self.assertEqual(row["gini_minus_position"], entry["gini_minus_position"])
                self.assertEqual(row["gini_minus_uniform"], entry["gini_minus_uniform"])
            for path in (study.OUT, study.OUT.with_suffix(".csv")):
                content = path.read_bytes()
                path.write_bytes(content + b" ")
                with self.assertRaisesRegex(ValueError, path.name):
                    study.write(report, check=True)
                self.assertEqual(path.read_bytes(), content + b" ")
                path.unlink()
                with self.assertRaisesRegex(ValueError, path.name):
                    study.write(report, check=True)
                self.assertFalse(path.exists())
                path.write_bytes(content)
