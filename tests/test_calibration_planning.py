import math
import unittest

from ucode.calibration_planning import binomial_tail, minimum_groups, planning_table


class CalibrationPlanningTests(unittest.TestCase):
    def test_exact_tail_matches_direct_enumeration(self):
        for n in (1, 5, 25, 160):
            for e in (0, 1, 2, 5):
                target = sum(
                    math.comb(n, j) * 0.1**j * 0.9 ** (n - j) for j in range(min(n, e) + 1)
                )
                self.assertAlmostEqual(binomial_tail(n, e, 0.1), target, places=12)

    def test_smallest_sufficient_group_count(self):
        for e in (0, 1, 2, 5):
            n = minimum_groups(e, 0.10, 0.05 / 147)
            self.assertLessEqual(binomial_tail(n, e, 0.10), 0.05 / 147)
            self.assertGreater(binomial_tail(n - 1, e, 0.10), 0.05 / 147)
        self.assertEqual(minimum_groups(0, 0.10, 0.05 / 147), 76)

    def test_registered_rule_is_unchanged(self):
        from ucode.contract_protocol import load_contract_protocol

        p = load_contract_protocol("configs/contract_protocol.json")
        result = planning_table(p)
        self.assertEqual(result["hoeffding_sensitivity_zero_error_groups"], 400)
        self.assertEqual(result["primary_exact_binomial"][0]["accepted_groups"], 76)
        self.assertFalse(result["authorizes_release"])

    def test_conditional_power_skips_no_smaller_count(self):
        from ucode.calibration_planning import power_plan, exact_upper_bound
        delta = .05/147
        self.assertAlmostEqual(exact_upper_bound(76, 0, delta), 1-delta**(1/76))
        self.assertEqual(exact_upper_bound(2, 2, delta), 1)
        for true, expected in ((.01, 120), (.02, 173), (.03, 236), (.05, 523)):
            plan = power_plan(true, .10, delta)
            self.assertEqual(plan["accepted_groups"], expected)
            self.assertGreaterEqual(plan["achieved_power"], .8)
            # Independent linear scan of all earlier counts and critical values.
            critical = -1
            for n in range(1, expected):
                while binomial_tail(n, critical + 1, .1) <= delta:
                    critical += 1
                if critical >= 0:
                    self.assertLess(binomial_tail(n, critical, true), .8)

    def test_invalid_inputs(self):
        for inputs in [
            (-1, 0.1, 0.05),
            (1, 0, 0.05),
            (1, 1, 0.05),
            (1, 0.2, 0),
            (1, 0.2, 1),
            (0, 0.1, float("nan")),
        ]:
            with self.assertRaises(ValueError):
                minimum_groups(*inputs)
