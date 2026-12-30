import json
import tempfile
import unittest
from pathlib import Path
from math import comb
from fractions import Fraction

from scripts.run_composed_control import run_composed_control, write_result


class ComposedControlRunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = run_composed_control()

    def test_mutation_denominators_and_contract_verdicts(self):
        result = self.result
        self.assertEqual(result['scope']['existing_task_records'], 48)
        self.assertEqual(result['scope']['intent_pairs'], 24)
        counts = result['mutation_denominators']
        self.assertEqual(counts['syntactic_mutant_edits'], 6204)
        self.assertEqual(counts['unique_full_domain_behavior_classes_including_reference_pooled_within_intent'], 2340)
        self.assertEqual(counts['reference_equivalent_mutant_edits'], 273)
        self.assertEqual(counts['sparse_survivor_wrong_behavior_classes'], 159)
        sparse = result['contract_results_by_variant']['sparse']
        exact = result['contract_results_by_variant']['exact']
        self.assertEqual(sparse['wrong_behavior_classes_passed'], 159)
        self.assertEqual(exact['wrong_behavior_classes_passed'], 0)

    def test_query_budget_is_matched_and_rates_are_monotone(self):
        rows = self.result['query_results_by_budget']
        self.assertEqual([row['budget'] for row in rows], list(range(1, 15)))
        self.assertEqual(rows[0]['greedy_detected_behavior_classes'], 108)
        self.assertEqual(rows[0]['greedy_detection_rate_pooled_exact'], '36/53')
        self.assertEqual(rows[0]['uniform_expected_detection_rate_pooled_exact'], '37/106')
        greedy = [row['greedy_detected_behavior_classes'] for row in rows]
        uniform = [row['uniform_expected_detected_behavior_classes_exact'] for row in rows]
        self.assertEqual(greedy, sorted(greedy))
        self.assertTrue(all(row['budget'] == 14 or row['greedy_detection_rate_pooled'] >= row['uniform_expected_detection_rate_pooled'] for row in rows))
        self.assertTrue(all(self.result['validation'].values()))

    def test_behavior_vectors_and_denominators_are_auditable(self):
        for intent in self.result['intent_results']:
            behavior_rows = intent['behavior_classes']
            vectors = [tuple(row['output_vector_by_domain_order']) for row in behavior_rows]
            self.assertEqual(vectors, sorted(set(vectors)))
            self.assertEqual(len(vectors), intent['unique_full_domain_behavior_classes_including_reference'])
            self.assertEqual(sum(row['reference_equivalent'] for row in behavior_rows), 1)
            self.assertEqual(
                sum(row['syntactic_mutant_edits'] for row in behavior_rows),
                intent['syntactic_mutant_edits'],
            )

            for query_row in intent['query_results_by_budget']:
                budget = query_row['budget']
                input_count = query_row['free_input_count']
                support_sizes = intent['sparse_survivor_error_support_sizes']
                expected = sum(
                    (
                        Fraction(
                            comb(input_count, budget)
                            - (comb(input_count - size, budget)
                               if budget <= input_count - size else 0),
                            comb(input_count, budget),
                        )
                        for size in support_sizes
                    ),
                    Fraction(),
                )
                self.assertEqual(
                    Fraction(query_row['uniform_expected_detected_exact']), expected
                )
                self.assertEqual(len(query_row['greedy_selected_inputs']), budget)

    def test_json_writer_is_stable_and_creates_parent_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            first = Path(temp_dir) / 'first' / 'result.json'
            second = Path(temp_dir) / 'second' / 'result.json'
            write_result(self.result, first)
            write_result(self.result, second)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            self.assertEqual(json.loads(first.read_text(encoding='utf-8')), self.result)
