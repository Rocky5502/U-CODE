"""Exact checks for the eight-test sensitivity analysis."""

from fractions import Fraction as F
import json
import unittest
from unittest.mock import patch

from scripts import common_support, window_study as study


def panel(*strings):
    return dict(m=8, partitions=[list(map(int, s)) for s in strings])


def task(*strings):
    return {name: panel(*strings) for name in study.MODELS}


class WindowTests(unittest.TestCase):
    def test_project_before_classifying_and_deduplicating(self):
        # On the first three tests the first two rows merge and the last
        # becomes exact. At visible 0, removal chooses 2 and insertion ties.
        rows = {"q": task("01000000", "01000001", "01100000", "00000001")}
        masks = study.frames(rows, (0, 1, 2))["q"]
        self.assertEqual(set(masks), {0, 2})
        item = masks[0]["Seed"]
        self.assertEqual(item["reward"], {1: 1, 2: F(1, 2)})
        self.assertEqual((item["observed"], item["removed"], item["inserted"]),
                         (F(3, 4), F(1, 2), F(3, 4)))

    def test_omitted_choice_remains_available_on_the_original_mask(self):
        # Only the omitted first test distinguishes the two full voters.
        rows = {"q": task("10100000", "20100000")}
        window = study.analyze(rows)["windows"]["omit_1"]
        reduced, matched = window["reduced"], window["eight_on_reduced_masks"]
        self.assertEqual(window["positions"], list(range(2, 9)))
        self.assertEqual((reduced["masks"], matched["masks"]), (6, 6))
        self.assertEqual(reduced["rates"]["observed"], F(1, 6))
        self.assertEqual(matched["rates"]["observed"], 1)
        self.assertEqual(matched["rates"]["removed"], 1)
        self.assertEqual(reduced["effects_pp"]["inserted_minus_removed"]["mean"], F(250, 3))

    def test_exact_mask_pairing_and_refit_after_eligibility_changes(self):
        # Two problems need position 0 and outvote the third on six shared
        # masks. After omission only the third remains, requiring position 2.
        rows = {"a": task("10000000"), "b": task("10000000"), "c": task("00100000")}
        result = study.analyze(rows)
        self.assertEqual(result["base"]["rates"]["oracle"], F(5, 7))
        window = result["windows"]["omit_1"]
        for key in ("reduced", "eight_on_reduced_masks"):
            row = window[key]
            self.assertEqual((row["tasks"], row["masks"], row["rates"]["oracle"]), (1, 6, 1))
        self.assertEqual(window["eight_on_reduced_masks"]["rates"]["observed"], F(1, 7))

    def test_fifth_model_can_drop_masks_and_all_support(self):
        rows = {"q": dict(task("00100000"), AZR=panel("01100000", "00000001"))}
        result = study.analyze(rows)
        self.assertEqual(result["base"]["masks"], 7)
        for key in ("reduced", "eight_on_reduced_masks"):
            self.assertEqual(result["windows"]["first_3"][key]["masks"], 1)
            empty = result["windows"]["omit_3"][key]
            self.assertEqual(empty, dict(tasks=0, masks=0, rates=None, effects_pp=None))

    def test_count_responses_once_per_base_problem_before_collapsing(self):
        rows = {"q": task("00000010", "00000010", "00000001", "00000000", "01000000"),
                "excluded": dict(task("00000001"), AZR=panel("00000000"))}
        result = study.analyze(rows)
        self.assertEqual(result["base"]["tasks"], 1)
        self.assertEqual(result["responses"], dict(total=25, first_six_exact=20,
                                                   later_failing=15, eight_exact=5))

    def test_equal_problem_weight_and_target_specific_fit_match_common_support(self):
        rows = {"many": dict(task("00100000"), Qwen=panel("01000000")),
                "one": dict(task("01000000", "00000000"), Seed=panel("01111111")),
                "other": task("00100000", "00200000", "00000000")}
        expected = common_support.analyze(rows)
        base = study.analyze(rows)["base"]
        self.assertEqual((base["tasks"], base["masks"]), (3, 14))
        for arm, rate in base["rates"].items():
            self.assertEqual(rate, expected["rates"][arm])
        for key, effect in base["effects_pp"].items():
            ref = expected["effects"][key]
            self.assertEqual(effect, dict(ref, mean=100 * ref["mean"]))

    def test_reject_incomplete_panels_and_truncated_rows(self):
        partial = task("01000000")
        del partial["Seed"]
        for panels in (partial, dict(task("01000000"), Seed=panel("0100000"))):
            with self.assertRaises(ValueError):
                study.analyze({"q": panels})

    def test_offline_reversals_and_all_windows(self):
        expected = {
            "CodeContests": ("omit_1", "observed_minus_oracle", (65, 189), (60, 144),
                             (F(964357309, 605404800), F(-128860199, 199584000),
                              F(-826465267, 558835200))),
            "LiveCodeBench": ("first_6", "removed_minus_oracle", (96, 391), (85, 254),
                              (F(-66255328259, 76281004800), F(164975381, 66830400),
                               F(809820589, 381180800))),
        }
        report = study.run()
        for dataset, (label, effect, original, paired, gains) in expected.items():
            result = report[dataset]
            base, windows = result["base"], result["windows"]
            self.assertEqual((base["tasks"], base["masks"]), original)
            self.assertEqual(set(windows), {f"omit_{i}" for i in range(1, 9)} |
                             {f"first_{i}" for i in range(3, 8)})
            self.assertEqual(windows["first_7"], windows["omit_8"])
            for window in windows.values():
                a, b = window["reduced"], window["eight_on_reduced_masks"]
                self.assertEqual((a["tasks"], a["masks"]), (b["tasks"], b["masks"]))
                for row in (a, b):
                    self.assertGreater(row["effects_pp"]["inserted_minus_removed"]["mean"], 0)
            reduced = windows[label]["reduced"]
            self.assertEqual((reduced["tasks"], reduced["masks"]), paired)
            conditions = (base, reduced, windows[label]["eight_on_reduced_masks"])
            self.assertEqual(tuple(c["effects_pp"][effect]["mean"] for c in conditions), gains)

    def test_check_is_exact_and_read_only(self):
        with patch.object(study, "run", return_value={"rate": F(1, 7)}), \
                patch.object(study, "OUT") as out, patch("builtins.print"), patch("sys.stderr"):
            study.main([])
            payload = out.write_bytes.call_args.args[0]
            self.assertEqual(json.loads(payload), {"rate": "1/7"})
            out.is_file.return_value = True
            out.read_bytes.return_value = payload
            study.main(["--check"])
            out.read_bytes.return_value = payload + b" "
            with self.assertRaises(SystemExit):
                study.main(["--check"])
            out.is_file.return_value = False
            with self.assertRaises(SystemExit):
                study.main(["--check"])
            out.write_bytes.assert_called_once()
