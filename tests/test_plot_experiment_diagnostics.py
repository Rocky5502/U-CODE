"""Synthetic, aggregate-only tests. No experiment receipts or services are used."""
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from fractions import Fraction
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import plot_experiment_diagnostics as plot


def fraction(value, denominator=1):
    value = Fraction(value, denominator)
    return {"numerator": value.numerator, "denominator": value.denominator}


def counts(exact, sparse, neither, syntax, service, **extra):
    row = {"exact": exact, "sparse_only": sparse, "neither": neither,
           "syntax_failure": syntax, "service_failure": service,
           "sparse_passing": exact + sparse, "sparse_rejected": neither}
    row.update(extra)
    row["planned"] = sum(row.get(key, 0) for key in plot.PARTITION)
    row["completed_responses"] = sum(row.get(key, 0) for key in
                                     ("exact", "sparse_only", "neither", "syntax_failure", "evaluation_failure"))
    row["recorded"] = row["completed_responses"] + service
    return row


def summed(rows):
    result = Counter()
    for row in rows:
        result.update(row)
    return dict(result)


def composed_fixture():
    draws = {"1": counts(71, 60, 6, 40, 63), "2": counts(82, 65, 5, 54, 34)}
    policies = {}
    for index, (key, _) in enumerate(plot.POLICIES):
        response = Fraction(40 + index, 1 if index != 0 else 3)
        behavior = Fraction(14 + index, 1 if index != 0 else 3)
        policies[key] = {
            "query_spend": 24,
            "expected_wrong_response_detections": fraction(response),
            "response_detection_rate": fraction(response / 125),
            "expected_wrong_behavior_detections": fraction(behavior),
            "behavior_detection_rate": fraction(behavior / 38),
            "mean_committee_minimum_wrong_detection_probability": fraction(1, 5),
        }
    return {
        "experiment": plot.COMPOSED_EXPERIMENT, "interim": True, "replicates": [1, 2],
        "task_parameter_cases": 24, "task_families": 12, "planned_slots": 480,
        "plan_sha256_by_replicate": {"1": "a" * 64, "2": "b" * 64},
        "overall": summed(draws.values()), "by_replicate": draws,
        "by_condition": {"examples": counts(5, 125, 11, 41, 58),
                         "prose": counts(148, 0, 0, 53, 39)},
        "examples_condition_one_query_replay": {
            "counts": {"committees": 24, "eligible_responses": 130, "empty_committees": 0,
                       "unanimous_committees": 12, "wrong_behaviors": 38,
                       "wrong_committees": 23, "wrong_responses": 125},
            "baselines": policies},
        "ignored_untrusted_text": "SYNTHETIC_PRIVATE_SENTINEL",
    }


def source():
    return {"repository": "sun-wendy/DafnyBench", "commit": plot.SOURCE_COMMIT,
            "archive_sha256": plot.SOURCE_ARCHIVE, "panel_manifest_version": 2,
            "panel_manifest_sha256": "c" * 64}


def execution():
    return {"model_api_calls": 0, "source_text_or_output_stored": False, "shell": False,
            "cores_per_verifier": 1, "workers": 2, "timeout_seconds_per_file": 60.0}


def all_statuses(rows):
    count = Counter(rows)
    return {key: count[key] for key in plot.STATUSES}


def outcome_fixture(rows):
    result = {variant: all_statuses(rows[variant]) for variant in plot.VARIANTS}
    hints = result["hints_removed"]
    result["upstream_label_comparison_denominator"] = hints["VERIFIED"] + hints["VERIFICATION_FAILED"]
    result["upstream_label_concordant"] = hints["VERIFICATION_FAILED"]
    return result


def solver_fixture():
    original = (["VERIFIED"] * 33 + ["VERIFICATION_FAILED"] * 2 + ["NO_OBLIGATIONS"] * 2
                + ["TIMEOUT"] * 5 + ["INCONCLUSIVE"] + ["WARNING_AS_ERROR"] * 17)
    hints = (["VERIFIED"] * 3 + ["VERIFICATION_FAILED"] * 42 + ["SOURCE_ERROR"] * 11
             + ["NO_OBLIGATIONS"] * 2 + ["WARNING_AS_ERROR"] * 2)
    left = {"ground_truth": original, "hints_removed": hints}
    right = deepcopy(left)
    for index, status in ((33, "VERIFIED"), (37, "VERIFIED"),
                          (38, "WARNING_AS_ERROR"), (42, "VERIFIED")):
        right["ground_truth"][index] = status
    right["hints_removed"][2] = "VERIFICATION_FAILED"
    right["hints_removed"][58] = "VERIFICATION_FAILED"
    transitions, changed = {}, []
    for variant in plot.VARIANTS:
        transitions[variant] = [{"left_status": a, "right_status": b, "files": count}
                                for (a, b), count in Counter(zip(left[variant], right[variant])).items()]
        for index, (a, b) in enumerate(zip(left[variant], right[variant])):
            if a != b:
                changed.append({"task_id": f"task-{index}", "variant": variant,
                                "left_status": a, "right_status": b})
    runs = {}
    for side, rows, z3, solver_hash in (("left", left, "5.5.0", "d"), ("right", right, "4.12.1", "e")):
        runs[side] = {"dafny": "4.11.0+synthetic", "z3": f"Z3 version {z3} - 64 bit",
                      "result_sha256": "f" * 64, "solver_executable_sha256": solver_hash * 64,
                      "outcome_counts": outcome_fixture(rows)}
    return {"comparison_schema_version": 1, "experiment": plot.SOLVER_EXPERIMENT,
            "source": source(), "panel": {"selection_scope": "selected_panel_only",
            "selected_tasks": 60, "eligible_source_tasks": 574, "provisional_groups": 60},
            "interpretation": {"scope": "selected_panel_only"},
            "denominators": {"tasks": 60, "files": 120},
            "same_non_solver_configuration": True, "solver_executable_changed": True,
            "common_execution": execution(), "runs": runs, "status_transitions": transitions,
            "changed_files": changed,
            "overall": {"same_status_files": 114, "changed_status_files": 6,
                        "tasks_with_any_status_change": len({row["task_id"] for row in changed})},
            "ignored_untrusted_text": "SYNTHETIC_PRIVATE_SENTINEL"}


def census_fixture():
    variants = {"ground_truth": ["VERIFIED"] * 500 + ["TIMEOUT"] * 74,
                "hints_removed": ["VERIFICATION_FAILED"] * 500 + ["SOURCE_ERROR"] * 74}
    transitions = [{"ground_truth_status": a, "hints_removed_status": b, "tasks": count}
                   for (a, b), count in Counter(zip(*[variants[key] for key in plot.VARIANTS])).items()]
    return {"summary_schema_version": 1, "input_result_schema_version": 2,
            "benchmark_id": "dafnybench_hint_completion_preflight", "source": source(),
            "preflight_result_sha256": "a" * 64,
            "panel": {"selection_scope": "eligible_census", "selected_tasks": 574,
                      "eligible_source_tasks": 574},
            "interpretation": {"scope": "eligible_census"},
            "population_coverage": {"eligible_source_tasks": 574, "included_tasks": 574,
                                    "excluded_eligible_tasks": 0, "all_eligible_tasks_included": True},
            "pairing_validation": {"normalized_filenames_match": True,
                                   "tasks_with_ground_truth_task_id": 574,
                                   "tasks_with_distinct_ground_truth_task_id": 44,
                                   "bundled_source_pairs_checked": 782,
                                   "bundled_source_records_sha256": plot.BUNDLED_SOURCE_DIGEST},
            "execution": execution(), "outcome_counts": outcome_fixture(variants),
            "denominators": {"panel_tasks": 574, "paired_files": 1148,
                             "eligible_upstream_labeled_nonverifying": 574,
                             "upstream_label_comparison_tasks": 500},
            "pair_transition_counts": transitions,
            "toolchain": {"dafny": "4.11.0+synthetic", "z3": "Z3 version 4.12.1 - 64 bit"}}


def change(value, path, replacement):
    for key in path[:-1]:
        value = value[key]
    value[path[-1]] = replacement


class ValidationTests(unittest.TestCase):
    def test_composed_keeps_all_assigned_slots_and_exact_fractions(self):
        clean = plot.validate_composed(composed_fixture())
        self.assertEqual([row["planned"] for row in clean["draws"]], [240, 240])
        self.assertEqual(sum(clean["overall"][key] for key in plot.PARTITION), 480)
        self.assertEqual(clean["overall"]["service_failure"], 97)
        self.assertEqual(clean["overall"]["syntax_failure"], 94)
        self.assertEqual(clean["policies"][0]["response_rate"], Fraction(40, 375))
        self.assertNotIn("SYNTHETIC_PRIVATE_SENTINEL", json.dumps(plot.jsonable(clean)))

    def test_partition_preserves_explicit_missing_and_interrupted_slots(self):
        row = counts(10, 10, 3, 5, 5, missing=2, interrupted=2, receipt_failure=2, evaluation_failure=1)
        clean = plot.partition(row)
        self.assertEqual(clean["planned"], 40)
        self.assertEqual(clean["recorded"], 34)
        self.assertEqual(clean["missing"], 2)

    def test_sparse_counter_zero_omissions_are_allowed(self):
        row = counts(20, 0, 0, 0, 0)
        row = {key: value for key, value in row.items() if value}
        self.assertEqual(plot.partition(row)["service_failure"], 0)

    def test_missing_nonzero_category_is_rejected(self):
        row = counts(10, 10, 3, 5, 5)
        del row["syntax_failure"]
        with self.assertRaisesRegex(plot.ValidationError, "disjoint"):
            plot.partition(row)

    def test_malformed_composed_reports_are_rejected(self):
        base = ("examples_condition_one_query_replay",)
        policy = base + ("baselines", "uniform_random")
        mutations = [
            (("experiment",), "unknown"), (("interim",), False),
            (("replicates",), [True, 2]), (("task_parameter_cases",), 25),
            (("plan_sha256_by_replicate", "1"), "invalid"),
            (("overall", "exact"), 154), (("overall", "exact"), -1),
            (("overall", "exact"), True), (("overall", "recorded"), 479),
            (("overall", "completed_responses"), 382),
            (("by_replicate", "1", "exact"), 72),
            (("by_condition", "examples", "sparse_passing"), 129),
            (base + ("counts", "wrong_responses"), 124),
            (base + ("counts", "wrong_behaviors"), 37),
            (base + ("counts", "eligible_responses"), 131),
            (base + ("counts", "wrong_committees"), 25),
            (base + ("counts", "unanimous_committees"), 25),
            (base + ("counts", "empty_committees"), 25),
            (policy + ("query_spend",), 23),
            (policy + ("response_detection_rate",), None),
            (policy + ("response_detection_rate",), 0.5),
            (policy + ("response_detection_rate", "denominator"), 0),
            (policy + ("response_detection_rate", "numerator"), -1),
            (policy + ("response_detection_rate", "numerator"), True),
            (policy + ("response_detection_rate",), fraction(1, 2)),
            (policy + ("behavior_detection_rate",), fraction(39, 38)),
            (policy + ("expected_wrong_response_detections",), fraction(126)),
            (policy + ("mean_committee_minimum_wrong_detection_probability",), fraction(1)),
        ]
        for path, replacement in mutations:
            with self.subTest(path=path):
                report = composed_fixture()
                change(report, path, replacement)
                with self.assertRaises(plot.ValidationError):
                    plot.validate_composed(report)

    def test_unknown_partition_categories_and_incomplete_token_counts_fail(self):
        for extra in ({"new_failure": 1}, {"input_tokens_total": 10},
                      {"input_tokens_total": 10, "input_tokens_reported_receipts": 0},
                      {"input_tokens_total": 10, "input_tokens_reported_receipts": 999}):
            with self.subTest(extra=extra):
                row = counts(20, 0, 0, 0, 0)
                row.update(extra)
                with self.assertRaises(plot.ValidationError):
                    plot.partition(row)

    def test_rational_equivalence_is_checked_without_floating_point(self):
        report = composed_fixture()
        row = report["examples_condition_one_query_replay"]["baselines"]["uniform_random"]
        rate = row["response_detection_rate"]
        row["response_detection_rate"] = {key: value * 7 for key, value in rate.items()}
        self.assertEqual(plot.validate_composed(report)["policies"][0]["response_rate"], Fraction(40, 375))

    def test_empty_committees_cannot_spend_24_one_query_budgets(self):
        report = composed_fixture()
        report["examples_condition_one_query_replay"]["counts"]["empty_committees"] = 1
        with self.assertRaisesRegex(plot.ValidationError, "committee counts"):
            plot.validate_composed(report)

    def test_exact_rates_also_obey_behavior_multiplicity_and_minimum_bounds(self):
        for mutation in ("multiplicity", "minimum"):
            with self.subTest(mutation=mutation):
                report = composed_fixture()
                row = report["examples_condition_one_query_replay"]["baselines"]["uniform_random"]
                if mutation == "multiplicity":
                    row["expected_wrong_response_detections"] = fraction(125)
                    row["response_detection_rate"] = fraction(1)
                else:
                    row["expected_wrong_behavior_detections"] = fraction(38)
                    row["behavior_detection_rate"] = fraction(1)
                    row["expected_wrong_response_detections"] = fraction(50)
                    row["response_detection_rate"] = fraction(2, 5)
                with self.assertRaises(plot.ValidationError):
                    plot.validate_composed(report)

    def test_a_sixth_missing_or_extra_policy_fails(self):
        for extra in (False, True):
            report = composed_fixture()
            policies = report["examples_condition_one_query_replay"]["baselines"]
            if extra:
                policies["unknown"] = deepcopy(policies["uniform_random"])
            else:
                del policies["uniform_random"]
            with self.assertRaisesRegex(plot.ValidationError, "six policies"):
                plot.validate_composed(report)

    def test_solver_preserves_original_counts_and_separates_variants(self):
        clean = plot.validate_solver(solver_fixture())
        self.assertEqual(clean["original_counts"]["left"]["VERIFIED"], 33)
        self.assertEqual(clean["original_counts"]["right"]["VERIFIED"], 36)
        self.assertEqual(clean["original_changed_files"], 4)
        self.assertEqual(sum(clean["original_counts"]["left"].values()), 60)
        self.assertNotIn("changed_files", clean)
        self.assertNotIn("SYNTHETIC_PRIVATE_SENTINEL", json.dumps(clean))

    def test_malformed_solver_reports_are_rejected(self):
        mutations = [
            (("comparison_schema_version",), True), (("experiment",), "unknown"),
            (("source", "panel_manifest_version"), 1), (("source", "commit"), "0" * 40),
            (("panel", "selected_tasks"), 574), (("panel", "selection_scope"), "eligible_census"),
            (("denominators", "files"), 60), (("same_non_solver_configuration",), False),
            (("solver_executable_changed",), False), (("common_execution", "model_api_calls"), 1),
            (("runs", "left", "dafny"), "SYNTHETIC_PRIVATE_SENTINEL"),
            (("runs", "left", "z3"), "4.12.1/private"),
            (("runs", "left", "outcome_counts", "ground_truth", "VERIFIED"), 34),
            (("runs", "left", "outcome_counts", "ground_truth", "SOURCE_CHANGED"), 1),
            (("runs", "left", "outcome_counts", "hints_removed", "VERIFIED"), -1),
            (("runs", "left", "outcome_counts", "upstream_label_comparison_denominator"), 44),
            (("runs", "left", "outcome_counts", "upstream_label_concordant"), 41),
            (("status_transitions", "ground_truth", 0, "files"), 32),
            (("status_transitions", "ground_truth", 0, "files"), 0),
            (("status_transitions", "ground_truth", 0, "left_status"), "UNKNOWN"),
            (("changed_files", 0, "left_status"), "TIMEOUT"),
            (("overall", "changed_status_files"), 5), (("overall", "tasks_with_any_status_change"), 60),
        ]
        for path, replacement in mutations:
            with self.subTest(path=path):
                report = solver_fixture()
                change(report, path, replacement)
                with self.assertRaises(plot.ValidationError):
                    plot.validate_solver(report)

    def test_missing_zero_status_is_rejected(self):
        report = solver_fixture()
        del report["runs"]["left"]["outcome_counts"]["ground_truth"]["UNCLASSIFIED"]
        with self.assertRaisesRegex(plot.ValidationError, "schema"):
            plot.validate_solver(report)

    def test_duplicate_transitions_and_changed_files_are_rejected(self):
        for field in ("status_transitions", "changed_files"):
            report = solver_fixture()
            if field == "status_transitions":
                rows = report[field]["ground_truth"]
                rows.append(deepcopy(rows[0]))
            else:
                report[field][1] = deepcopy(report[field][0])
            with self.assertRaises(plot.ValidationError):
                plot.validate_solver(report)

    def test_complete_census_uses_574_and_1148_only(self):
        clean = plot.validate_census(census_fixture())
        self.assertEqual(clean["tasks"], 574)
        self.assertEqual(clean["paired_files"], 1148)
        self.assertEqual(sum(clean["counts"]["ground_truth"].values()), 574)

    def test_partial_or_malformed_census_is_rejected(self):
        mutations = [
            (("summary_schema_version",), 2), (("input_result_schema_version",), 1),
            (("panel", "selection_scope"), "selected_panel_only"),
            (("panel", "selected_tasks"), 60), (("population_coverage", "included_tasks"), 573),
            (("population_coverage", "all_eligible_tasks_included"), False),
            (("pairing_validation", "normalized_filenames_match"), False),
            (("pairing_validation", "tasks_with_ground_truth_task_id"), 573),
            (("pairing_validation", "bundled_source_records_sha256"), "b" * 64),
            (("denominators", "paired_files"), 120),
            (("pair_transition_counts", 0, "tasks"), 499),
            (("outcome_counts", "ground_truth", "VERIFIED"), 499),
        ]
        for path, replacement in mutations:
            with self.subTest(path=path):
                report = census_fixture()
                change(report, path, replacement)
                with self.assertRaises(plot.ValidationError):
                    plot.validate_census(report)


class InputAndCliTests(unittest.TestCase):
    def test_input_hash_is_over_original_bytes(self):
        raw = b'{"value": 7}\n'
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "summary.json"
            path.write_bytes(raw)
            report, metadata = plot.load_report(path)
        self.assertEqual(report, {"value": 7})
        self.assertEqual(metadata, {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})

    def test_duplicate_nonfinite_nonobject_and_malformed_json_fail(self):
        cases = [b'{"x":1,"x":2}', b'{"x":NaN}', b'{"x":Infinity}', b'[]', b'{',
                 b'\xff', '{"x":1}'.encode("utf-16")]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "summary.json"
            for raw in cases:
                with self.subTest(raw=raw):
                    path.write_bytes(raw)
                    with self.assertRaises(plot.ValidationError):
                        plot.load_report(path)

    def test_oversized_json_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "summary.json"
            path.write_bytes(b'{}' + b' ' * 10)
            with patch.object(plot, "MAX_INPUT_BYTES", 10):
                with self.assertRaisesRegex(plot.ValidationError, "size"):
                    plot.load_report(path)

    def test_malformed_input_is_rejected_before_rendering(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.json"
            path.write_text('{"secret":"SYNTHETIC_PRIVATE_SENTINEL"}', encoding="utf-8")
            stream = io.StringIO()
            with patch.object(plot, "render_bundle") as render, redirect_stderr(stream):
                code = plot.main(["--composed", str(path)])
            self.assertEqual(code, 2)
            render.assert_not_called()
            self.assertNotIn("SYNTHETIC_PRIVATE_SENTINEL", stream.getvalue())

    def test_invalid_optional_census_rejects_whole_bundle_before_rendering(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            census = census_fixture()
            census["population_coverage"]["included_tasks"] = 573
            paths = [root / name for name in ("composed.json", "solver.json", "census.json")]
            for path, report in zip(paths, (composed_fixture(), solver_fixture(), census)):
                path.write_text(json.dumps(report), encoding="utf-8")
            with patch.object(plot, "render_bundle") as render, redirect_stderr(io.StringIO()):
                code = plot.main(["--composed", str(paths[0]), "--solver-summary", str(paths[1]),
                                  "--census-summary", str(paths[2])])
            self.assertEqual(code, 2)
            render.assert_not_called()

    def test_output_outside_ignored_review_root_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(plot.ValidationError, "runs/experiment-figures"):
                plot.render_bundle({}, {}, Path(directory) / "manuscript", {})

    def test_existing_output_is_refused_without_overwriting(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(plot, "OUTPUT_ROOT", Path(directory)):
            destination = Path(directory) / "existing"
            destination.mkdir()
            sentinel = destination / "keep.txt"
            sentinel.write_text("keep", encoding="utf-8")
            with self.assertRaisesRegex(plot.ValidationError, "already exists"):
                plot.render_bundle({}, {}, destination, {})
            self.assertEqual(sentinel.read_text(), "keep")

    def test_symlink_escape_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            root, outside = Path(directory) / "allowed", Path(directory) / "outside"
            root.mkdir()
            outside.mkdir()
            (root / "escape").symlink_to(outside, target_is_directory=True)
            with patch.object(plot, "OUTPUT_ROOT", root):
                with self.assertRaises(plot.ValidationError):
                    plot.render_bundle({}, {}, root / "escape/figures", {})


@unittest.skipUnless(importlib.util.find_spec("matplotlib"), "optional local matplotlib is unavailable")
class RenderingTests(unittest.TestCase):
    def test_census_tool_errors_remain_in_both_series(self):
        report = census_fixture()
        for variant, previous in (("ground_truth", "VERIFIED"), ("hints_removed", "VERIFICATION_FAILED")):
            report["outcome_counts"][variant][previous] -= 1
            report["outcome_counts"][variant]["TOOL_ERROR"] = 1
        report["outcome_counts"]["upstream_label_concordant"] -= 1
        report["outcome_counts"]["upstream_label_comparison_denominator"] -= 1
        report["denominators"]["upstream_label_comparison_tasks"] -= 1
        report["pair_transition_counts"][0]["tasks"] -= 1
        report["pair_transition_counts"].append({"ground_truth_status": "TOOL_ERROR",
                                                "hints_removed_status": "TOOL_ERROR", "tasks": 1})
        clean = plot.validate_census(report)
        for variant in plot.VARIANTS:
            self.assertEqual(set(clean["counts"][variant]), set(plot.STATUSES))
            self.assertEqual(clean["counts"][variant]["TOOL_ERROR"], 1)
            self.assertEqual(sum(clean["counts"][variant].values()), 574)
        matplotlib, plt, style, _ = plot.plotting()
        with matplotlib.rc_context(style):
            figure = plot.compatibility_figure(plt, clean, census=True)
            try:
                self.assertIn("Tool error", [item.get_text() for item in figure.axes[0].get_yticklabels()])
                self.assertIn("574 files per variant", " ".join(item.get_text() for item in figure.texts))
            finally:
                plt.close(figure)

    def test_agg_vector_exports_and_byte_determinism(self):
        composed = plot.validate_composed(composed_fixture())
        solver = plot.validate_solver(solver_fixture())
        census = plot.validate_census(census_fixture())
        inputs = {"synthetic": {"sha256": "a" * 64, "bytes": 1}}
        with tempfile.TemporaryDirectory() as directory, patch.object(plot, "OUTPUT_ROOT", Path(directory)):
            first, second = Path(directory) / "first", Path(directory) / "second"
            manifest = plot.render_bundle(composed, solver, first, inputs, census=census)
            plot.render_bundle(composed, solver, second, inputs, census=census)
            self.assertEqual(len(manifest["figures"]), 12)
            self.assertEqual(manifest["rendering_versions"]["backend"].lower(), "agg")
            self.assertIn(manifest["rendering_versions"]["font_family"],
                          ("Arial", "Helvetica", "DejaVu Sans"))
            for path in first.iterdir():
                with self.subTest(file=path.name):
                    raw = path.read_bytes()
                    self.assertEqual(raw, (second / path.name).read_bytes())
                    self.assertNotIn(b"SYNTHETIC_PRIVATE_SENTINEL", raw)
                    if path.suffix == ".pdf":
                        self.assertTrue(raw.startswith(b"%PDF"))
                        self.assertNotIn(b"/Subtype /Image", raw)
                        self.assertIn(b"/FontFile2", raw)
                    elif path.suffix == ".svg":
                        self.assertIn(b"<text", raw)
                        self.assertNotIn(b"<image", raw)
                    elif path.suffix == ".png":
                        self.assertTrue(raw.startswith(b"\x89PNG\r\n\x1a\n"))
            for artifact in manifest["figures"]:
                raw = (first / artifact["file"]).read_bytes()
                self.assertEqual(hashlib.sha256(raw).hexdigest(), artifact["sha256"])
            text = (first / "interim_conditional_detection.svg").read_text()
            self.assertIn("n = 125", text)
            self.assertIn("n = 38", text)
            self.assertIn("24 queries per policy", text)

    def test_round_ticks_and_fixed_analysis_order(self):
        matplotlib, plt, style, _ = plot.plotting()
        composed = plot.validate_composed(composed_fixture())
        solver = plot.validate_solver(solver_fixture())
        with matplotlib.rc_context(style):
            for builder, data, ticks in ((plot.assigned_figure, composed, [0, 60, 120, 180, 240]),
                                          (plot.detection_figure, composed, [0, 25, 50, 75, 100]),
                                          (plot.compatibility_figure, solver, [0, 15, 30, 45, 60])):
                figure = builder(plt, data)
                try:
                    for axis in figure.axes:
                        self.assertEqual(list(axis.get_xticks()), ticks)
                    if builder is plot.detection_figure:
                        self.assertEqual([item.get_text() for item in figure.axes[0].get_yticklabels()],
                                         [label for _, label in plot.POLICIES])
                finally:
                    plt.close(figure)

    def test_failed_render_cleans_staging_directory(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(plot, "OUTPUT_ROOT", Path(directory)):
            destination = Path(directory) / "new"
            with patch.object(plot, "assigned_figure", side_effect=RuntimeError("synthetic failure")):
                with self.assertRaises(RuntimeError):
                    plot.render_bundle({}, {}, destination, {})
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_cli_writes_only_source_free_manifest_and_fixed_log(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(plot, "OUTPUT_ROOT", Path(directory)):
            root = Path(directory)
            paths = [root / "composed.json", root / "solver.json"]
            for path, report in zip(paths, (composed_fixture(), solver_fixture())):
                path.write_text(json.dumps(report), encoding="utf-8")
            stream = io.StringIO()
            with redirect_stdout(stream):
                code = plot.main(["--composed", str(paths[0]), "--solver-summary", str(paths[1]),
                                  "--output-dir", str(root / "figures")])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(stream.getvalue())["figures"], 3)
            manifest = json.loads((root / "figures/manifest.json").read_text())
            self.assertEqual(manifest["inputs"]["interim_first_party_report"]["sha256"],
                             hashlib.sha256(paths[0].read_bytes()).hexdigest())
            self.assertNotIn("SYNTHETIC_PRIVATE_SENTINEL", json.dumps(manifest))


if __name__ == "__main__":
    unittest.main()
