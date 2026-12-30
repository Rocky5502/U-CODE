"""Checks for four-source selection and paired held-out model evaluation."""

from fractions import Fraction as F
import json
import unittest
from unittest.mock import patch

from scripts import heldout_model as study


def panel(*rows):
    return dict(m=len(rows[0]) if rows else 3, partitions=[list(map(int, row)) for row in rows])


class SelectionTests(unittest.TestCase):
    def test_recode_after_visible_filter_and_deduplicate_within_source(self):
        source = panel("4251", "2004", "6004", "2004", "6008", "0000")
        renamed = panel("4251", "0090", "3090", "0090", "3096", "8092")
        for p in (source, renamed):
            self.assertEqual(study.opaque_rows(p, 1),
                             ((1, 1, 1), (2, 1, 1), (1, 1, 1), (2, 1, 2), (3, 1, 3)))
            self.assertEqual(study.source_gini(p, 1), {0: F(5, 8), 1: 0, 2: F(5, 8)})

    def test_normalize_each_source_and_count_repeated_panels_separately(self):
        # The first column wins by 1/4 to 3/16. Raw split counts would pick the second.
        a = panel("000", "010")
        b = panel("000", "001", "002", "003")
        choices = study.freeze([a, a, b, panel()], 0)
        self.assertEqual(choices.consensus, (0,))
        self.assertEqual(choices.random_source, ((0,), (0,), (1,), (0, 1)))
        result = study.score(choices, [(1, 0)])
        self.assertEqual((result.consensus, result.random_source), (1, F(5, 8)))

    def test_ties_draw_a_source_before_drawing_a_maximizer(self):
        choices = study.freeze([panel("0000", "0101"), panel("1000"),
                                panel("0000"), panel("0110", "0110")], 0)
        self.assertEqual(choices.consensus, (0, 2))
        result = study.score(choices, [(1, 0, 0)])
        self.assertEqual((result.consensus, result.random_source), (F(1, 2), F(3, 8)))

    def test_only_informative_panel_cannot_vote_for_itself(self):
        for target in study.MODELS:
            panels = {t: panel() for t in study.MODELS}
            panels[target] = panel("000", "001", "001", "002", "010", "100")
            scored = study.score_mask(panels, 0)
            self.assertEqual(set(scored), {target})
            result = scored[target]
            self.assertEqual(result.wrong_survivors, 3)
            self.assertEqual(result.rewards, {0: F(1, 3), 1: F(2, 3)})
            self.assertEqual((result.consensus, result.random_source), (F(1, 2), F(1, 2)))


class AggregationTests(unittest.TestCase):
    def setUp(self):
        choices = study.Choices((0,), ((0,), (0,), (0,), (1,)))
        self.win = study.score(choices, [(1, 0)])
        self.loss = study.score(choices, [(0, 1)])

    def test_position_uses_unit_problem_weight_and_fits_each_visible_index(self):
        # At visible index 0, B has weight 1 and A has weight 1/2. A is alone at index 1.
        scores = study.problem_rates({"a": {0: self.loss, 1: self.loss}, "b": {0: self.win}})
        self.assertEqual(scores["a"]["position"], F(1, 2))
        self.assertEqual(scores["b"]["position"], 1)
        overall = study.compare(scores.values())
        self.assertEqual(overall["rates"]["position"], F(3, 4))
        self.assertEqual(overall["rates"]["consensus"], F(1, 2))
        self.assertEqual(overall["differences_pp"]["consensus_minus_position"], -25)

    def test_paired_deletion_reweights_each_target_on_its_own_problems(self):
        groups = {t: {"a": {0: self.loss}, "b": {0: self.win}} for t in study.MODELS}
        groups["Seed"] = {"a": {0: self.win}, "b": {0: self.loss}, "c": {0: self.win}}
        result = study.summarize(groups, ["a", "b", "c", "empty"])
        self.assertEqual(result["macro"]["rates"]["consensus"], F(8, 15))
        self.assertEqual(result["macro"]["differences_pp"]["consensus_minus_random_source"],
                         F(5, 3))
        self.assertEqual(result["targets"]["Seed"]["paired_problems"]["random_source"],
                         dict(positive=2, tied=0, negative=1))
        loo = result["leave_one_problem_out_pp"]
        self.assertEqual(loo["consensus_minus_random_source"],
                         dict(min=-15, max=20, defined=4,
                              by_problem=dict(a=20, b=-15, c=0, empty=F(5, 3))))
        self.assertEqual(loo["consensus_minus_uniform"]["by_problem"],
                         dict(a=40, b=-30, c=0, empty=F(10, 3)))

    def test_alignment_and_target_specific_eligibility(self):
        key = ("q", "tests", "order")
        models = {}
        for t in study.MODELS:
            order = "other" if t == "AZR" else "order"
            models[t] = {key: panel("00000000", "00111111"),
                         ("unmatched", "tests", order): panel("01111111")}
        models["Seed"][key] = panel("00000000", "01111111")
        data = study.analyze(models)
        self.assertEqual(data["aligned"], 1)
        for t in study.MODELS:
            primary = data["primary"]["targets"][t]
            self.assertEqual(primary["masks"], 1 if t == "Seed" else 2)
            self.assertEqual(data["shared"]["targets"][t]["masks"], 1)
        for item in data["primary"]["leave_one_problem_out_pp"].values():
            self.assertEqual(item, dict(min=None, max=None, defined=0, by_problem={"q": None}))

        models["Seed"][key] = panel("00000000")
        data = study.analyze(models)
        self.assertIsNone(data["primary"]["macro"])
        self.assertIsNone(data["primary"]["targets"]["Seed"]["rates"])
        self.assertEqual(data["primary"]["targets"]["AZR"]["masks"], 2)
        self.assertEqual(data["shared"]["targets"]["AZR"]["masks"], 0)


class ReplayTests(unittest.TestCase):
    def test_shared_masks_reproduce_natural_voting_and_both_controls(self):
        # Exact observed, uniform and oracle rates from common_support.json.
        expected = {
            "CodeContests": (239, 65, 189, F(47566235933, 60540480000),
                             F(859950389, 1261260000), F(208044101, 270270000)),
            "LiveCodeBench": (460, 96, 391, F(2451533181359, 3390266880000),
                              F(573047309, 1100736000), F(276572287, 412776000)),
        }
        datasets = study.run()["datasets"]
        for name, (aligned, tasks, masks, natural, uniform, position) in expected.items():
            with self.subTest(dataset=name):
                self.assertEqual(datasets[name]["aligned"], aligned)
                shared = datasets[name]["shared"]
                for target in study.MODELS:
                    counts = shared["targets"][target]
                    self.assertEqual((counts["tasks"], counts["masks"]), (tasks, masks))
                rates = shared["macro"]["rates"]
                self.assertEqual((rates["random_source"], rates["uniform"], rates["position"]),
                                 (natural, uniform, position))

    def test_check_rejects_stale_bytes_without_overwriting(self):
        with patch.object(study, "OUT") as out:
            report = {"b": F(1, 3), "a": 2}
            study.write(report)
            payload = out.write_bytes.call_args.args[0]
            self.assertEqual(json.loads(payload), {"a": 2, "b": "1/3"})
            out.read_bytes.return_value = payload
            study.write(dict(reversed(report.items())), check=True)
            out.read_bytes.return_value = payload + b" "
            with self.assertRaisesRegex(ValueError, "stale"):
                study.write(report, check=True)
            out.write_bytes.assert_called_once()
