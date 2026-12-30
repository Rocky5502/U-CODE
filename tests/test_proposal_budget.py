"""Independent slot enumeration and held-out checks for the matched budget."""

from collections import Counter
from fractions import Fraction as F
from itertools import combinations, product
from math import prod
import unittest
from unittest.mock import patch

from scripts import proposal_budget as study


def panel(*rows, width=3):
    return dict(m=len(rows[0]) if rows else width, attempted=16,
                rejected=dict(missing_or_error=16 - len(rows)),
                partitions=[list(map(int, row)) for row in rows])


def brute_scores(p, visible):
    """Enumerate actual slot indices and compute uncentered Gini by frequencies."""
    slots = p["partitions"] + [None] * sum(p["rejected"].values())
    scores = Counter()
    for selected in combinations(slots, 4):
        voters = {tuple(r) for r in selected if r is not None and r[visible] == 0}
        vector = []
        for j in range(p["m"]):
            if j != visible:
                counts = Counter(r[j] for r in voters)
                value = 1 - F(sum(n * n for n in counts.values()), len(voters)**2) if voters else F()
                vector.append(72 * value)
        scores[tuple(vector)] += 1
    return scores


class SelectionTests(unittest.TestCase):
    def test_all_slots_and_multiplicities_match_enumeration(self):
        mixed = panel("4251", "2004", "6004", "2004", "6008", "0000")
        mixed["rejected"] = dict(invalid_flag=2, missing_or_error=7, flag_disagreement=1)
        full = panel(*("0000", "1000", "3004", "6008") * 4)
        for p in (mixed, full, panel(width=4)):
            observed = study.source(p, 1)
            expected = Counter()
            for scores, count in brute_scores(p, 1).items():
                expected[tuple(x - scores[0] for x in scores)] += count
            self.assertEqual(observed.scores, expected)
            self.assertEqual(observed.scores.total(), 1820)
        # Relabel every hidden answer, including the all-zero survivor.
        renamed = panel("4251", "0090", "3090", "0090", "3096", "8092")
        self.assertEqual(study.source(mixed, 1), study.source(renamed, 1))

    def test_joint_distribution_matches_cartesian_product_of_slot_histograms(self):
        panels = [panel("00000", "00000", "01000", "00101", "01101", "11111"),
                  panel("00000", "01011", "01000", "00001", "00010", "01011", "10000"),
                  panel("00000", "00010", "01110", "01210", "01110", "01111", "01111", "10000"),
                  panel("00000", "00100", "00110", "00111", "00001", "02000", "12000")]
        expected = Counter()
        for draw in product(*(brute_scores(p, 0).items() for p in panels)):
            vectors, counts = zip(*draw)
            total = [sum(col) for col in zip(*vectors)]
            best = max(total)
            expected[tuple(j for j, x in enumerate(total) if x == best)] += prod(counts)
        consensus, single = study.freeze([study.source(p, 0) for p in panels])
        self.assertEqual(expected.total(), 1820**4)
        self.assertEqual(consensus, expected)
        self.assertEqual(single, Counter({(1,): 2, (0, 1, 3): 1, (0, 2, 3): 1}))

    def test_repeated_sources_draw_independently_and_empty_sources_remain(self):
        a = study.source(panel("000", "010"), 0)
        empty = study.source(panel("100"), 0)
        # Both useful slots appear with probability 1/20. Otherwise both columns tie.
        result = study.score(study.freeze([a] * 4), [(1, 0)])
        self.assertEqual(result, (1 - F(19, 20)**4 / 2, 1))
        mixed = study.score(study.freeze([a, empty, empty, empty]), [(1, 0)])
        self.assertEqual(mixed, (F(21, 40), F(5, 8)))

    def test_malformed_counts_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "accounting"):
            study.source(dict(panel("000"), rejected={}), 0)
        with self.assertRaisesRegex(ValueError, "accounting"):
            study.source(dict(panel("000"), attempted=15), 0)
        with patch.object(study, "subset_count", return_value=1819):
            with self.assertRaisesRegex(ArithmeticError, "subset count"):
                study.source(panel(), 0)


class AggregationTests(unittest.TestCase):
    def test_target_is_held_out_with_full_panel_and_problem_weight(self):
        a, b = ("a", "tests", "order"), ("b", "tests", "order")
        models = {t: {a: panel(width=8), b: panel(width=8),
                      ("other", "tests", t): panel("01111111")} for t in study.MODELS}
        target = study.MODELS[0]
        models[target][a] = panel("00000000", "01000000", "01000000")
        models[target][b] = panel("01111111")
        data = study.analyze(models)
        self.assertEqual(data["aligned"], 2)
        primary = data["primary"]
        self.assertIsNone(primary["macro"])
        row = primary["targets"][target]
        self.assertEqual((row["tasks"], row["masks"], row["wrong_survivors"]), (2, 8, 8))
        # On a, each of seven masks scores 1/7. The only mask on b scores 1.
        self.assertEqual(row["rates"], dict(consensus=F(4, 7), random_source=F(4, 7)))
        self.assertEqual(row["paired_problems"]["random_source"], dict(positive=0, tied=2, negative=0))

    def test_deletions_respect_target_denominators(self):
        win, loss = study.Rates(F(1), F(0)), study.Rates(F(0), F(1))
        tasks = {t: dict(a=win, b=loss) for t in study.MODELS}
        tasks[study.MODELS[0]] = dict(a=loss, c=win)
        # Dropping a gives -60, dropping b gives 80, dropping c gives -20.
        self.assertEqual(study.deletion_range(tasks, ["a", "b", "c", "absent"]),
                         dict(min=-60, max=80, defined=4))
        tasks[study.MODELS[0]] = dict(a=loss)
        self.assertEqual(study.deletion_range(tasks, ["a"]), dict(min=None, max=None, defined=0))

    def test_check_compares_exact_sorted_bytes_without_rewriting(self):
        with patch.object(study, "OUT") as out:
            study.write({"b": F(1, 3), "a": 2})
            payload = out.write_bytes.call_args.args[0]
            self.assertEqual(payload, b'{\n  "a": 2,\n  "b": "1/3"\n}\n')
            out.read_bytes.return_value = payload
            study.write({"a": 2, "b": F(1, 3)}, check=True)
            out.read_bytes.return_value = payload + b" "
            with self.assertRaisesRegex(ValueError, "stale"):
                study.write({"a": 2, "b": F(1, 3)}, check=True)
            out.write_bytes.assert_called_once()


class ReplayTests(unittest.TestCase):
    def test_primary_counts_and_single_source_means_match_heldout_replay(self):
        # Independent reference values keep the test runnable without a prior report.
        expected = {
            "CodeContests": (239, F(388432741423317413, 505176887255040000), {
                "AZR": (88, 286, 413, F(122781899, 149022720)),
                "DeepSeek": (128, 522, 1091, F(17925545651, 23843635200)),
                "Qwen": (134, 524, 1044, F(6114039797, 7942233600)),
                "ReasonFlux": (139, 603, 1302, F(23952841727, 32365872000)),
                "Seed": (143, 561, 1180, F(918924437, 1210809600)),
            }),
            "LiveCodeBench": (460, F(182929329464847116959, 263440355664245760000), {
                "AZR": (151, 700, 1045, F(225804223, 319636800)),
                "DeepSeek": (230, 1149, 2782, F(2009968171, 2835495936)),
                "Qwen": (226, 1144, 2557, F(243507824503, 348272870400)),
                "ReasonFlux": (264, 1362, 3352, F(70871282893, 103272744960)),
                "Seed": (280, 1415, 3207, F(30006802817, 44706816000)),
            }),
        }
        datasets = study.run()["datasets"]
        for name, (aligned, baseline, counts) in expected.items():
            with self.subTest(benchmark=name):
                self.assertEqual(datasets[name]["aligned"], aligned)
                primary = datasets[name]["primary"]
                self.assertEqual(primary["macro"]["rates"]["random_source"], baseline)
                for t, reference in counts.items():
                    row = primary["targets"][t]
                    self.assertEqual((row["tasks"], row["masks"], row["wrong_survivors"],
                                      row["rates"]["random_source"]), reference)
                    self.assertEqual(sum(row["paired_problems"]["random_source"].values()),
                                     row["tasks"])
