"""Cross-check the independent ContractPairs implementation against production."""

from __future__ import annotations

import ast
from collections import defaultdict
import json
from pathlib import Path
import unittest

from scripts import independent_dsl_crosscheck as independent
from ucode import contract_benchmark as current


ROOT = Path(__file__).resolve().parents[1]


class IndependentDslCrosscheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tasks = independent.load_tasks()
        cls.current_tasks = current.build_tasks()

    def test_independent_module_has_no_production_import(self):
        source = (ROOT / "scripts/independent_dsl_crosscheck.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        }
        imported.update(
            node.module
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module
        )
        self.assertNotIn("ucode.contract_benchmark", imported)

    def test_every_frozen_task_and_obligation_matches_current(self):
        self.assertEqual(len(self.tasks), 96)
        self.assertEqual(self.current_tasks, self.tasks)
        for task in self.tasks:
            with self.subTest(task=task["task_id"]):
                self.assertEqual(tuple(task["domain"]), independent.DOMAIN)
                self.assertEqual(
                    tuple(pair[0] for pair in task["obligations"]),
                    independent.DOMAIN
                    if task["variant"] == "exact"
                    else independent.ANCHORS,
                )
                expected = independent.reference_outputs(task)
                obligation_map = dict(task["obligations"])
                inputs = tuple(pair[0] for pair in task["obligations"])
                self.assertEqual(
                    [obligation_map[x] for x in inputs],
                    [expected[x - independent.DOMAIN[0]] for x in inputs],
                )
                self.assertEqual(
                    independent.expression_outputs(independent.reference_expression(task)),
                    expected,
                )

    def test_all_references_mutants_and_288_verdicts_match_current(self):
        _, current_outcomes, current_evidence = current.run_controls(self.current_tasks)
        independent_rows = independent.control_rows(self.tasks)
        self.assertEqual(len(independent_rows), 288)
        self.assertEqual(len(current_evidence), 288)
        current_evidence_by_pair = {row["pair_id"]: row for row in current_evidence}
        self.assertEqual(len(current_evidence_by_pair), 288)

        outcomes_by_pair = defaultdict(list)
        for outcome in current_outcomes:
            outcomes_by_pair[outcome.pair_id].append(outcome)

        for expected in independent_rows:
            pair_id = expected["pair_id"]
            with self.subTest(pair_id=pair_id):
                actual = current_evidence_by_pair[pair_id]
                self.assertEqual(actual["candidate"], expected["candidate"])
                self.assertEqual(actual["receipt"], expected["receipt"])
                self.assertEqual(actual["replay"], expected["replay"])
                outcomes = outcomes_by_pair[pair_id]
                self.assertEqual(len(outcomes), 2)
                self.assertEqual(
                    [outcome.is_correct for outcome in outcomes],
                    [expected["is_correct"], expected["is_correct"]],
                )
                self.assertEqual(
                    {outcome.task_id for outcome in outcomes}, {expected["task_id"]}
                )

    def test_independent_verdict_counts_are_expected(self):
        rows = independent.control_rows(self.tasks)
        self.assertEqual(
            {row["receipt"]["status"] for row in rows}, {"proved", "counterexample"}
        )
        self.assertEqual(sum(row["receipt"]["status"] == "proved" for row in rows), 144)
        self.assertEqual(sum(row["is_correct"] for row in rows), 96)
        self.assertEqual(
            sum(
                row["control"] == "single_point"
                and row["receipt"]["status"] == "proved"
                and not row["is_correct"]
                for row in rows
            ),
            48,
        )

    def test_metamorphic_properties_and_boundaries(self):
        report = independent.metamorphic_report(self.tasks)
        self.assertTrue(report["passed"], json.dumps(report, indent=2))
        self.assertGreater(report["total_checks"], 400)
        self.assertTrue(all(item["passed"] for item in report["checks"]))

    def test_independent_parser_rejects_out_of_language_candidates(self):
        invalid = (
            True,
            1.5,
            "import",
            ["+", 1],
            ["exec", 1, 2],
            None,
            ["*", 200, 1],
        )
        for candidate in invalid:
            with self.subTest(candidate=candidate), self.assertRaises(ValueError):
                independent.parse_expression(candidate)


if __name__ == "__main__":
    unittest.main()
