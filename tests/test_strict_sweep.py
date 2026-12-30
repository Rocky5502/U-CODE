"""Hand-scored full records and an in-memory five-panel release."""
import csv
from fractions import Fraction as F
from hashlib import sha256
from itertools import permutations
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import model_import, model_sweep, strict_sweep as sweep


def matrix(*rows):
    return dict(m=len(rows[0]), attempted=16, partitions=[list(map(int, r)) for r in rows],
                rejected={"missing_or_error": 16 - len(rows)})


def complete(q, *rows, order="b"):
    task = matrix(*rows)
    task.update(task_hash=q * 64, normalized=q * 64, test_hash="e" * 64, widths=[task["m"]])
    return dict(data=task, order=order * 64,
                exposure=dict(examples=[], pairs=[], prompt=[], question=[]))


def prefix(q):
    row = complete(q, "00000001")
    row["data"] = dict(row["data"], m=12, excluded="unequal_lengths",
                       prefix=matrix("00000001"))
    for field in ("partitions", "rejected"):
        del row["data"][field]
    return row


class ScoreTests(unittest.TestCase):
    def test_equal_task_weights_across_widths_and_whole_task_deletions(self):
        pairs = [("win", matrix("011", "021"), matrix("010")),
                 ("loss", matrix("0010", "0020"), matrix("0001")),
                 ("tie", matrix("00000000"), matrix("00000001")),
                 ("no wrong target", matrix("00000"), matrix("00000"))]
        r = sweep.analysis(iter(pairs))
        self.assertEqual((r["matched"], r["n"], r["without_masks"]), (4, 3, 1))
        self.assertEqual(r["matched_widths"], {"3": 1, "4": 1, "5": 1, "8": 1})
        self.assertEqual(r["widths"], {"3": 1, "4": 1, "8": 1})
        self.assertEqual((r["possible_masks"], r["masks"], r["excluded_masks"]), (20, 10, 10))
        # The effects are +1/2, -1/3 and 0 on one, two and seven masks.
        # Pooling masks would give a negative effect.
        self.assertEqual((r["gini"], r["uniform"]), (F(8, 21), F(41, 126)))
        gain = r["gain"]
        self.assertEqual(gain["macro_mean"], F(1, 18))
        self.assertEqual([gain[k] for k in ("positive", "tied", "negative")], [1, 1, 1])
        self.assertEqual(gain["leave_one_task_out_mean"], dict(min=F(-1, 6), max=F(1, 4)))

    def test_ties_and_distinct_wrong_targets_on_the_same_mask(self):
        source = matrix("0111", "0221", "0111")
        target = matrix("0100", "0100", "0001", "0000")
        r = sweep.analysis([("q", source, target)])
        self.assertEqual((r["n"], r["masks"], r["gini"], r["uniform"]),
                         (1, 1, F(1, 4), F(1, 3)))
        self.assertIsNone(r["gain"]["leave_one_task_out_mean"])

    def test_undefined_with_no_matches_or_no_eligible_masks(self):
        for pairs in ([], [("q", matrix("111"), matrix("010"))]):
            result = sweep.analysis(pairs)
            self.assertEqual((result["matched"], result["n"], result["masks"]), (len(pairs), 0, 0))
            for key in ("gini", "uniform", "gain"):
                self.assertIsNone(result[key])

    def test_bad_pairs_or_missing_masks_are_detected(self):
        a = matrix("010")
        for pairs in ([("q", a, matrix("0100"))], [("q", prefix("b")["data"], a)],
                      [("q", a, a), ("q", a, a)]):
            with self.assertRaises(ValueError):
                sweep.analysis(pairs)
        with patch.object(sweep.position, "masks", return_value=[]):
            with self.assertRaisesRegex(ValueError, "masks"):
                sweep.analysis([("q", a, a)])


class ReplayTests(unittest.TestCase):
    def setUp(self):
        # Only the checked-in source lists are real. No assembled files are read.
        self.docs, originals, orders = {}, {}, {}
        for model in model_import.MODELS:
            small = complete("a", "011", "021", order="d" if model == "AZR" else "b")
            if model == "DeepSeek":
                small = complete("a", "010")
            wide = complete("b", "00000001" if model in ("DeepSeek", "AZR") else "00000000")
            duplicate = dict(data=dict(task_hash="c" * 64, normalized="c" * 64, m=0,
                                       attempted=0, excluded="schema"))
            datasets = {"CodeContests": [prefix("f")],
                        "LiveCodeBench": [small, wide, complete("c", "0100"), duplicate, prefix("d")]}
            if model in sweep.audit.MODELS:
                originals[model] = {k: [row["data"] for row in v] for k, v in datasets.items()}
                orders[model] = {"CodeContests": ["b" * 64], "LiveCodeBench": [None] * 4 + ["b" * 64]}
                for rows in datasets.values():
                    for row in rows:
                        row["data"] = {"task_hash": row["data"]["task_hash"]}
            files = model_import.manifest(model)
            self.docs[model + ".json"] = dict(
                model=model, revision=model_import.src.cf.REV,
                datasets=datasets, sources_sha256=sha256(model_import.src.encode(files)).hexdigest())

        read_bytes = Path.read_bytes
        encode = model_import.src.encode

        def read(path):
            if path.parent != model_import.ROOT or path.name == "sources.json":
                return read_bytes(path)
            if path.name == "digests.json":
                return encode({k: sha256(encode(v)).hexdigest() for k, v in self.docs.items()})
            return encode(self.docs[path.name])

        for p in (patch.object(Path, "read_bytes", read),
                  patch.object(sweep.study, "load", side_effect=originals.__getitem__),
                  patch.object(sweep.audit, "load", return_value=orders)):
            p.start()
            self.addCleanup(p.stop)

    def test_inventory_order_and_duplicates_preserve_panel_denominators(self):
        report = sweep.run()
        for panel in report["panels"]["LiveCodeBench"].values():
            self.assertEqual(panel["records"], 5)
            self.assertEqual(panel["complete"]["widths"], {"3": 1, "4": 1, "8": 1})
            self.assertEqual((panel["unique_complete"], panel["ambiguous_complete"]), (2, 1))
        results = report["strict"]["LiveCodeBench"]
        # AZR differs in order on question A. Other pairs can still use it.
        self.assertEqual(results["Seed_to_AZR"]["matched_widths"], {"8": 1})
        forward, reverse = results["Seed_to_DeepSeek"], results["DeepSeek_to_Seed"]
        self.assertEqual((forward["matched"], forward["n"], forward["masks"]), (2, 2, 8))
        self.assertEqual((reverse["matched"], reverse["n"], reverse["masks"]), (2, 1, 1))
        self.assertEqual(forward["gain"]["macro_mean"], F(1, 4))
        self.assertIsNone(reverse["gain"]["leave_one_task_out_mean"])

    def test_reject_changed_question_or_full_test_inventory_even_with_fresh_digest(self):
        row = self.docs["Qwen.json"]["datasets"]["LiveCodeBench"][0]
        for key in ("test_hash", "task_hash"):
            with patch.dict(row["data"], {key: "f" * 64}), self.assertRaisesRegex(
                    ValueError, "inventory"):
                sweep.run()

    def test_reject_disagreement_with_audited_panel_counts(self):
        panels, report = model_sweep.load()
        report["integrity"]["CodeContests"]["AZR"]["records"] += 1
        with patch.object(model_sweep, "load", return_value=(panels, report)):
            with self.assertRaisesRegex(ValueError, "counts differ"):
                sweep.run()

    def test_exact_reports_cover_every_direction_and_check_is_read_only(self):
        with (TemporaryDirectory() as tmp, patch("builtins.print"),
              patch.object(sweep, "OUT", Path(tmp) / "study" / "strict_sweep.json")):
            out, table = sweep.OUT, sweep.OUT.with_suffix(".csv")
            with self.assertRaisesRegex(ValueError, out.name):
                sweep.main(["--check"])
            self.assertFalse(out.parent.exists())
            sweep.main([])
            sweep.main(["--check"])
            data = json.loads(out.read_bytes())["strict"]
            self.assertEqual(set(data), {"CodeContests", "LiveCodeBench"})
            expected = {f"{a}_to_{b}" for a, b in permutations(model_import.MODELS, 2)}
            for directions in data.values():
                self.assertEqual(set(directions), expected)
            self.assertIsNone(data["CodeContests"]["AZR_to_Seed"]["gain"])
            self.assertEqual(data["LiveCodeBench"]["Seed_to_DeepSeek"]["gini"], "4/7")
            with table.open(newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 40)
            for row in rows:
                self.assertEqual(row["visible"], "1")
                if row["dataset"] == "CodeContests":
                    self.assertEqual(row["source_records"], "1")
                    self.assertTrue(all(row[k] == "0" for k in ("matched", "n", "masks")))
                    undefined = ("gini", "uniform", "gini_minus_uniform", "loo_min", "loo_max")
                    self.assertTrue(all(row[k] == "" for k in undefined))
                elif row["direction"] == "Seed_to_DeepSeek":
                    self.assertEqual(json.loads(row["widths"]), {"3": 1, "8": 1})
                    self.assertEqual([row[k] for k in ("gini", "uniform", "gini_minus_uniform",
                                                       "loo_min", "loo_max")],
                                     ["4/7", "9/28", "1/4", "0", "1/2"])
            for path in (out, table):
                original = path.read_bytes()
                path.write_bytes(original + b" ")
                with self.assertRaisesRegex(ValueError, path.name):
                    sweep.main(["--check"])
                self.assertEqual(path.read_bytes(), original + b" ")
                path.write_bytes(original)
