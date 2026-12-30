"""Matched detection, tie handling and whole-task deletion for ranking_control."""
from fractions import Fraction as F
from itertools import permutations
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import common_support, model_sweep, ranking_control as study


def panel(*rows):
    return dict(m=len(rows[0]), partitions=[list(map(int, row)) for row in rows])


class RankingTests(unittest.TestCase):
    def test_partial_splits_surround_two_maxima(self):
        # Columns 1 and 6 are unanimous. Only 3 and 4 separate all three voters.
        rows = panel("0111111", "0112211", "0123321")["partitions"]
        choices = study.choices(rows, range(1, 7))
        self.assertEqual(choices, dict(gini=(3, 4), any_disagreement=(2, 3, 4, 5)))
        reward = {2: F(1), 3: F(0), 4: F(1, 2), 5: F(0)}
        self.assertEqual(study.score(choices["gini"], reward),
                         dict(uniform=F(1, 4), earliest=0, latest=F(1, 2)))
        self.assertEqual(study.score(choices["any_disagreement"], reward),
                         dict(uniform=F(3, 8), earliest=1, latest=0))

    def test_unanimity_falls_back_before_breaking_ties(self):
        # Only index 0 is visible. At index 1 both targets fail, at 2 and 3 only one.
        data = study.analyze({"q": {"a": panel("0111"), "b": panel("0100")}})
        self.assertEqual(data["details"]["q"]["visible"], [0])
        for arm in ("observed", "removed"):
            for tie, rate in (("uniform", F(2, 3)), ("earliest", 1), ("latest", F(1, 2))):
                row = data["results"][arm][tie]
                self.assertEqual((row["gini"], row["any_disagreement"]), (rate, rate))
                self.assertEqual((row["gain"], row["tied"], row["deletion"]), (0, 1, None))

    def test_exact_votes_change_only_the_source_and_duplicates_have_no_weight(self):
        # A's maximum moves from index 2 to 1 when an exact row is present.
        # B fails only at 2. The reverse direction scores on A's four wrong rows.
        wrong = ("010", "020", "011", "022")
        task = {"a": panel(*wrong, "000"), "b": panel("001")}
        data = study.analyze({"q": task})
        duplicate = {"a": panel(*wrong, "000", "000", "022"), "b": panel("001", "001")}
        self.assertEqual(data, study.analyze({"q": duplicate}))
        for arm, gini, baseline in (("observed", F(3, 8), F(5, 8)),
                                    ("removed", F(7, 8), F(5, 8)),
                                    ("inserted", F(1, 4), F(1, 2))):
            row = data["results"][arm]["uniform"]
            self.assertEqual((row["gini"], row["any_disagreement"]), (gini, baseline))
            self.assertEqual(row["gain"], gini - baseline)

    def test_match_and_delete_whole_tasks_with_unequal_mask_counts(self):
        wrong = ("0100", "0200", "0110", "0220")
        tasks = {
            "win": {"a": panel(*wrong), "b": panel("0010")},
            "loss": {"a": panel(*wrong, "0000"), "b": panel("0011")},
            "tie": {"a": panel("0100"), "b": panel("0100")},
            "excluded": {"a": panel("0100"), "b": panel("0000")},
        }
        data = study.analyze(tasks)
        self.assertEqual((data["aligned"], data["tasks"], data["masks"]), (4, 3, 6))
        self.assertEqual({key: item["visible"] for key, item in data["details"].items()},
                         dict(win=[0, 3], loss=[0], tie=[0, 2, 3]))
        row = data["results"]["observed"]["uniform"]
        self.assertEqual((row["positive"], row["tied"], row["negative"]), (1, 1, 1))
        self.assertEqual(row["gain"], 0)
        self.assertEqual(row["deletion"], dict(min=F(-1, 8), max=F(1, 8)))
        reduced = [study.analyze({k: v for k, v in tasks.items() if k != omitted})
                   for omitted in data["details"]]
        for arm, ties in data["results"].items():
            for tie, row in ties.items():
                gains = [r["results"][arm][tie]["gain"] for r in reduced]
                self.assertEqual(row["deletion"], dict(min=min(gains), max=max(gains)))

    def test_empty_support_is_undefined_and_width_mismatch_fails(self):
        data = study.analyze({"q": {"a": panel("010"), "b": panel("000")}})
        self.assertEqual((data["tasks"], data["masks"]), (0, 0))
        for row in data["results"]["observed"].values():
            self.assertIsNone(row["gain"])
            self.assertIsNone(row["deletion"])
        with self.assertRaisesRegex(ValueError, "aligned"):
            study.analyze({"q": {"a": panel("000"), "b": panel("0100")}})


def jobs():
    models = model_sweep.MODELS
    panels = {name: panel("010") for name in models}
    panels[models[-1]] = panel("011")
    for dataset in model_sweep.src.SIZES:
        for source, target in permutations(models, 2):
            pairs = [("shared", panels[source], panels[target])]
            if (source, target) != models[:2]:
                pairs.append(("partial", panel("010"), panel("010")))
            yield dataset, source, target, pairs


class ReportTests(unittest.TestCase):
    def test_all_directions_and_fifth_panel_are_required(self):
        cases = list(jobs())
        with patch.object(model_sweep, "sets", return_value=cases):
            data = study.run()["datasets"]
        for row in data.values():
            self.assertEqual((row["aligned"], row["tasks"], row["masks"]), (1, 1, 1))
            self.assertEqual(row["details"]["shared"]["visible"], [0])
            # Four targets fail only at index 1. The fifth also fails at 2.
            self.assertEqual(row["results"]["removed"]["uniform"]["gini"], F(3, 5))
        for invalid in (cases[:-1], cases + cases[:1]):
            with patch.object(model_sweep, "sets", return_value=invalid), self.assertRaises(ValueError):
                study.run()

    def test_check_is_byte_exact_and_never_repairs_a_missing_or_changed_file(self):
        with patch.object(model_sweep, "sets", side_effect=jobs):
            report = study.run()
        with TemporaryDirectory() as tmp, patch.object(study, "OUT", Path(tmp) / "report.json"):
            with self.assertRaisesRegex(ValueError, "report.json"):
                study.write(report, check=True)
            self.assertFalse(study.OUT.exists())
            study.write(report)
            study.write(report, check=True)
            saved = study.OUT.read_bytes()
            for data in json.loads(saved)["datasets"].values():
                self.assertEqual(data["results"]["observed"]["uniform"]["gini"], "3/5")
            study.OUT.write_bytes(saved + b" ")
            with self.assertRaisesRegex(ValueError, "report.json"):
                study.write(report, check=True)
            self.assertEqual(study.OUT.read_bytes(), saved + b" ")

    def test_released_panels_match_common_support_per_problem(self):
        reference = common_support.run()
        for name, data in study.run()["datasets"].items():
            expected = reference[name]
            self.assertEqual(data["details"].keys(), expected["details"].keys())
            for key in ("aligned", "tasks", "masks"):
                self.assertEqual(data[key], expected[key])
            for key, task in data["details"].items():
                for arm in study.ARMS:
                    self.assertEqual(task["results"][arm]["uniform"]["gini"],
                                     expected["details"][key][arm])
            for ties in data["results"].values():
                for row in ties.values():
                    self.assertIsInstance(row["gain"], F)
                    self.assertEqual(row["gain"], row["gini"] - row["any_disagreement"])
                    self.assertEqual(row["positive"] + row["negative"] + row["tied"], data["tasks"])
                    self.assertGreater(row["deletion"]["min"], 0)
