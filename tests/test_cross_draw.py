"""Offline cross-draw checks with synthetic numeric committees."""
from fractions import Fraction as F
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import cross_draw as cross
from synthetic_two_draw import SnapshotCase


TRUTH = (0,) * len(cross.replay.QUERY_INPUTS)
A = (1, 0) + TRUTH[2:]
B = (0, 1) + TRUTH[2:]
C = (2, 0) + TRUTH[2:]


def score(voters, targets, truth=TRUTH):
    vote = cross.freeze_vote(voters)
    controls = cross.freeze_controls(vote, truth)
    return cross.score_task("t01", vote, controls, targets, truth)


class BlindSelectionTests(unittest.TestCase):
    def test_only_examples_and_only_voting_draw(self):
        selection = {"slots": [], "vectors": []}
        for i, (draw, condition, status, row) in enumerate((
                (1, "examples", "sparse_passing", A),
                (1, "prose", "sparse_passing", B),
                (1, "examples", "sparse_rejected", None),
                (2, "examples", "sparse_passing", C))):
            selection["slots"].append(dict(task_id="t01", condition=condition, replicate=draw,
                                           status=status, candidate_id=i))
            if row is not None:
                selection["vectors"].append(dict(candidate_id=i, outputs=row))
        counts, first = cross.examples_draw(selection, 1)
        self.assertEqual(counts["assigned_slots"], 2)
        self.assertEqual(first["t01"], [A])
        self.assertEqual(cross.examples_draw(selection, 2)[1]["t01"], [C])
        self.assertEqual(cross.freeze_vote(first["t01"]).ties, cross.replay.QUERY_INPUTS)

    def test_freeze_is_independent_of_labels_and_scored_vectors(self):
        # A vs B ties on two inputs. Adding C as a voter would break the tie.
        original = score([A, B], [C])
        changed = score([A, B], [A, B, B], A)
        self.assertEqual(original["maximizing_inputs"]["natural"], cross.replay.QUERY_INPUTS[:2])
        self.assertEqual(original["maximizing_inputs"]["natural"], changed["maximizing_inputs"]["natural"])
        self.assertEqual(original["maximizing_inputs"], score([A, B], [])["maximizing_inputs"])
        self.assertNotEqual(original["maximizing_inputs"]["absent"], changed["maximizing_inputs"]["absent"])
        self.assertEqual(changed["maximizing_inputs"]["reference_added"], cross.replay.QUERY_INPUTS[:2])

    def test_disjoint_removes_all_matching_copies_and_preserves_new_duplicates(self):
        task = score([A, A, B], [A, A, B, C, C, TRUTH])
        self.assertEqual(task["voter_behaviors"], 2)
        self.assertEqual(task["overlapping_wrong_responses"], 3)
        self.assertEqual(task["overlapping_wrong_behaviors"], 2)
        self.assertEqual(task["exact_target_responses"], 1)
        self.assertEqual(task["all"]["response"]["wrong"], 5)
        for unit, n in (("response", 2), ("behavior", 1)):
            result = task["disjoint"][unit]
            self.assertEqual(result["wrong"], n)
            hits = result["expected_detections"]
            self.assertEqual(hits["uniform"], F(n, 14))
            self.assertEqual(hits["natural"], F(n, 2))
            self.assertEqual(hits["guarded"], F(2 * n, 7))

    def test_abstention_and_unanimity_are_different(self):
        empty = score([], [A, A])
        unanimous = score([B], [A])
        exact = score([TRUTH, TRUTH], [A])
        self.assertTrue(all(v == 0 for v in empty["all"]["response"]["expected_detections"].values()))
        self.assertEqual(unanimous["all"]["response"]["expected_detections"]["natural"], F(1, 14))
        self.assertEqual(unanimous["all"]["response"]["expected_detections"]["reference_added"], 0)
        self.assertTrue(cross.queried(exact, "natural"))
        for arm in ("absent", "reference_added"):
            self.assertFalse(cross.queried(exact, arm))
        rates = cross.aggregate([empty, unanimous], "all", "response")
        self.assertEqual(rates["detection_rate"]["uniform"], F(1, 42))
        self.assertEqual(rates["queried_detection_rate"]["uniform"], F(1, 14))
        self.assertIsNone(cross.aggregate([empty], "all", "behavior")["queried_detection_rate"]["uniform"])

    def test_zero_denominators(self):
        for task, scope in ((score([A], []), "all"), (score([A], [TRUTH]), "all"),
                            (score([A], [A]), "disjoint")):
            result = cross.aggregate([task], scope, "behavior")
            self.assertEqual(result["wrong"], 0)
            for key in ("detection_rate", "queried_detection_rate", "rate_difference"):
                self.assertTrue(all(v is None for v in result[key].values()))

    def test_invalid_snapshot_stops_before_selection(self):
        with patch.object(cross.replay, "load_snapshot", return_value={}), \
                patch.object(cross, "freeze_vote") as freeze:
            with self.assertRaises(ValueError):
                cross.analyze()
            freeze.assert_not_called()


class SnapshotTests(SnapshotCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.report = cross.analyze(cls.path)
        cls.directions = cls.report["directions"]

    def test_digest_and_separation(self):
        with patch.object(cross.study, "FILE_SHA256", "0" * 64):
            with self.assertRaises(ValueError):
                cross.analyze(self.path)
        self.assertEqual(set(self.directions), {"1_to_2", "2_to_1"})
        for draw, passing in (("1", 15), ("2", 16)):
            counts = self.report["slots_by_draw"][draw]
            self.assertEqual(counts["assigned_slots"], 120)
            self.assertEqual(counts["sparse_passing_responses"], passing)
        for key, source, target, passing, overlap in (
                ("1_to_2", 1, 2, 16, 1), ("2_to_1", 2, 1, 15, 2)):
            group = self.directions[key]
            self.assertEqual((group["voting_draw"], group["scoring_draw"]), (source, target))
            self.assertEqual([t["task_id"] for t in group["tasks"]], list(cross.replay.TASK_IDS))
            self.assertEqual(sum(t["target_responses"] for t in group["tasks"]), passing)
            self.assertEqual(group["counts"]["overlapping_wrong_responses"], overlap)
            # Only A on t01 occurs in both draws, once in ACC and twice in AABTT.
            self.assertEqual(group["counts"]["overlapping_wrong_behaviors"], 1)

    def test_exact_detections_in_each_direction(self):
        # Wrong units, queried units (natural and controls), then expected
        # hits in fourteenths (natural, absent, added). Each wrong row misses
        # one input, so a query catches 1/14, 7/14 on a two-way tie or 0/14
        # or 14/14 on a unique winner. For example 1 -> 2 catches 3 * 7
        # on t01, zero on t03, and 1 + 2 + 2 on t05, t07 and t09.
        expected = {
            ("1_to_2", "all", "response"): (10, 8, 6, 26, 24, 49),
            ("1_to_2", "all", "behavior"): (6, 5, 4, 17, 16, 28),
            ("1_to_2", "disjoint", "response"): (9, 7, 5, 19, 17, 42),
            ("1_to_2", "disjoint", "behavior"): (5, 4, 3, 10, 9, 21),
            ("2_to_1", "all", "response"): (7, 7, 7, 29, 32, 42),
            ("2_to_1", "all", "behavior"): (4, 4, 4, 15, 16, 28),
            ("2_to_1", "disjoint", "response"): (5, 5, 5, 1, 4, 14),
            ("2_to_1", "disjoint", "behavior"): (3, 3, 3, 1, 2, 14),
        }
        for (key, scope, unit), values in expected.items():
            n, blind, controls, natural, absent, added = values
            result = self.directions[key][scope][unit]
            self.assertEqual(result["wrong"], n)
            self.assertEqual(result["tasks_with_wrong_targets"], 5 if key == "1_to_2" else 3)
            self.assertEqual(result["uniform_rate_without_abstention"], F(1, 14))
            hits = {"uniform": F(blind, 14), "natural": F(natural, 14),
                    "guarded": F(blind + natural, 28), "absent": F(absent, 14),
                    "reference_added": F(added, 14)}
            self.assertEqual(result["expected_detections"], hits)
            for arm, total in hits.items():
                queried = controls if arm in ("absent", "reference_added") else blind
                self.assertEqual(result["detection_rate"][arm], total / n)
                self.assertEqual(result["queried_wrong"][arm], queried)
                self.assertEqual(result["queried_detection_rate"][arm], total / queried)

    def test_abstentions_and_disjoint_task_support(self):
        for key, voters, wrong_voters, nonzero, outcomes in (
            ("1_to_2", {"t01", "t02", "t05", "t07", "t09"}, {"t01", "t05", "t09"},
             ["t01"], (1, 3, 0, 1)),
            ("2_to_1", {"t01", "t02", "t03", "t05", "t07", "t09"}, {"t01", "t03", "t05", "t07", "t09"},
             ["t01", "t05"], (0, 1, 2, 0)),
        ):
            group = self.directions[key]
            for arm in cross.ARMS:
                queried = wrong_voters if arm in ("absent", "reference_added") else voters
                skipped = [task for task in cross.replay.TASK_IDS if task not in queried]
                self.assertEqual(group["counts"]["abstained_task_ids"][arm], skipped)
                self.assertEqual(group["counts"]["abstentions"][arm], len(skipped))
                self.assertEqual(group["counts"]["query_spend"][arm], 24 - len(skipped))
            for unit in cross.study.UNITS:
                queried = group["disjoint"][unit]["queried_tasks_with_wrong_targets"]
                for arm in cross.ARMS:
                    expected = 3 if arm in ("absent", "reference_added") else sum(outcomes[:3])
                    self.assertEqual(queried[arm], expected)
                comparisons = group["disjoint"][unit]["task_comparisons"]
                control = comparisons["reference_added_minus_absent"]
                # Adding the reference helps on t09, hurts on t05 and ties on t01.
                self.assertEqual((control["wins"], control["ties"], control["losses"]), (1, 1, 1))
                self.assertEqual(control["nonzero_task_ids"], ["t05", "t09"])
                natural = comparisons["natural_minus_uniform"]
                fields = ("wins", "ties", "losses", "abstentions_with_wrong_targets")
                self.assertEqual(tuple(natural[field] for field in fields), outcomes)
                self.assertEqual(natural["nonzero_task_ids"], nonzero)

    def test_leave_one_family_out_recomputes_ratios(self):
        pairs = [(f"t{i:02d}", f"t{i + 1:02d}") for i in range(1, 25, 2)]
        for group in self.directions.values():
            omissions = group["leave_one_family_out"]
            self.assertEqual([r["excluded_task_ids"] for r in omissions], pairs)
            tasks = {t["task_id"]: t for t in group["tasks"]}
            for row in omissions:
                self.assertEqual(row["retained_tasks"], 22)
                for scope in cross.SCOPES:
                    for unit in cross.study.UNITS:
                        full = group[scope][unit]
                        removed = [tasks[k][scope][unit] for k in row["excluded_task_ids"]]
                        retained = full["wrong"] - sum(r["wrong"] for r in removed)
                        result = row[scope][unit]
                        self.assertEqual(result["wrong"], retained)
                        for arm, total in full["expected_detections"].items():
                            hits = total - sum(r["expected_detections"][arm] for r in removed)
                            self.assertEqual(result["detection_rate"][arm], hits / retained)
                        rates = result["detection_rate"]
                        self.assertEqual(result["rate_difference"]["natural_minus_uniform"],
                                         rates["natural"] - rates["uniform"])
        omitted = self.directions["1_to_2"]["leave_one_family_out"][0]
        self.assertEqual(omitted["all"]["behavior"]["rate_difference"]["natural_minus_uniform"], 0)

    def test_both_draws_frozen_before_controls_or_scoring(self):
        events = []

        def record(fn):
            def wrapped(*args):
                events.append(fn.__name__)
                return fn(*args)
            return wrapped

        with patch.object(cross, "freeze_vote", record(cross.freeze_vote)), \
                patch.object(cross, "freeze_controls", record(cross.freeze_controls)), \
                patch.object(cross, "score_task", record(cross.score_task)):
            cross.analyze(self.path)
        self.assertEqual(events, ["freeze_vote"] * 48 + ["freeze_controls"] * 48 + ["score_task"] * 48)


if __name__ == "__main__":
    unittest.main()
