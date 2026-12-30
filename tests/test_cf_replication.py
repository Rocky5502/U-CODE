"""Full-list admission, paired comparisons and deterministic Codeforces replay."""

from fractions import Fraction as F
from hashlib import sha256
from itertools import permutations
import json
from statistics import mean
import unittest
from unittest.mock import patch

from scripts import cf_reduction as red
from scripts import cf_replication as rep
from scripts.position_study import choices


def record(width, recorded=None):
    recorded = width if recorded is None else recorded
    return dict(question="Synthetic question", test_input=list(map(str, range(width))),
                test_output=["ref"] * width, test_exe_results=[["ref"] * recorded for _ in range(16)],
                test_bool_table=[[True] * recorded for _ in range(16)])


def panel(*rows):
    return dict(m=len(rows[0]), partitions=[list(map(int, s)) for s in rows],
                test_hash="same", order="same")


def all_models(**items):
    return {model: dict(items) for model in red.MODELS}


class AdmissionTests(unittest.TestCase):
    def test_git_object_header_and_lfs_digest(self):
        data = b"hello\n"
        git = dict(size=6, blobId="ce013625030ba8dba906f756967f9e9ca394464a")
        lfs = dict(size=6, lfs=dict(size=6, sha256=sha256(data).hexdigest()))
        for meta in (git, lfs):
            self.assertEqual(red.verified_digest(data, meta), sha256(data).hexdigest())
            for bad in (b"hello", b"world\n"):
                with self.assertRaises(ValueError):
                    red.verified_digest(bad, meta)

    def test_full_order_beyond_eight_and_no_prefix(self):
        original = record(10)
        a = red.project(original)
        red.validate_task(a)
        original["test_input"][8:] = reversed(original["test_input"][8:])
        b = red.project(original)
        self.assertEqual(a["test_hash"], b["test_hash"])
        self.assertNotEqual(a["order"], b["order"])
        incomplete = red.project(record(10, 8))
        self.assertEqual(incomplete["excluded"], "unequal_lengths")
        self.assertFalse(incomplete.keys() & {"order", "prefix", "partitions"})
        red.validate_task(incomplete)
        with self.assertRaises(ValueError):
            red.validate_task(dict(incomplete, prefix=a))

    def test_row_rejection_and_counting(self):
        obj = record(3)
        obj["test_exe_results"][0][2] = "Runtime Error"
        obj["test_bool_table"][1][1] = 1
        obj["test_exe_results"][2][0] = "wrong"
        result = red.project(obj)
        self.assertEqual(result["rejected"],
                         dict(invalid_flag=1, flag_disagreement=1, missing_or_error=1))
        self.assertEqual(len(result["partitions"]), 13)
        red.validate_task(result)
        with self.assertRaises(ValueError):
            red.validate_task(dict(result, rejected={}))

    def test_duplicate_even_if_one_is_excluded(self):
        complete = red.project(record(4))
        short = red.project(record(2))
        idx, coverage = rep.index([short, complete])
        self.assertEqual(idx, {})
        self.assertEqual(coverage["duplicate_records"], 2)
        self.assertEqual(coverage["full"]["records"], 1)

    def test_require_both_test_hash_and_order(self):
        a = panel("010")
        rows = all_models(good=a, tests=a, order=a, missing=a, short=a)
        rows["AZR"]["tests"] = dict(a, test_hash="other")
        rows["AZR"]["order"] = dict(a, order="other")
        rows["AZR"]["short"] = {"excluded": "fewer_than_three"}
        del rows["Qwen"]["missing"]
        widths, audit = rep.align(rows, red.MODELS)
        self.assertEqual(audit, dict(unique_questions=4, full=3, same_tests=2, same_order=1))
        self.assertEqual(list(widths[3]), ["good"])

    def test_wrong_pin_and_unverified_download_rejected(self):
        with self.assertRaises(ValueError):
            red.sources(red.SOURCES.read_bytes() + b" ")
        with patch.object(red, "fetch", return_value=b"[]"), patch.object(red, "project") as project:
            with self.assertRaises(OSError):
                red.reduce_file("Seed", 0, dict(size=2, blobId="0" * 40), None, attempts=1)
            project.assert_not_called()


class ScoringTests(unittest.TestCase):
    def test_same_masks_and_observed_presence(self):
        # At position zero, deleting the reference makes column two win.
        # Insertion restores a tie. Only Seed originally has that vote.
        voters = panel("010", "011")
        rows = all_models(q=voters)
        rows["Seed"]["q"] = panel("000", "010", "011", "000")
        report = rep.analyze(rows)
        q = report["details"]["q"]
        self.assertEqual(q["visible"], [0, 2])
        self.assertEqual(q["removed"], F(1, 2))
        self.assertEqual(q["inserted"], F(7, 8))
        self.assertEqual(q["actual"], F(1, 2) + F(3, 8) / 5)
        effects = report["overall"]["effects"]
        self.assertEqual(effects["actual_minus_removed"]["mean"], F(3, 40))
        self.assertEqual(effects["inserted_minus_removed"]["mean"], F(3, 8))

    def test_one_missing_wrong_survivor_blocks_primary_only(self):
        rows = all_models(q=panel("010"))
        rows["Seed"]["q"] = panel("000")
        main = rep.analyze(rows)
        self.assertEqual(main["overall"]["aligned"], 1)
        self.assertEqual(main["overall"]["masks"], 0)
        self.assertIsNone(main["by_width"]["3"]["rates"])
        self.assertIsNone(main["overall"]["effects"]["inserted_minus_removed"]["mean"])
        side = rep.analyze(rows, ("Seed", "Qwen"))["overall"]
        self.assertEqual((side["tasks"], side["masks"]), (1, 2))
        self.assertEqual(side["rates"]["gini"], F(1, 2))
        self.assertEqual(side["rates"]["oracle"], 1)
        self.assertEqual(rep.analyze(rows, ("Qwen", "Seed"))["overall"]["tasks"], 0)

    def test_pool_tasks_after_separate_width_fits(self):
        rows = all_models(a=panel("010"), b=panel("010"), c=panel("0010"))
        report = rep.analyze(rows)
        pooled = report["overall"]
        self.assertEqual((pooled["tasks"], pooled["masks"]), (3, 7))
        self.assertEqual(pooled["rates"]["uniform"], F(4, 9))
        self.assertEqual(pooled["rates"]["learned"], F(7, 9))
        self.assertEqual(pooled["rates"]["oracle"], 1)
        self.assertEqual(report["by_width"]["4"]["rates"]["learned"], F(1, 3))
        self.assertEqual(report["by_width"]["3"]["rates"]["learned"], 1)


class ReleaseTests(unittest.TestCase):
    def test_seed_anchor_checks_excluded_records_and_order(self):
        shard = json.loads((red.ROOT / "Seed.json").read_bytes())[0]
        red.anchor(shard)
        shard["tasks"].reverse()
        with self.assertRaises(ValueError):
            red.anchor(shard)
        shard["tasks"].reverse()
        next(t for t in shard["tasks"] if "excluded" in t)["attempted"] += 1
        with self.assertRaises(ValueError):
            red.anchor(shard)

    def test_independent_gini_on_each_admitted_task(self):
        # Use the original count-based Gini policy instead of pair disagreement.
        # Work directly from the flattened panels in release order.
        panels = red.load()
        details = rep.run()["primary"]["details"]
        eligible = set()
        for records in zip(*panels.values(), strict=True):
            self.assertEqual(len({t["task_hash"] for t in records}), 1)
            if any("partitions" not in t for t in records):
                continue
            self.assertEqual(len({(t["test_hash"], t["order"]) for t in records}), 1)
            q, width = records[0]["task_hash"], records[0]["m"]
            scores = {"actual": [], "removed": [], "inserted": []}
            visible = []
            for i in range(width):
                wrong = [{tuple(r) for r in t["partitions"] if any(r) and r[i] == 0}
                         for t in records]
                if not all(wrong):
                    continue
                visible.append(i)
                for s, t in permutations(range(5), 2):
                    arms = dict(actual=records[s]["partitions"], removed=wrong[s],
                                inserted=wrong[s] | {(0,) * width})
                    for name, votes in arms.items():
                        cols = choices(dict(m=width, partitions=votes), (i,))["gini"]
                        scores[name].append(F(sum(r[j] != 0 for r in wrong[t] for j in cols),
                                              len(wrong[t]) * len(cols)))
            if visible:
                eligible.add(q)
                self.assertEqual(visible, details[q]["visible"])
                for name, values in scores.items():
                    self.assertEqual(mean(values), details[q][name])
        self.assertEqual(eligible, set(details))
