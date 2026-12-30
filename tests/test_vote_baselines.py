"""Offline checks for the matched vote baselines."""
from fractions import Fraction
import unittest

from scripts import vote_baselines as study
from synthetic_two_draw import SnapshotCase


class VoteTests(unittest.TestCase):
    def test_exact_entropy_tie_between_different_partitions(self):
        # (4,1,1,1,1) and (2,2,2,2) both have product 256.
        rows = tuple((0, i) for i in range(4)) + tuple((i + 1, i) for i in range(4))
        choices = study.freeze_choices(rows)
        self.assertEqual(choices["shannon_vote_entropy"], (0, 1))
        self.assertEqual(choices["least_confidence"], (1,))
        self.assertEqual(choices["gini"], (1,))
        self.assertEqual(study.freeze_choices(rows[::-1] + rows[:4]), choices)

    def test_tied_modes_and_uniform_positive_ties(self):
        rows = ((0, 0, 0), (0, 1, 1), (1, 0, 0), (1, 2, 2))
        choices = study.freeze_choices(rows)
        self.assertEqual(choices["least_confidence"], (0, 1, 2))
        self.assertEqual(choices["gini"], (1, 2))
        self.assertEqual(choices["shannon_vote_entropy"], (1, 2))
        panel = {"p": (rows, choices)}
        result = study.summarize(panel, {"p": (0, 0, 2)})["behaviors"]
        self.assertEqual(result["expected_detections"]["gini"], "5/2")
        self.assertEqual(result["expected_detections"]["least_confidence"], "7/3")
        self.assertEqual(result["wrong"], 4)

    def test_empty_unanimous_and_no_mismatch(self):
        rows = ((1, 0, 0),) * 3
        for policy in study.POLICIES:
            self.assertEqual(study.freeze_choices(())[policy], ())
            self.assertEqual(study.freeze_choices(rows)[policy], (0, 1, 2))
        panels = {"a": ((), study.freeze_choices(())), "b": (rows, study.freeze_choices(rows))}
        correct = study.summarize(panels, {"a": rows[0], "b": rows[0]})
        self.assertEqual(correct["query_spend_per_policy"], 1)
        self.assertIsNone(correct["behaviors"]["detection_rate"]["uniform"])
        wrong = study.summarize(panels, {"a": rows[0], "b": (0, 0, 0)}, responses=True)
        self.assertEqual(wrong["behaviors"]["expected_detections"]["gini"], "1/3")
        self.assertEqual(wrong["responses"]["expected_detections"]["gini"], "1")

    def test_oracle_is_one_input_per_panel_and_per_metric(self):
        # Behavior optimum is the second input, response optimum the first.
        rows = ((1, 0),) * 3 + ((0, 1), (0, 2), (0, 0))
        choices = study.freeze_choices(rows)
        result = study.summarize({"p": (rows, choices)}, {"p": (0, 0)}, responses=True)
        self.assertEqual(choices["gini"], (1,))
        self.assertEqual(result["behaviors"]["detection_rate"]["oracle_ceiling"], "2/3")
        self.assertEqual(result["responses"]["detection_rate"]["oracle_ceiling"], "3/5")
        self.assertEqual(result["responses"]["detection_rate"]["gini"], "2/5")


class StudyTests(SnapshotCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.report = study.run()

    def test_matches_reference_inclusion_control(self):
        control = study.inclusion.summarize(study.inclusion.mutation_panels())
        for condition, entropy, least in (("absent", "4211/42", "1976/21"),
                                          ("present", "109", "1601/15")):
            panel = self.report["mutation"][condition]
            self.assertEqual(panel["query_spend_per_policy"], 21)
            score = panel["behaviors"]
            self.assertEqual(score["wrong"], 159)
            self.assertEqual(score["detection_rate"]["gini"], control[condition])
            self.assertEqual(score["detection_rate"]["uniform"], control["uniform"])
            expected = score["expected_detections"]
            self.assertEqual(expected["oracle_ceiling"], "118")
            self.assertEqual(expected["shannon_vote_entropy"], entropy)
            self.assertEqual(expected["least_confidence"], least)

    def test_synthetic_examples(self):
        # AABTT ties on the first two inputs. Pooling in ACC makes the
        # first input the unique maximizer, exposing five of six wrong rows.
        self.assertEqual(set(self.report["hosted"]), {"original-examples", "pooled-examples"})
        for group, spend, behaviors, responses in (
            ("original-examples", 5, (4, "2/7", "3/4"), (7, "25/98", "6/7")),
            ("pooled-examples", 6, (9, "85/126", "7/9"), (17, "5/7", "15/17")),
        ):
            panel = self.report["hosted"][group]
            self.assertEqual(panel["committees"], 24)
            self.assertEqual(panel["query_spend_per_policy"], spend)
            for policy in ("least_confidence", "shannon_vote_entropy"):
                self.assertEqual(panel["committees_with_different_ties_from_gini"][policy], 0)
            for metric, (wrong, gini, ceiling) in (("behaviors", behaviors), ("responses", responses)):
                self.assertEqual(panel[metric]["wrong"], wrong)
                rates = panel[metric]["detection_rate"]
                self.assertEqual(rates["uniform"], "1/14")
                self.assertEqual(rates["oracle_ceiling"], ceiling)
                for policy in ("least_confidence", "shannon_vote_entropy", "gini"):
                    self.assertEqual(rates[policy], gini)

    def test_entropy_and_gini_differ_on_one_mutation_task(self):
        for panel in self.report["mutation"].values():
            differences = {key: ties for key, ties in panel["vote_rule_disagreements"].items()
                           if ties["shannon_vote_entropy"] != ties["gini"]}
            self.assertEqual(list(differences), ["composed_lower_bounded_distance-2-sparse"])
            self.assertEqual(next(iter(differences.values()))["shannon_vote_entropy"], [2])

    def test_report_reproduces_and_rates_use_pooled_denominators(self):
        self.assertEqual(study.run(), self.report)
        for group in ("mutation", "hosted"):
            for panel in self.report[group].values():
                for metric in ("behaviors", "responses"):
                    if metric not in panel:
                        continue
                    score = panel[metric]
                    ceiling = Fraction(score["detection_rate"]["oracle_ceiling"])
                    for policy, total in score["expected_detections"].items():
                        rate = Fraction(score["detection_rate"][policy])
                        self.assertEqual(rate, Fraction(total) / score["wrong"])
                        self.assertLessEqual(rate, ceiling)
