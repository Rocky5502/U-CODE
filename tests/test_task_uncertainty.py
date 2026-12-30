"""Check the paired task bootstrap on hand-scored panels and released data."""

from fractions import Fraction as F
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import common_support, task_uncertainty as study


OBS = "observed_minus_removed"
INS = "inserted_minus_removed"


def panel(*rows):
    return dict(m=len(rows[0]), partitions=[list(map(int, row)) for row in rows])


class TaskUncertaintyTests(unittest.TestCase):
    def test_tasks_get_equal_weight_after_averaging_masks_and_directions(self):
        models = "abcde"
        # Only mask 0 is shared on q. Source a loses 1/2 against each
        # other target. Inserting on b-e gains 1/4 per source on average.
        q = {m: panel("001") for m in models}
        q["a"] = panel("000", "010")
        # Two eligible masks gain 1/6 and 1/2 on every direction.
        t = {m: panel("010", "011", "021", "000") for m in models}
        excluded = dict(t, a=panel("000"))
        support = common_support.analyze({"q": q, "t": t, "excluded": excluded})
        self.assertEqual(support["masks"], 3)
        data = study.analyze(support["details"], replicates=50)
        self.assertEqual(data["tasks"], 2)
        self.assertEqual(data["task_effects_pp"], {
            "q": {OBS: -10, INS: 10}, "t": {OBS: F(100, 3), INS: F(100, 3)}})
        self.assertEqual(data["effects"][OBS]["mean_pp"], F(35, 3))
        self.assertEqual(data["effects"][INS]["mean_pp"], F(65, 3))
        self.assertEqual(data["effects"][OBS]["delete_one_range_pp"], [-10, F(100, 3)])

    def test_paired_draws_and_interpolated_percentiles_in_sorted_task_order(self):
        rows = {
            "c": dict(observed="1/2", removed="1/2", inserted="71/100"),
            "a": dict(observed="4/5", removed="1/2", inserted="1/2"),
            "b": dict(observed="1/5", removed="1/2", inserted="31/50")}
        data = study.analyze(rows, replicates=5)
        self.assertEqual(data, study.analyze(dict(reversed(rows.items())), replicates=5))
        # Seed 2027 draws aba, acb, bca, bab, cab. The ordered means are
        # [-10, 0, 0, 0, 10] and [4, 8, 11, 11, 11] percentage points.
        obs, ins = data["effects"][OBS], data["effects"][INS]
        self.assertEqual(obs["bootstrap_95_pp"], [-9, 9])
        self.assertEqual(ins["bootstrap_95_pp"], [F(22, 5), 11])
        self.assertEqual(ins["bootstrap_distribution_pp"],
                         dict(min=4, q1=8, median=11, q3=11, max=11))
        self.assertEqual(obs["task_distribution_pp"],
                         dict(min=-30, q1=-15, median=0, q3=15, max=30))
        self.assertEqual(ins["delete_one_range_pp"], [6, F(33, 2)])

    def test_exact_signs_and_constant_contrast_ignore_position_fields(self):
        half = F(1, 2)
        rows = {k: dict(observed=half + F(k, 10**30), removed=half, inserted=half,
                        oracle=None, learned="unused") for k in (-1, 0, 1)}
        effects = study.analyze(rows, replicates=20)["effects"]
        self.assertEqual(set(effects), {OBS, INS})
        self.assertEqual([effects[OBS][k] for k in ("positive", "tied", "negative")], [1, 1, 1])
        self.assertEqual(effects[INS]["tied"], 3)
        self.assertEqual(effects[INS]["bootstrap_95_pp"], [0, 0])

    def test_empty_and_singleton_support_and_missing_rates(self):
        self.assertEqual(study.analyze({})["effects"], {})
        row = dict(observed=1, removed=0, inserted=1)
        effect = study.analyze({"q": row})["effects"][OBS]
        self.assertEqual(effect["mean_pp"], 100)
        self.assertIsNone(effect["delete_one_range_pp"])
        self.assertIsNone(effect["bootstrap_95_pp"])
        with self.assertRaisesRegex(ValueError, "matched"):
            study.analyze({"q": row, "r": dict(observed=1, removed=0)})
        with self.assertRaisesRegex(ValueError, "rates"):
            study.analyze({"q": dict(row, inserted=2)})
        with self.assertRaisesRegex(ValueError, "replicates"):
            study.analyze({"q": row}, replicates=1)

    def test_released_effects_agree_with_common_support_and_whole_task_deletion(self):
        reference = common_support.run()
        with patch.object(common_support, "run", return_value=reference):
            report = study.run()
        self.assertEqual(report["method"]["replicates"], 20_000)
        self.assertEqual(report["method"]["seed"], 2027)
        self.assertEqual(len(report["method"]["models"]), 5)
        expected = {"CodeContests": (65, 189, (22, 42, 1), (47, 14, 4)),
                    "LiveCodeBench": (96, 391, (57, 33, 6), (86, 5, 5))}
        self.assertEqual(set(report["datasets"]), set(expected))
        for name, (n, masks, observed, inserted) in expected.items():
            data, source = report["datasets"][name], reference[name]
            self.assertEqual((data["tasks"], data["masks"]), (n, masks))
            self.assertEqual(data["task_effects_pp"].keys(), source["details"].keys())
            for arm, key, signs in (("observed", OBS, observed), ("inserted", INS, inserted)):
                effect = data["effects"][key]
                self.assertEqual(tuple(effect[k] for k in ("positive", "tied", "negative")), signs)
                rates = source["rates"]
                self.assertEqual(effect["mean_pp"], 100 * (rates[arm] - rates["removed"]))
                deltas = [100 * (r[arm] - r["removed"]) for r in source["details"].values()]
                deleted = [sum(deltas[:i] + deltas[i+1:]) / (n-1) for i in range(n)]
                self.assertEqual(effect["delete_one_range_pp"], [min(deleted), max(deleted)])

    def test_check_rejects_missing_or_stale_report_without_writing(self):
        with TemporaryDirectory() as folder, patch.object(study, "OUT", Path(folder) / "test.json"), \
                patch.object(study, "run", return_value={"mean_pp": F(1, 3)}), \
                patch("sys.stderr"), patch("sys.stdout"):
            with self.assertRaises(SystemExit):
                study.main(["--check"])
            self.assertFalse(study.OUT.exists())
            study.main([])
            self.assertEqual(json.loads(study.OUT.read_bytes()), {"mean_pp": 1/3})
            study.main(["--check"])
            stale = study.OUT.read_bytes() + b" "
            study.OUT.write_bytes(stale)
            with self.assertRaises(SystemExit):
                study.main(["--check"])
            self.assertEqual(study.OUT.read_bytes(), stale)


if __name__ == "__main__":
    unittest.main()
