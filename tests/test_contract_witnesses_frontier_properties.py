"""Bounded exhaustive properties for the one-query detection frontier."""
from collections import Counter
from fractions import Fraction
from itertools import combinations, product
import math
import unittest

from ucode.contract_witnesses import ContractWitnesses, guarded_query


LAMBDAS = (0.0, 0.125, 0.5, 0.875, 1.0)


def make_case(projection_rows, free_inputs, full_versions=None):
    """Build a small witness record from projections and exact split gains."""
    free_inputs = tuple(free_inputs)
    rows = tuple(tuple(row) for row in projection_rows)
    if any(len(row) != len(free_inputs) for row in rows):
        raise AssertionError("each projected behavior must cover every free input")
    versions = frozenset(rows if full_versions is None else full_versions)
    if len(rows) != len(versions):
        raise AssertionError("the panel must contain one projection per distinct behavior")

    scores = {}
    if rows:
        n = len(rows)
        for column, x in enumerate(free_inputs):
            counts = Counter(row[column] for row in rows)
            scores[x] = float(Fraction(n * n - sum(k * k for k in counts.values()), n * n))
        best = max(scores.values())
        maximizers = tuple(x for x in free_inputs if scores[x] == best)
        selected = maximizers[0] if best > 0 else None
    else:
        scores = dict.fromkeys(free_inputs)
        maximizers = ()
        selected = None

    return ContractWitnesses(
        task_id="property-test",
        group_id="synthetic",
        parameter=0,
        variant="sparse",
        split="test",
        free_inputs=free_inputs,
        versions=versions,
        candidates=(),
        partition_disagreement=scores,
        maximizers=maximizers,
        selected_x=selected,
        fixed_x=free_inputs[0] if free_inputs else None,
    )


def subsets(values):
    values = tuple(values)
    return (
        subset
        for size in range(len(values) + 1)
        for subset in combinations(values, size)
    )


class ContractWitnessFrontierPropertyTests(unittest.TestCase):
    def test_exhaustive_small_panels_obey_frontier_and_fixed_error_law(self):
        """Enumerate all panels of up to three binary behaviors on up to four inputs."""
        checked_panels = 0
        for width in range(1, 5):
            points = tuple(range(width))
            universe = tuple(product((0, 1), repeat=width))
            for size in range(min(3, len(universe)) + 1):
                for rows in combinations(universe, size):
                    case = make_case(rows, points)
                    checked_panels += 1
                    for exploration in LAMBDAS:
                        probabilities = guarded_query(case, exploration)
                        self.assertEqual(tuple(probabilities), points)
                        self.assertAlmostEqual(sum(probabilities.values()), 1.0, places=12)
                        for probability in probabilities.values():
                            self.assertGreaterEqual(
                                probability + 1e-12, exploration / width
                            )

                        if rows:
                            gains = case.partition_disagreement
                            mean_gain = sum(gains.values()) / width
                            maximum_gain = max(gains.values())
                            frontier = (
                                exploration * mean_gain
                                + (1 - exploration) * maximum_gain
                            )
                            achieved = sum(
                                probabilities[x] * gains[x] for x in points
                            )
                            self.assertAlmostEqual(achieved, frontier, places=12)

                            # The feasible polytope has these residual-mass
                            # vertices. No feasible allocation can exceed them.
                            vertex_values = [
                                exploration * mean_gain
                                + (1 - exploration) * gains[x]
                                for x in points
                            ]
                            self.assertAlmostEqual(
                                max(vertex_values), frontier, places=12
                            )

                        maximizers = (
                            set(case.maximizers)
                            if case.selected_x is not None
                            else set(points)
                        )
                        for error_set in subsets(points):
                            detected = sum(probabilities[x] for x in error_set)
                            exact = (
                                exploration * len(error_set) / width
                                + (1 - exploration)
                                * len(set(error_set) & maximizers)
                                / len(maximizers)
                            )
                            self.assertAlmostEqual(detected, exact, places=12)
                            self.assertGreaterEqual(
                                detected + 1e-12,
                                exploration * len(error_set) / width,
                            )
        self.assertGreater(checked_panels, 800)

    def test_empty_singleton_and_unanimous_panels_fall_back_to_uniform(self):
        points = (-2, 3, 8)
        empty = make_case((), points)
        singleton = make_case(((0, 1, 0),), points)

        # The two full behaviors differ at a constrained coordinate while
        # agreeing at the only free input, so the committee is unanimous there.
        unanimous = make_case(
            ((0,), (0,)),
            (3,),
            full_versions=((10, 0), (11, 0)),
        )

        for case in (empty, singleton, unanimous):
            for exploration in LAMBDAS:
                probabilities = guarded_query(case, exploration)
                self.assertEqual(tuple(probabilities), case.free_inputs)
                for probability in probabilities.values():
                    self.assertAlmostEqual(
                        probability, 1 / len(case.free_inputs), places=12
                    )
                self.assertIsNone(case.selected_x)

    def test_tied_nonuniform_gains_split_residual_mass_evenly(self):
        case = make_case(
            (
                (0, 0, 0, 0),
                (0, 0, 0, 1),
                (1, 0, 0, 0),
                (1, 1, 0, 1),
            ),
            (0, 1, 2, 3),
        )
        self.assertEqual(case.maximizers, (0, 3))
        self.assertEqual(case.selected_x, 0)
        self.assertEqual(case.partition_disagreement, {0: 0.5, 1: 0.375, 2: 0.0, 3: 0.5})

        self.assertEqual(
            guarded_query(case, 0), {0: 0.5, 1: 0.0, 2: 0.0, 3: 0.5}
        )
        self.assertEqual(
            guarded_query(case, 0.5),
            {0: 0.375, 1: 0.125, 2: 0.125, 3: 0.375},
        )
        self.assertEqual(
            guarded_query(case, 1), {0: 0.25, 1: 0.25, 2: 0.25, 3: 0.25}
        )

    def test_empty_free_input_domain_returns_no_query(self):
        case = make_case((), ())
        for exploration in LAMBDAS:
            self.assertEqual(guarded_query(case, exploration), {})

    def test_non_probability_exploration_values_are_rejected(self):
        case = make_case(((0, 1), (1, 0)), (0, 1))
        for exploration in (-0.01, 1.01, math.inf, -math.inf, math.nan, True):
            with self.subTest(exploration=exploration):
                with self.assertRaises(ValueError):
                    guarded_query(case, exploration)


if __name__ == "__main__":
    unittest.main()
