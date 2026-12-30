import json
import unittest
from collections import Counter, defaultdict

from ucode.contract_benchmark import (
    ANCHORS,
    DOMAIN,
    FAMILIES,
    load_expression,
    replay,
    verify,
)
from ucode.composed_contracts import (
    COMPOSED_FAMILIES,
    PARAMETER_CHOICES,
    build_composed_tasks,
    prompt_for,
)


def evaluate_expression(term, x):
    if term == "x":
        return x
    if type(term) is int:
        return term
    if term[0] == "abs":
        return abs(evaluate_expression(term[1], x))
    left = evaluate_expression(term[1], x)
    right = evaluate_expression(term[2], x)
    if term[0] == "+":
        return left + right
    if term[0] == "-":
        return left - right
    if term[0] == "*":
        return left * right
    if term[0] == "min":
        return min(left, right)
    if term[0] == "max":
        return max(left, right)
    raise AssertionError(f"unexpected operator {term[0]}")


class ComposedContractTests(unittest.TestCase):
    def test_families_are_new_and_have_the_required_tuple_shape(self):
        self.assertEqual(len(COMPOSED_FAMILIES), 12)
        self.assertTrue(set(COMPOSED_FAMILIES).isdisjoint(FAMILIES))
        self.assertTrue(all(group.startswith("composed_") for group in COMPOSED_FAMILIES))
        for group, family in COMPOSED_FAMILIES.items():
            with self.subTest(group=group):
                self.assertIsInstance(family, tuple)
                self.assertEqual(len(family), 3)
                self.assertIsInstance(family[0], str)
                self.assertTrue(callable(family[1]))
                self.assertTrue(callable(family[2]))

    def test_builds_exact_sparse_pairs_with_two_parameters(self):
        tasks = build_composed_tasks()
        self.assertEqual(len(tasks), 48)
        self.assertEqual(set(PARAMETER_CHOICES), {2, 3})
        self.assertEqual(
            Counter(task["split"] for task in tasks),
            {"train": 24, "calibration": 12, "test": 12},
        )
        self.assertEqual(len({task["task_id"] for task in tasks}), len(tasks))
        self.assertEqual(len({task["group_id"] for task in tasks}), 12)
        self.assertTrue(all("answer" not in task and "oracle" not in task for task in tasks))

        by_pair = defaultdict(list)
        for task in tasks:
            self.assertEqual(
                set(task),
                {
                    "task_id",
                    "group_id",
                    "split",
                    "parameter",
                    "variant",
                    "intent",
                    "domain",
                    "obligations",
                },
            )
            self.assertEqual(task["domain"], list(DOMAIN))
            self.assertIn(task["parameter"], PARAMETER_CHOICES)
            self.assertIn(task["variant"], {"exact", "sparse"})
            by_pair[task["group_id"], task["parameter"]].append(task)

        for key, pair in by_pair.items():
            with self.subTest(pair=key):
                self.assertEqual({task["variant"] for task in pair}, {"exact", "sparse"})
                self.assertEqual(prompt_for(pair[0]), prompt_for(pair[1]))
                self.assertEqual(
                    tuple(point for point, _ in next(
                        task for task in pair if task["variant"] == "exact"
                    )["obligations"]),
                    DOMAIN,
                )
                self.assertEqual(
                    tuple(point for point, _ in next(
                        task for task in pair if task["variant"] == "sparse"
                    )["obligations"]),
                    ANCHORS,
                )

    def test_expression_trees_match_independent_references_on_the_full_domain(self):
        for group, (template, expression_builder, reference_builder) in COMPOSED_FAMILIES.items():
            for parameter in PARAMETER_CHOICES:
                with self.subTest(group=group, parameter=parameter):
                    expression = expression_builder(parameter)
                    self.assertEqual(
                        load_expression(json.dumps(expression)), expression
                    )
                    actual = [evaluate_expression(expression, x) for x in DOMAIN]
                    expected = [reference_builder(x, parameter) for x in DOMAIN]
                    self.assertEqual(actual, expected)
                    self.assertTrue(all(type(value) is int for value in actual))

                    exact = next(
                        task
                        for task in build_composed_tasks()
                        if task["group_id"] == group
                        and task["parameter"] == parameter
                        and task["variant"] == "exact"
                    )
                    self.assertEqual(exact["obligations"], [list(pair) for pair in zip(DOMAIN, expected)])
                    self.assertIn("{k}", template)

    def test_sparse_contracts_miss_a_rare_interior_point_for_each_family(self):
        bump = ["max", 0, ["-", 1, ["abs", ["-", "x", 1]]]]
        tasks = build_composed_tasks()
        for group, (_, expression_builder, reference_builder) in COMPOSED_FAMILIES.items():
            for parameter in PARAMETER_CHOICES:
                expression = ["+", expression_builder(parameter), bump]
                load_expression(json.dumps(expression))
                expected = {
                    x: reference_builder(x, parameter) for x in DOMAIN
                }
                sparse = next(
                    task
                    for task in tasks
                    if task["group_id"] == group
                    and task["parameter"] == parameter
                    and task["variant"] == "sparse"
                )
                exact = next(
                    task
                    for task in tasks
                    if task["group_id"] == group
                    and task["parameter"] == parameter
                    and task["variant"] == "exact"
                )
                self.assertEqual(
                    [(x, expected[x]) for x, _ in sparse["obligations"]],
                    [(x, evaluate_expression(expression, x)) for x in ANCHORS],
                )
                self.assertEqual(evaluate_expression(expression, 1), expected[1] + 1)
                self.assertNotEqual(
                    next(value for x, value in exact["obligations"] if x == 1),
                    evaluate_expression(expression, 1),
                )

    def test_reference_candidates_pass_shared_verify_and_replay(self):
        for task in build_composed_tasks():
            expression = COMPOSED_FAMILIES[task["group_id"]][1](task["parameter"])
            with self.subTest(task=task["task_id"]):
                receipt = verify(task, expression)
                self.assertEqual(receipt["status"], "proved")
                self.assertTrue(replay(task, expression, receipt))

    def test_prompts_state_sign_boundaries_and_interior_points(self):
        tasks = build_composed_tasks()
        for task in tasks:
            with self.subTest(task=task["task_id"]):
                prompt = prompt_for(task)
                self.assertIn("x=-1", prompt)
                self.assertIn("x=1", prompt)
                self.assertIn("exact boundary", prompt)
                self.assertIn("negative", prompt)
                self.assertIn("JSON expression only", prompt)


if __name__ == "__main__":
    unittest.main()
