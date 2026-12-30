import copy
from contextlib import redirect_stderr, redirect_stdout
from fractions import Fraction
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import replay_composed_queries as experiment
from scripts.analyze_composed_panel import analyze
from scripts.composed_panel import ROUTES, plan
from ucode.composed_contracts import COMPOSED_FAMILIES, build_composed_tasks
from ucode.contract_benchmark import ANCHORS, DOMAIN, digest, replay
from ucode.provider_registry import ProviderResponseRecord, prompt_digest
from ucode.query_baselines import (
    BASELINE_ORDER,
    FIXED_SMALLEST,
    FREQUENCY_WEIGHTED,
    GREEDY_PAIR_COVERAGE,
    GUARDED_FRONTIER,
    MAX_GINI,
    UNIFORM_RANDOM,
    choose_queries,
)


TASK = "composed_deadzone_cap-2-sparse"
SECOND_TASK = "composed_clipped_quadratic-2-sparse"
WRONG_A = ["min", 2, ["abs", "x"]]
WRONG_B = [
    "+", ["min", 2, ["max", 0, ["-", ["abs", "x"], 1]]],
    ["max", 0, ["-", 1, ["abs", ["-", ["abs", "x"], 3]]]],
]


def _reference_expression(task_id):
    family, parameter = task_id.removesuffix("-sparse").rsplit("-", 1)
    return COMPOSED_FAMILIES[family][1](int(parameter))


def _write_panel(root, overrides=None, *, all_failed=False):
    """Write a complete synthetic 240-slot panel, with no external resources."""
    overrides = overrides or {}
    for request_id, route, prompt in plan(ROUTES):
        condition, rest = request_id.split("-", 1)
        task_id = rest.removesuffix("-" + route)
        default = None if all_failed else _reference_expression(task_id)
        response = overrides.get((condition, task_id, route), default)
        failed = response is None
        record = ProviderResponseRecord(
            request_id=request_id,
            provider_id=route,
            model_id="MODEL_ID_CANARY-" + route,
            reported_model="REPORTED_MODEL_CANARY",
            prompt_sha256=prompt_digest(prompt),
            response_text="" if failed else response if isinstance(response, str) else json.dumps(response),
            finish_reason="error" if failed else "stop",
            status="failed" if failed else "completed",
            error_category="SERVICE_ERROR_CANARY" if failed else None,
            usage_metadata={"private": "METADATA_CANARY"},
        )
        (root / (request_id + ".jsonl")).write_text(json.dumps(record.to_json()) + "\n", encoding="utf-8")


def _task(report, condition="examples", task_id=TASK):
    return next(task for task in report["by_condition"][condition]["tasks"] if task["task_id"] == task_id)


def _fraction(value):
    return Fraction(value["numerator"], value["denominator"])


def _distribution(metrics):
    return tuple((item["input"], _fraction(item["probability"])) for item in metrics["choice_distribution"])


class ReplayComposedQueriesTests(unittest.TestCase):
    def setUp(self):
        # Every fixture test must succeed with network entry points disabled.
        for target in ("socket.create_connection", "socket.socket.connect", "urllib.request.urlopen"):
            blocker = patch(target, side_effect=AssertionError("network use is forbidden"))
            blocker.start()
            self.addCleanup(blocker.stop)

    def assertFraction(self, actual, expected):
        self.assertEqual(set(actual), {"numerator", "denominator"})
        self.assertIs(type(actual["numerator"]), int)
        self.assertIs(type(actual["denominator"]), int)
        self.assertEqual(_fraction(actual), Fraction(expected))

    def test_all_correct_retains_all_committees_spends_queries_and_has_null_rates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_panel(root)
            with patch.object(experiment.panel_analysis, "analyze", wraps=analyze) as strict:
                report = experiment.replay_queries(root)
            strict.assert_called_once_with(root, partial=False)

        self.assertEqual(report["validation_mode"], "strict_complete")
        self.assertEqual(report["receipt_counts"]["recorded"], 240)
        self.assertEqual(report["receipt_counts"]["exact"], 240)
        self.assertEqual(report["plan_sha256"], digest(plan(ROUTES)))
        self.assertEqual(report["input_plan_sha256"], digest(report["input_plan"]))
        self.assertEqual(len(report["receipts_sha256"]), 64)
        self.assertEqual(report["input_plan"]["query_inputs"], [x for x in DOMAIN if x not in ANCHORS])
        self.assertEqual(len(report["input_plan"]["query_inputs"]), 14)
        for condition in report["by_condition"].values():
            self.assertEqual(len(condition["tasks"]), 24)
            counts = condition["counts"]
            self.assertEqual(counts["committees"], 24)
            self.assertEqual(counts["nonempty_committees"], 24)
            self.assertEqual(counts["empty_committees"], 0)
            self.assertEqual(counts["unanimous_committees"], 24)
            self.assertEqual(counts["assigned_slots"], 120)
            self.assertEqual(counts["sparse_passing_responses"], 120)
            # Even identical behaviors in different tasks contribute separately.
            self.assertEqual(counts["distinct_behaviors"], 24)
            self.assertEqual(counts["wrong_committees"], 0)
            self.assertEqual(counts["wrong_responses"], 0)
            self.assertEqual(counts["wrong_behaviors"], 0)
            self.assertEqual(tuple(condition["baselines"]), BASELINE_ORDER)
            for metrics in condition["baselines"].values():
                self.assertEqual(metrics["query_spend"], 24)
                self.assertFraction(metrics["expected_wrong_response_detections"], 0)
                self.assertFraction(metrics["expected_wrong_behavior_detections"], 0)
                for key in (
                    "response_detection_rate", "behavior_detection_rate",
                    "task_macro_response_detection_rate", "task_macro_behavior_detection_rate",
                    "mean_committee_minimum_wrong_detection_probability",
                ):
                    self.assertIsNone(metrics[key])
            for task in condition["tasks"]:
                self.assertEqual(task["counts"]["assigned_slots"], 5)
                for metrics in task["baselines"].values():
                    self.assertEqual(metrics["query_spend"], 1)
                    self.assertIsNone(metrics["minimum_wrong_detection_probability"])

    def test_unanimous_shared_error_uses_uniform_fallback_and_keeps_duplicates(self):
        overrides = {("examples", TASK, route): WRONG_A for route in ROUTES}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_panel(root, overrides)
            report = experiment.replay_queries(root)
        task = _task(report)
        self.assertEqual(task["counts"]["wrong_responses"], 5)
        self.assertEqual(task["counts"]["wrong_behaviors"], 1)
        uniform = tuple((x, Fraction(1, 14)) for x in experiment.QUERY_INPUTS)
        for arm in (UNIFORM_RANDOM, GUARDED_FRONTIER):
            metrics = task["baselines"][arm]
            self.assertEqual(_distribution(metrics), uniform)
            self.assertEqual(metrics["query_spend"], 1)
            self.assertFraction(metrics["expected_wrong_response_detections"], Fraction(10, 7))
            self.assertFraction(metrics["expected_wrong_behavior_detections"], Fraction(2, 7))
            self.assertFraction(metrics["response_detection_rate"], Fraction(2, 7))
            self.assertFraction(metrics["behavior_detection_rate"], Fraction(2, 7))
            self.assertFraction(metrics["minimum_wrong_detection_probability"], Fraction(2, 7))
        for arm in (MAX_GINI, FREQUENCY_WEIGHTED, GREEDY_PAIR_COVERAGE, FIXED_SMALLEST):
            metrics = task["baselines"][arm]
            self.assertEqual(metrics["selected_input"], -7)
            self.assertEqual(_distribution(metrics), ((-7, Fraction(1)),))
            self.assertEqual(metrics["query_spend"], 1)
            self.assertFraction(metrics["expected_wrong_response_detections"], 0)
            self.assertFraction(metrics["minimum_wrong_detection_probability"], 0)

    def test_mixed_duplicate_behaviors_exact_distributions_and_aggregate_denominators(self):
        rows = (_reference_expression(TASK), WRONG_A, WRONG_A, WRONG_A, WRONG_B)
        overrides = {("examples", TASK, route): row for route, row in zip(ROUTES, rows)}
        # The same wrong behavior in a second task must remain a separate class.
        overrides.update({("examples", SECOND_TASK, route): WRONG_A for route in ROUTES})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_panel(root, overrides)
            report = experiment.replay_queries(root)
        task = _task(report)
        self.assertEqual(task["counts"]["sparse_passing_responses"], 5)
        self.assertEqual(task["counts"]["distinct_behaviors"], 3)
        self.assertEqual(task["counts"]["wrong_responses"], 4)
        self.assertEqual(task["counts"]["wrong_behaviors"], 2)
        self.assertEqual(task["baselines"][MAX_GINI]["selected_input"], -3)
        for arm in (FREQUENCY_WEIGHTED, GREEDY_PAIR_COVERAGE):
            self.assertEqual(task["baselines"][arm]["selected_input"], -2)
            self.assertFraction(task["baselines"][arm]["response_detection_rate"], Fraction(3, 4))
        self.assertFraction(task["baselines"][MAX_GINI]["response_detection_rate"], Fraction(1, 4))
        expected_guarded = tuple(
            (x, Fraction(5, 42) if abs(x) in (1, 2, 3) else Fraction(1, 28))
            for x in experiment.QUERY_INPUTS
        )
        self.assertEqual(_distribution(task["baselines"][GUARDED_FRONTIER]), expected_guarded)
        for arm in BASELINE_ORDER:
            self.assertEqual(sum(p for _, p in _distribution(task["baselines"][arm])), 1)
        uniform = task["baselines"][UNIFORM_RANDOM]
        self.assertFraction(uniform["expected_wrong_response_detections"], 1)
        self.assertFraction(uniform["response_detection_rate"], Fraction(1, 4))
        self.assertFraction(uniform["expected_wrong_behavior_detections"], Fraction(3, 7))
        self.assertFraction(uniform["behavior_detection_rate"], Fraction(3, 14))
        guarded = task["baselines"][GUARDED_FRONTIER]
        self.assertFraction(guarded["expected_wrong_response_detections"], Fraction(5, 3))
        self.assertFraction(guarded["behavior_detection_rate"], Fraction(5, 14))
        self.assertFraction(guarded["minimum_wrong_detection_probability"], Fraction(5, 21))

        condition = report["by_condition"]["examples"]
        self.assertEqual(condition["counts"]["wrong_responses"], 9)
        self.assertEqual(condition["counts"]["wrong_behaviors"], 3)
        self.assertEqual(condition["counts"]["wrong_committees"], 2)
        self.assertEqual(condition["counts"]["distinct_behaviors"], 26)
        self.assertEqual(condition["receipt_counts"]["sparse_only"], 9)
        metrics = condition["baselines"][UNIFORM_RANDOM]
        self.assertFraction(metrics["response_detection_rate"], Fraction(4, 21))
        self.assertFraction(metrics["behavior_detection_rate"], Fraction(4, 21))
        self.assertFraction(metrics["task_macro_response_detection_rate"], Fraction(11, 56))
        self.assertFraction(metrics["task_macro_behavior_detection_rate"], Fraction(5, 28))
        self.assertFraction(metrics["mean_committee_minimum_wrong_detection_probability"], Fraction(1, 7))
        metrics = condition["baselines"][GUARDED_FRONTIER]
        self.assertFraction(metrics["response_detection_rate"], Fraction(50, 189))
        self.assertFraction(metrics["behavior_detection_rate"], Fraction(2, 7))
        self.assertFraction(metrics["task_macro_response_detection_rate"], Fraction(47, 168))
        self.assertFraction(metrics["task_macro_behavior_detection_rate"], Fraction(1, 4))
        self.assertFraction(metrics["mean_committee_minimum_wrong_detection_probability"], Fraction(4, 21))

    def test_empty_committees_are_included_with_zero_spend_and_null_rates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_panel(root, all_failed=True)
            report = experiment.replay_queries(root)
        for condition in report["by_condition"].values():
            self.assertEqual(len(condition["tasks"]), 24)
            self.assertEqual(condition["counts"]["empty_committees"], 24)
            self.assertEqual(condition["counts"]["nonempty_committees"], 0)
            self.assertEqual(condition["counts"]["service_failure"], 120)
            for metrics in condition["baselines"].values():
                self.assertEqual(metrics["query_spend"], 0)
                self.assertIsNone(metrics["response_detection_rate"])
                self.assertIsNone(metrics["behavior_detection_rate"])
                self.assertIsNone(metrics["mean_committee_minimum_wrong_detection_probability"])
            for task in condition["tasks"]:
                for metrics in task["baselines"].values():
                    self.assertIsNone(metrics["selected_input"])
                    self.assertEqual(metrics["choice_distribution"], [])
                    self.assertEqual(metrics["query_spend"], 0)
                    self.assertFraction(metrics["expected_wrong_response_detections"], 0)

    def test_failures_rejections_and_sparse_replay_gate_partition_assigned_slots(self):
        rows = (None, "RESPONSE_TEXT_CANARY", 0, 31, _reference_expression(TASK))
        overrides = {("prose", TASK, route): row for route, row in zip(ROUTES, rows)}

        def reject_replay(task, expression, evidence):
            return expression != 31 and replay(task, expression, evidence)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_panel(root, overrides)
            with patch.object(experiment, "replay", side_effect=reject_replay), patch(
                "scripts.analyze_composed_panel.replay", side_effect=reject_replay
            ):
                report = experiment.replay_queries(root)
        counts = _task(report, "prose")["counts"]
        for key, expected in (
            ("assigned_slots", 5), ("recorded_slots", 5), ("completed_responses", 4),
            ("service_failure", 1), ("syntax_failure", 1), ("parseable_responses", 3),
            ("evaluation_failure", 1), ("sparse_rejected", 1), ("sparse_passing_responses", 1),
        ):
            self.assertEqual(counts[key], expected, key)
        audit = report["by_condition"]["prose"]["receipt_counts"]
        self.assertEqual(audit["service_failure"], 1)
        self.assertEqual(audit["syntax_failure"], 1)
        self.assertEqual(audit["evaluation_failure"], 1)
        self.assertEqual(audit["neither"], 1)
        for condition in report["by_condition"].values():
            for task in condition["tasks"]:
                counts = task["counts"]
                self.assertEqual(counts["assigned_slots"], sum(counts[key] for key in (
                    "service_failure", "syntax_failure", "evaluation_failure",
                    "sparse_rejected", "sparse_passing_responses",
                )))

    def test_strict_validation_happens_before_any_choice_and_rejects_bad_panels(self):
        for damage in ("missing", "empty", "mismatched", "unexpected", "invalid_json", "multiple"):
            with self.subTest(damage=damage), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                _write_panel(root)
                target = root / (plan(ROUTES)[0][0] + ".jsonl")
                if damage == "missing":
                    target.unlink()
                elif damage == "empty":
                    target.write_text("")
                elif damage == "mismatched":
                    payload = json.loads(target.read_text())
                    payload["prompt_sha256"] = "0" * 64
                    target.write_text(json.dumps(payload) + "\n")
                elif damage == "unexpected":
                    (root / "extra.jsonl").write_text("{}\n")
                elif damage == "invalid_json":
                    target.write_text("PRIVATE_BAD_JSON_CANARY\n")
                else:
                    target.write_text(target.read_text() * 2)
                with patch.object(experiment, "choose_queries") as chooser:
                    with self.assertRaises(ValueError):
                        experiment.replay_queries(root)
                chooser.assert_not_called()

    def test_all_choices_are_frozen_before_reference_attachment_and_ignore_reference(self):
        overrides = {("examples", TASK, route): WRONG_A for route in ROUTES}
        original_tasks = build_composed_tasks()
        calls = []

        class GuardedExactTask(dict):
            def __getitem__(self, key):
                if key == "obligations" and len(calls) != 48:
                    raise AssertionError("exact reference attached before choices were frozen")
                return super().__getitem__(key)

        changed_tasks = []
        for task in copy.deepcopy(original_tasks):
            if task["variant"] == "exact":
                task["obligations"] = [[x, y + (x not in ANCHORS)] for x, y in task["obligations"]]
                task = GuardedExactTask(task)
            changed_tasks.append(task)

        def record_choices(panel, *, seed):
            result = choose_queries(panel, seed=seed)
            calls.append(result)
            return result

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_panel(root, overrides)
            original = experiment.replay_queries(root)
            with patch.object(experiment, "build_composed_tasks", return_value=changed_tasks), patch.object(
                experiment, "choose_queries", side_effect=record_choices
            ):
                changed = experiment.replay_queries(root)
        self.assertEqual(len(calls), 48)
        for condition in original["by_condition"]:
            for before, after in zip(original["by_condition"][condition]["tasks"], changed["by_condition"][condition]["tasks"]):
                for arm in BASELINE_ORDER:
                    for key in ("selected_input", "query_spend", "tied_inputs", "choice_distribution"):
                        self.assertEqual(before["baselines"][arm][key], after["baselines"][arm][key])
        self.assertEqual(original["by_condition"]["prose"]["counts"]["wrong_responses"], 0)
        self.assertEqual(changed["by_condition"]["prose"]["counts"]["wrong_responses"], 120)
        self.assertNotEqual(original["input_plan_sha256"], changed["input_plan_sha256"])
        self.assertNotEqual(
            original["input_plan"]["reference_obligations_sha256"],
            changed["input_plan"]["reference_obligations_sha256"],
        )

    def test_seed_changes_samples_without_changing_distributional_scores(self):
        rows = (_reference_expression(TASK), WRONG_A, WRONG_A, WRONG_A, WRONG_B)
        overrides = {("examples", TASK, route): row for route, row in zip(ROUTES, rows)}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_panel(root, overrides)
            first = _task(experiment.replay_queries(root))["baselines"]
            with patch.object(experiment, "SEED", 1):
                second = _task(experiment.replay_queries(root))["baselines"]
        self.assertNotEqual(first[UNIFORM_RANDOM]["selected_input"], second[UNIFORM_RANDOM]["selected_input"])
        for arm in BASELINE_ORDER:
            for key in (
                "query_spend", "choice_distribution", "expected_wrong_response_detections",
                "expected_wrong_behavior_detections", "response_detection_rate",
                "behavior_detection_rate", "minimum_wrong_detection_probability",
            ):
                self.assertEqual(first[arm][key], second[arm][key])

    def test_report_cli_and_error_output_contain_no_private_receipt_material(self):
        expression = ["+", _reference_expression(TASK), ["*", 0, 31]]
        overrides = {
            ("prose", TASK, ROUTES[0]): None,
            ("prose", TASK, ROUTES[1]): "RESPONSE_TEXT_CANARY",
            ("prose", TASK, ROUTES[2]): expression,
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_panel(root, overrides)
            before = {path.name: path.read_bytes() for path in root.iterdir()}
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(experiment.main(["--receipts", str(root)]), 0)
            report = json.loads(output.getvalue())
            destination = root / "chosen-report.json"
            with redirect_stdout(StringIO()) as silent:
                self.assertEqual(experiment.main(["--receipts", str(root), "--output", str(destination)]), 0)
            self.assertEqual(silent.getvalue(), "")
            self.assertEqual(json.loads(destination.read_text()), report)
            self.assertEqual(before, {name: (root / name).read_bytes() for name in before})
            self.assertEqual(digest(report["input_plan"]), report["input_plan_sha256"])
            # Error output is generic even if an underlying exception has details.
            error_output = StringIO()
            with patch.object(experiment, "replay_queries", side_effect=ValueError("EXCEPTION_CANARY")):
                with redirect_stderr(error_output), self.assertRaises(SystemExit) as raised:
                    experiment.main(["--receipts", str(root)])
            self.assertEqual(raised.exception.code, 2)

        serialized = json.dumps(report) + output.getvalue() + error_output.getvalue()
        for canary in (
            "MODEL_ID_CANARY", "REPORTED_MODEL_CANARY", "SERVICE_ERROR_CANARY",
            "RESPONSE_TEXT_CANARY", "METADATA_CANARY", "EXCEPTION_CANARY", json.dumps(expression),
        ):
            self.assertNotIn(canary, serialized)
        forbidden_keys = {
            "model_id", "reported_model", "response_text", "expression", "outputs",
            "candidate_id", "error_category", "usage_metadata", "counterexample",
        }

        def check_keys(value):
            if isinstance(value, dict):
                self.assertFalse(forbidden_keys.intersection(value))
                for item in value.values():
                    check_keys(item)
            elif isinstance(value, list):
                for item in value:
                    check_keys(item)

        check_keys(report)

    def test_output_never_overwrites_existing_files_or_receipts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_panel(root)
            target = root / (plan(ROUTES)[0][0] + ".jsonl")
            original = target.read_bytes()
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                experiment.main(["--receipts", str(root), "--output", str(target)])
            self.assertEqual(target.read_bytes(), original)

    def test_cli_receipts_default_and_stdout_default(self):
        sentinel_report = {"offline": True}
        with patch.object(experiment, "replay_queries", return_value=sentinel_report) as run:
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(experiment.main([]), 0)
        run.assert_called_once_with(Path("runs/composed-paired-v1"))
        self.assertEqual(json.loads(output.getvalue()), sentinel_report)


if __name__ == "__main__":
    unittest.main()
