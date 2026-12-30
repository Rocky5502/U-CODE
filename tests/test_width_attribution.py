"""Check committee attribution with hand-scored masks and the public panels."""

from fractions import Fraction as F
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import common_support, width_attribution as study


def panel(*rows):
    return dict(m=len(rows[0]), partitions=[list(map(int, row)) for row in rows])


def same(*rows):
    return {name: panel(*rows) for name in study.MODELS}


class WidthTests(unittest.TestCase):
    def test_equal_problem_weights_and_signed_gains_on_fixed_targets(self):
        # On q only index 0 is shared. Seed switches from a uniform tie to
        # missing every other target. Insertion also helps the other sources.
        q = dict(same("001"), Seed=panel("000", "010", "010", "000", "111"))
        # On t, visible 0 has three wrong vectors and gains 1/6. Visible 2
        # has only 010 and gains 1/2. Both masks together weigh as much as q.
        t = same("010", "011", "021", "000")
        result = study.analyze({"q": q, "t": t})
        self.assertEqual((result["tasks"], result["masks"], result["source_masks"]), (2, 3, 15))
        one, two, many = (result["by_width"][s] for s in ("1", "2", "3+"))
        self.assertEqual((one["tasks"], one["masks"], one["source_masks"]), (2, 2, 10))
        self.assertEqual((one["mass"], two["mass"], many["mass"]), (F(3, 4), 0, F(1, 4)))
        self.assertEqual(one["contribution_pp"], dict(observed_minus_removed=F(15, 2),
                                                      inserted_minus_removed=F(35, 2)))
        for key in ("observed_minus_removed", "inserted_minus_removed"):
            self.assertEqual(two["contribution_pp"][key], 0)
            self.assertEqual(many["contribution_pp"][key], F(25, 6))
        self.assertEqual(one["share_of_gain"]["observed_minus_removed"], F(9, 14))

    def test_width_is_specific_to_source_and_counts_distinct_outputs(self):
        # Index 0 only. DeepSeek splits on index 2, then ties after insertion.
        # Its four targets have detection rates 1 and 1/4, so its contribution
        # is (1 - 1/4) / 2 / 5. Qwen has three outputs with the same failure set.
        q = dict(same("010"), Seed=panel("000", "010", "010"),
                 DeepSeek=panel("010", "011", "011"), Qwen=panel("010", "020", "030"),
                 ReasonFlux=panel("011"))
        result = study.analyze({"q": q})
        groups = result["by_width"]
        self.assertEqual([groups[w]["source_masks"] for w in ("1", "2", "3+")], [3, 1, 1])
        self.assertEqual(groups["2"]["mass"], F(1, 5))
        self.assertEqual(groups["2"]["contribution_pp"],
                         dict(observed_minus_removed=0, inserted_minus_removed=F(15, 2)))
        self.assertEqual(groups["1"]["contribution_pp"],
                         dict(observed_minus_removed=F(25, 4), inserted_minus_removed=F(25, 2)))
        uniform = common_support.analyze({"q": q})["rates"]["uniform"]
        self.assertEqual(result["rates"]["learned"], uniform)

    def test_omission_keeps_the_original_problems_masks_and_position_fits(self):
        # Removing Seed would admit a second mask on each task and a third
        # problem. On the original masks the four remaining targets prefer
        # opposite positions on q and t. Holding either out always misses.
        rows = {"q": dict(same("001"), Seed=panel("000", "010")),
                "t": dict(same("000", "010"), Seed=panel("001")),
                "extra": dict(same("010"), Seed=panel("000"))}
        result = study.analyze(rows)
        self.assertEqual((result["aligned"], result["tasks"], result["masks"]), (3, 2, 2))
        dropped = result["leave_one_model_out"]["Seed"]
        self.assertEqual(dropped["directions"], 12)
        self.assertEqual(dropped["rates"], dict(observed=F(3, 4), removed=F(1, 2),
                                                inserted=1, oracle=F(1, 2), learned=0))
        self.assertEqual(dropped["effects_pp"]["removed_minus_oracle"], 0)
        self.assertEqual(dropped["effects_pp"]["removed_minus_learned"], 50)

    def test_undefined_shares_and_empty_support(self):
        result = study.analyze({"q": same("011")})
        for group in result["by_width"].values():
            self.assertEqual(group["share_of_gain"],
                             dict(observed_minus_removed=None, inserted_minus_removed=None))
        empty = study.analyze({"q": dict(same("010"), Seed=panel("000"))})
        self.assertIsNone(empty["rates"])
        self.assertEqual(empty["leave_one_model_out"], {})
        with self.assertRaisesRegex(ValueError, "five models"):
            study.analyze({"q": {"Seed": panel("011")}})
        with self.assertRaisesRegex(ValueError, "positions"):
            study.analyze({"q": dict(same("010"), Seed=panel("0000"))})

    def test_public_rates_match_common_support_and_all_omissions_balance(self):
        report = study.run()
        reference = common_support.run()
        for name, (n, masks, widths) in {"CodeContests": (65, 189, [367, 187, 391]),
                                       "LiveCodeBench": (96, 391, [645, 377, 933])}.items():
            row = report[name]
            self.assertEqual((row["tasks"], row["masks"]), (n, masks))
            groups = row["by_width"]
            self.assertEqual([groups[w]["source_masks"] for w in ("1", "2", "3+")], widths)
            self.assertEqual(sum(g["mass"] for g in groups.values()), 1)
            for gain in ("observed_minus_removed", "inserted_minus_removed"):
                self.assertEqual(sum(g["contribution_pp"][gain] for g in groups.values()),
                                 row["effects_pp"][gain])
            drops = row["leave_one_model_out"]
            self.assertEqual(set(drops), set(study.MODELS))
            for method, rate in row["rates"].items():
                self.assertEqual(rate, reference[name]["rates"][method])
                # Every pair occurs in three omissions and each target in four.
                self.assertEqual(sum(d["rates"][method] for d in drops.values()), 5 * rate)
            for dropped in drops.values():
                self.assertEqual(dropped["directions"], 12)
                self.assertGreater(dropped["effects_pp"]["removed_minus_learned"], 0)
            above = {m for m, d in drops.items() if d["effects_pp"]["removed_minus_oracle"] > 0}
            self.assertEqual(above, {"AZR"} if name == "LiveCodeBench" else set())

    def test_check_is_read_only_and_detects_stale_bytes(self):
        with (
            TemporaryDirectory() as folder,
            patch.object(study, "OUT", Path(folder) / "out.json"),
            patch.object(study, "run", return_value={"sample": F(1, 3)}),
            patch("sys.stderr"), patch("sys.stdout"),
        ):
            with self.assertRaises(SystemExit):
                study.main(["--check"])
            self.assertFalse(study.OUT.exists())
            study.main([])
            study.main(["--check"])
            stale = study.OUT.read_bytes() + b" "
            study.OUT.write_bytes(stale)
            with self.assertRaises(SystemExit):
                study.main(["--check"])
            self.assertEqual(study.OUT.read_bytes(), stale)
