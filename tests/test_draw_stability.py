"""Single-draw and pooled replay of synthetic numeric committees."""
from fractions import Fraction as F
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import draw_stability as study
from scripts import replay_query_behavior_snapshot as replay
from synthetic_two_draw import SnapshotCase


class CommitteeTests(unittest.TestCase):
    def test_random_ties_and_duplicate_responses(self):
        # Both inputs split two distinct behaviors. One catches one response,
        # the other catches three, so taking only the first maximizer is biased.
        truth = (0,) * len(replay.QUERY_INPUTS)
        first = (1, 0) + truth[2:]
        second = (0, 1) + truth[2:]
        selection = {"selection_seed": 0, "slots": [], "vectors": []}
        for i, outputs in enumerate((first, second, second, second)):
            selection["slots"].append(dict(task_id="t01", condition="examples", replicate=1,
                                           status="sparse_passing", candidate_id=i))
            selection["vectors"].append(dict(candidate_id=i, outputs=outputs))
        frozen = study.freeze_committees(selection)["draw_1"][0]
        task = study.score_task(*frozen, truth)
        self.assertEqual(task["maximizing_inputs"], list(replay.QUERY_INPUTS[:2]))
        self.assertEqual(task["counts"]["wrong_responses"], 4)
        self.assertEqual(task["counts"]["wrong_behaviors"], 2)
        arms = task["arms"]
        self.assertEqual(arms[study.TIED]["expected_wrong_response_detections"], 2)
        self.assertEqual(arms[study.TIED]["expected_wrong_behavior_detections"], 1)
        self.assertEqual(arms[study.UNIFORM]["response_detection_rate"], F(1, 14))
        self.assertEqual(arms[study.HALF]["response_detection_rate"], F(2, 7))

    def test_zero_error_denominators_and_unanimity(self):
        truth = (0,) * len(replay.QUERY_INPUTS)
        wrong = (1,) + truth[1:]
        empty = study.score_task("empty", {}, (), [], truth)
        exact = study.score_task("exact", {}, (truth,), replay.QUERY_INPUTS, truth)
        unanimous = study.score_task("wrong", {}, (wrong, wrong), replay.QUERY_INPUTS, truth)
        for task, spend in ((empty, 0), (exact, 1)):
            self.assertEqual(task["counts"]["query_spend_per_arm"], spend)
            for values in task["arms"].values():
                self.assertEqual(values["expected_wrong_response_detections"], 0)
                self.assertIsNone(values["response_detection_rate"])
                self.assertIsNone(values["behavior_detection_rate"])
        for values in unanimous["arms"].values():
            self.assertEqual(values["response_detection_rate"], F(1, 14))
        report = study.summarize([empty, exact, unanimous])
        self.assertEqual(report["robustness"][study.HALF]["response"]["undefined_after_omitting"],
                         ["wrong"])

    def test_validation_before_selection(self):
        with patch.object(study, "freeze_committees") as freeze:
            with patch.object(replay, "load_snapshot", return_value={}):
                with self.assertRaises(ValueError):
                    study.analyze()
            freeze.assert_not_called()


class SnapshotTests(SnapshotCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.report = study.analyze(cls.path)
        cls.groups = cls.report["groups"]

    def test_file_digest_enforced(self):
        with patch.object(study, "FILE_SHA256", "0" * 64):
            with self.assertRaises(ValueError):
                study.analyze(self.path)

    def test_examples_only_and_exact_rates(self):
        self.assertIs(self.report["retrospective"], True)
        self.assertEqual(self.report["condition"], "examples")
        # Every wrong row misses one input. Draw 2 has four wrong responses
        # caught for certain and six in unanimous committees.
        expected = {
            "draw_1": ((120, 15, 7, 4, 5), (F(1, 14), F(25, 98), F(8, 49)),
                       (F(1, 14), F(2, 7), F(5, 28))),
            "draw_2": ((120, 16, 10, 6, 6), (F(1, 14), F(31, 70), F(9, 35)),
                       (F(1, 14), F(15, 28), F(17, 56))),
            "pooled": ((240, 31, 17, 9, 6), (F(1, 14), F(5, 7), F(11, 28)),
                       (F(1, 14), F(85, 126), F(47, 126))),
        }
        self.assertEqual(self.groups.keys(), expected.keys())
        for name, (counts, response, behavior) in expected.items():
            group = self.groups[name]
            self.assertEqual([t["task_id"] for t in group["tasks"]], list(replay.TASK_IDS))
            summary = group["aggregate"]
            keys = ("assigned_slots", "sparse_passing_responses", "wrong_responses",
                    "wrong_behaviors", "query_spend_per_arm")
            self.assertEqual(tuple(summary["counts"][k] for k in keys), counts)
            for unit, rates in (("response", response), ("behavior", behavior)):
                self.assertEqual(tuple(summary["arms"][a][f"{unit}_detection_rate"]
                                       for a in (study.UNIFORM, study.TIED, study.HALF)), rates)

    def test_matches_existing_replay(self):
        result = replay.replay_snapshot(replay.load_snapshot(self.path,
                                                             expected_sha256=study.FILE_SHA256))
        original = result["original"]["by_condition"]["examples"]
        pooled = result["pooled"]["examples_condition_one_query_replay"]
        comparisons = [(self.groups["draw_1"]["aggregate"], original),
                       (self.groups["pooled"]["aggregate"], pooled)]
        comparisons.extend(zip(self.groups["draw_1"]["tasks"], original["tasks"]))
        for actual, saved in comparisons:
            for key, value in saved["counts"].items():
                if key in actual["counts"]:
                    self.assertEqual(actual["counts"][key], value)
            for arm, baseline in ((study.UNIFORM, "uniform_random"),
                                  (study.HALF, "guarded_frontier_lambda_0_5")):
                for key, value in actual["arms"][arm].items():
                    self.assertEqual(replay._json_value(value), saved["baselines"][baseline][key])

    def test_effects_and_every_task_omission(self):
        contributors = {"draw_1": ["t01"], "draw_2": ["t01", "t05"],
                        "pooled": ["t01", "t05", "t07", "t09"]}
        for name, group in self.groups.items():
            deletions = group["leave_one_task_out"]
            self.assertEqual([r["excluded_task_id"] for r in deletions], list(replay.TASK_IDS))
            for arm in (study.TIED, study.HALF):
                for unit in study.UNITS:
                    summary = group["robustness"][arm][unit]
                    self.assertEqual(summary["nonzero_effect_task_ids"], contributors[name])
                    self.assertEqual(summary["nonpositive_after_omitting"],
                                     ["t01"] if name == "draw_1" else [])
                    key = f"wrong_{unit}s"
                    total = f"expected_wrong_{unit}_detections"
                    rates = []
                    for task, deletion in zip(group["tasks"], deletions):
                        overall = group["aggregate"]
                        retained = overall["counts"][key] - task["counts"][key]
                        self.assertEqual(deletion[key], retained)
                        delta = (overall["arms"][arm][total] - task["arms"][arm][total]
                                 - overall["arms"][study.UNIFORM][total]
                                 + task["arms"][study.UNIFORM][total])
                        rates.append(delta / retained)
                        result = deletion["effects_vs_uniform"][arm]
                        self.assertEqual(result[f"{unit}_expected_detection_difference"], delta)
                        self.assertEqual(result[f"{unit}_rate_difference"], rates[-1])
                    self.assertEqual(summary["minimum_rate_difference"], min(rates))
                    self.assertEqual(summary["maximum_rate_difference"], max(rates))


if __name__ == "__main__":
    unittest.main()
