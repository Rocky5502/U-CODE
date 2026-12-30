"""Small offline fixtures for the five-panel replay. No assembled files needed."""

from collections import Counter
import csv
from fractions import Fraction as F
from hashlib import sha256
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import model_sweep as sweep


def matrix(*rows):
    return dict(m=8, attempted=16, partitions=list(rows),
                rejected={"missing_or_error": 16 - len(rows)})


def record(q, *, tests="a", order="b", prompt=None):
    task = dict(task_hash=q * 64, normalized=q * 64, test_hash=tests * 64,
                m=12, widths=[8], attempted=16, excluded="unequal_lengths",
                prefix=matrix([0, 0, 0, 1, 1, 1, 1, 1], [0, 0, 0, 2, 1, 1, 1, 1]))
    return dict(data=task, order=order * 64,
                exposure=dict(examples=[0], pairs=[], prompt=prompt, question=[]))


def complete(q):
    row = record(q)
    task = row["data"]
    task.pop("excluded")
    task.update(task.pop("prefix"))
    return row


def excluded(q):
    return dict(data=dict(task_hash=q * 64, normalized=q * 64, m=0, attempted=0, excluded="schema"))


class PanelTests(unittest.TestCase):
    def test_alignment_counts_all_occurrences_and_keeps_exposures_by_side(self):
        left, stats = sweep.index_panel([
            record("a", prompt=[2]), record("b"), record("c"), record("d"),
            excluded("d"), complete("e"), record("f")])
        right, _ = sweep.index_panel([
            record("d"), record("c", tests="f"), record("b", order="d"), record("a"), complete("e")])
        self.assertEqual(stats["records"], 7)
        self.assertEqual(stats["prefix"]["records"], 5)
        self.assertEqual(stats["prefix"]["rejected"], {"missing_or_error": 70})
        self.assertEqual(stats["prefix"]["retained_rows"], 10)
        self.assertEqual(stats["ambiguous_prefix"], 1)
        self.assertEqual(stats["complete"]["widths"], {"8": 1})
        self.assertEqual(stats["excluded"], {"schema": 1})
        panel = {model: right for model in sweep.MODELS}
        panel["Seed"] = left
        match = sweep.alignment(panel, "Seed", "DeepSeek")
        self.assertEqual((match["same_question"], match["same_tests"], match["matched"]), (3, 2, 1))
        with patch.object(sweep, "load", return_value=({"toy": panel}, {})):
            jobs = list(sweep.sets())
        self.assertEqual(len(jobs), 20)
        dataset, a, b, pairs = jobs[0]
        self.assertEqual((dataset, a, b), ("toy", "Seed", "DeepSeek"))
        self.assertIsInstance(pairs, list)
        (key, source, target), = pairs
        self.assertEqual(key, "a" * 64)
        self.assertEqual(source["exposure"]["prompt"], [2])
        self.assertIsNone(target["exposure"]["prompt"])
        self.assertEqual(source["partitions"], record("a")["data"]["prefix"]["partitions"])
        reverse = next(p for _, x, y, p in jobs if (x, y) == (b, a))
        self.assertEqual(reverse, [(key, target, source)])

    def test_anchor_restores_old_matrices_and_checks_order_only_for_prefix(self):
        rows = [record("a"), complete("b"), excluded("c")]
        original = [r["data"] for r in rows]
        sparse = [dict(r, data={"task_hash": r["data"]["task_hash"]}) for r in rows]
        orders = ["b" * 64, None, None]
        self.assertEqual(sweep.index_panel(sparse, original, orders), sweep.index_panel(rows))
        for bad in (sparse[:2], sparse[::-1], [dict(sparse[0], order="c" * 64), *sparse[1:]], rows):
            with self.subTest(length=len(bad)), self.assertRaisesRegex(ValueError, "anchor"):
                sweep.index_panel(bad, original, orders)

    def test_reject_malformed_prefix_exposure_and_row_counts(self):
        for path, value in [
                (("order",), "z" * 64), (("data", "test_hash"), "short"),
                (("data", "m"), 8), (("data", "widths"), [7, 8]),
                (("data", "prefix", "m"), 7), (("data", "prefix", "rejected"), {"bad": 14}),
                (("data", "prefix", "rejected"), {"invalid_flag": 13}),
                (("data", "prefix", "partitions", 0), [0] * 7),
                (("data", "prefix", "partitions", 1, 2), True),
                (("exposure", "prompt"), [8]), (("exposure", "prompt"), [1, 1]),
                (("exposure", "examples"), [False]), (("exposure", "pairs"), [1])]:
            row = record("a")
            part = row
            for key in path[:-1]:
                part = part[key]
            part[path[-1]] = value
            with self.subTest(path=path), self.assertRaises(ValueError):
                sweep.index_panel([row])


class ScoreTests(unittest.TestCase):
    def test_unequal_policies_and_refitted_deletions(self):
        # Three common passing positions allow one triple and three singleton masks.
        # The source splits at the only target error, a different index per task.
        pairs = []
        for j in (3, 4):
            row = [0, 0, 0, 1, 1, 1, 1, 1]
            other, target = row.copy(), [0] * 8
            other[j], target[j] = 2, 1
            pairs.append((str(j), matrix(row, other), matrix(target)))
        pairs.append(("empty", matrix(), matrix([0, 1] * 4)))
        frames = sweep.score(("toy", "L", "R", pairs))[-1]
        for k, masks, uniform in (("1", 6, F(1, 7)), ("3", 2, F(1, 5))):
            frame = frames[k]
            self.assertEqual((frame["tasks"], frame["masks"], frame["without_masks"]), (2, masks, 1))
            rates = frame["rates"]
            self.assertEqual((rates["gini"], rates["uniform"], rates["oracle"], rates["learned"]),
                             (1, uniform, F(1, 2), 0))
            self.assertEqual(frame["differences"]["oracle"]["positive"], 2)
            self.assertEqual(frame["refitted_deletion_range"], {"min": 0, "max": 0})
            self.assertNotIn("details", frame)
        for row in sweep.position.rows({"toy": {"L_to_R": frames}}):
            self.assertEqual(row["gini_minus_oracle_pp"], "50.000000")
            self.assertEqual(row["refitted_loo_min_pp"], "0.000000")
            self.assertEqual(row["refitted_loo_max_pp"], "0.000000")

    def test_losses_and_ties_survive_compaction(self):
        # One undivided vote ties all hidden positions. Only the second task
        # has an error everywhere, so uniform breaks even there and loses on A.
        source = matrix([0] + [1] * 7)
        pairs = [("a", source, matrix([0, 1] + [0] * 6)), ("b", source, source)]
        frames = sweep.score(("toy", "L", "R", pairs))[-1]
        diff = frames["1"]["differences"]["oracle"]
        self.assertEqual((diff["positive"], diff["tied"], diff["negative"]), (0, 1, 1))
        self.assertEqual(diff["macro_mean"], F(-3, 7))
        self.assertEqual(frames["3"]["tasks"], 0)

    def test_independent_disagreement_stops_report_even_for_equal_means(self):
        m = record("a")["data"]["prefix"]
        pairs = [("q", m, m)]
        changed = sweep.check.recompute(pairs, 1)
        changed["details"]["q"]["learned"] = F(999)
        with patch.object(sweep.check, "recompute", return_value=changed):
            with self.assertRaisesRegex(ValueError, "details.q.learned"):
                sweep.score(("toy", "L", "R", pairs))

    def test_worker_limits(self):
        for workers in (0, 9, True):
            with self.assertRaises(ValueError):
                sweep.run(workers)


class ReplayTests(unittest.TestCase):
    def setUp(self):
        # Read the pinned source lists, but provide all five toy panels in memory.
        original = {"CodeContests": [record("a")], "LiveCodeBench": [complete("c")]}
        self.docs = {}
        for model in sweep.MODELS:
            datasets = original
            if model in sweep.audit.MODELS:
                datasets = {name: [dict(r, data={"task_hash": r["data"]["task_hash"]}) for r in rows]
                            for name, rows in original.items()}
            files = sweep.model_import.manifest(model)
            self.docs[model + ".json"] = dict(
                model=model, revision=sweep.src.cf.REV, datasets=datasets,
                sources_sha256=sha256(sweep.src.encode(files)).hexdigest())
        orders = {m: {"CodeContests": ["b" * 64], "LiveCodeBench": [None]}
                  for m in sweep.audit.MODELS}
        self.lock_changes = {}
        read_bytes = Path.read_bytes

        def read(path):
            if path.parent != sweep.model_import.ROOT or path.name == "sources.json":
                return read_bytes(path)
            if path.name == "digests.json":
                digests = {name: sha256(sweep.src.encode(doc)).hexdigest()
                           for name, doc in self.docs.items()}
                return sweep.src.encode(digests | self.lock_changes)
            return sweep.src.encode(self.docs[path.name])

        for p in (patch.object(Path, "read_bytes", read),
                  patch.object(sweep.audit, "load", return_value=orders),
                  patch.object(sweep.study, "load", return_value={
                      name: [r["data"] for r in rows] for name, rows in original.items()})):
            p.start()
            self.addCleanup(p.stop)

    def test_locks_and_dataset_bindings(self):
        for key in ("other.json", "Qwen.json"):
            self.lock_changes = {key: "0" * 64}
            with self.assertRaisesRegex(ValueError, "digest"):
                next(sweep.sets())
        self.lock_changes.clear()
        doc = self.docs["AZR.json"]
        for key, value in (("model", "Qwen"), ("revision", "stale"),
                           ("sources_sha256", "0" * 64), ("datasets", {"CodeContests": []})):
            with patch.dict(doc, {key: value}), self.assertRaises(ValueError):
                next(sweep.sets())

    def test_reject_relabelled_datasets_or_different_full_tests_even_with_fresh_digest(self):
        data = self.docs["ReasonFlux.json"]["datasets"]
        swapped = dict(CodeContests=data["LiveCodeBench"], LiveCodeBench=data["CodeContests"])
        for datasets in (swapped, dict(data, CodeContests=[record("a", tests="e")])):
            with patch.dict(self.docs["ReasonFlux.json"], datasets=datasets):
                with self.assertRaisesRegex(ValueError, "ReasonFlux CodeContests.*inventory"):
                    next(sweep.sets())

    def test_serial_and_parallel_exact_reports_and_check_mode(self):
        report = sweep.run()
        parallel = sweep.run(workers=2)
        self.assertEqual(parallel, report)
        with TemporaryDirectory() as tmp, patch.object(sweep, "OUT", Path(tmp) / "model_sweep.json"):
            rows = sweep.write(report)
            sweep.write(parallel, check_only=True)
            self.assertEqual(len(rows), 80)
            for dataset in sweep.src.SIZES:
                for k in ("1", "3"):
                    groups = Counter(row["group"] for row in rows
                                     if row["dataset"] == dataset and row["visible"] == k)
                    self.assertEqual(groups, {"original": 2, "new": 18})
            stored = json.loads(sweep.OUT.read_bytes())
            frame = stored["prefix"]["CodeContests"]["Seed_to_DeepSeek"]["1"]
            self.assertEqual(frame["rates"]["uniform"], "5/7")
            self.assertIsNone(frame["refitted_deletion_range"])
            self.assertNotIn("exposure", sweep.OUT.read_text())
            csv_file = sweep.OUT.with_suffix(".csv")
            flat = list(csv.DictReader(io.StringIO(csv_file.read_text())))
            self.assertEqual(len(flat), 80)
            for row, expected in zip(flat, sweep.position.rows(report["prefix"]), strict=True):
                self.assertEqual({k: row[k] for k in expected}, {k: str(v) for k, v in expected.items()})
                if row["dataset"] == "LiveCodeBench":
                    self.assertEqual((row["matched"], row["tasks"], row["gini_pct"]), ("0", "0", ""))
            for path in (sweep.OUT, csv_file):
                original = path.read_bytes()
                path.write_bytes(original + b" ")
                with self.assertRaisesRegex(ValueError, path.name):
                    sweep.write(report, check_only=True)
                self.assertEqual(path.read_bytes(), original + b" ")
                path.write_bytes(original)
