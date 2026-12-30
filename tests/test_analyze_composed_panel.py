import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from scripts.composed_panel import ROUTES, plan
from scripts.analyze_composed_panel import analyze, main
from ucode.composed_contracts import COMPOSED_FAMILIES
from ucode.provider_registry import ProviderResponseRecord, prompt_digest


def _task_id(request_id, route):
    condition, rest = request_id.split("-", 1)
    return condition, rest[: -(len(route) + 1)]


def _candidate(task_id):
    sparse_id = task_id.removesuffix("-exact").removesuffix("-sparse")
    task_prefix, parameter = sparse_id.rsplit("-", 1)
    return COMPOSED_FAMILIES[task_prefix][1](int(parameter))


def _write_panel(root, overrides=None):
    overrides = overrides or {}
    for request_id, route, prompt in plan(ROUTES):
        _, task_id = _task_id(request_id, route)
        response = json.dumps(_candidate(task_id))
        status = "completed"
        finish_reason = "stop"
        error_category = None
        if request_id in overrides:
            response, status, finish_reason, error_category = overrides[request_id]
        record = ProviderResponseRecord(
            request_id=request_id,
            provider_id=route,
            model_id=route + "-fixture",
            prompt_sha256=prompt_digest(prompt),
            response_text=response if status == "completed" else "",
            finish_reason=finish_reason,
            input_tokens=10,
            output_tokens=4,
            elapsed_seconds=0.25,
            status=status,
            error_category=error_category,
        )
        (root / (request_id + ".jsonl")).write_text(
            json.dumps(record.to_json(), sort_keys=True) + "\n", encoding="utf-8"
        )


class AnalyzeComposedPanelTests(unittest.TestCase):
    def test_strict_full_plan_summarizes_conditions_routes_pairs_and_telemetry(self):
        jobs = plan(ROUTES)
        self.assertEqual(len(jobs), 240)
        syntax_id = jobs[1][0]
        service_id = jobs[2][0]
        overrides = {
            syntax_id: ("not-json", "completed", "stop", None),
            service_id: ("", "failed", "error", "authorization failed: sk-test-secret"),
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_panel(root, overrides)
            report = analyze(root)

        self.assertEqual(report["mode"], "strict_complete")
        self.assertEqual(report["planned_slots"], 240)
        self.assertEqual(report["slots"]["recorded"], 240)
        self.assertEqual(report["slots"]["service_failure"], 1)
        self.assertEqual(report["slots"]["syntax_failure"], 1)
        self.assertEqual(report["slots"]["exact"], 238)
        self.assertEqual(report["slots"]["input_tokens_total"], 2400)
        self.assertEqual(report["slots"]["output_tokens_total"], 960)
        self.assertEqual(report["slots"]["elapsed_seconds_total"], 60.0)
        self.assertEqual(report["by_condition"]["prose"]["planned"], 120)
        self.assertEqual(report["by_condition"]["examples"]["planned"], 120)
        for route in ROUTES:
            self.assertEqual(report["by_route"][route]["planned"], 48)
            self.assertEqual(report["by_condition_route"]["prose"][route]["planned"], 24)
            self.assertEqual(report["by_condition_route"]["examples"][route]["planned"], 24)
            self.assertEqual(report["pairs_by_route"][route]["planned_pairs"], 24)
        self.assertEqual(report["pairs"]["planned_pairs"], 120)
        self.assertEqual(report["pairs"]["paired_parseable_denominator"], 118)
        self.assertEqual(report["pairs"]["paired_evaluated_denominator"], 118)
        self.assertEqual(
            report["paired_outcomes_axes"], {"rows": "prose", "columns": "examples"}
        )
        self.assertEqual(report["paired_outcomes"]["exact"]["exact"], 118)

    def test_partial_counts_missing_and_empty_paired_cells_and_strict_rejects(self):
        jobs = plan(ROUTES)
        first_prose = next(
            job for job in jobs if job[0].startswith("prose-") and job[1] == ROUTES[0]
        )
        first_examples = next(
            job for job in jobs
            if job[0].startswith("examples-")
            and _task_id(job[0], job[1])[1] == _task_id(first_prose[0], first_prose[1])[1]
            and job[1] == ROUTES[0]
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_panel(root)
            (root / (first_prose[0] + ".jsonl")).unlink()
            (root / (first_examples[0] + ".jsonl")).write_text("", encoding="utf-8")
            report = analyze(root, partial=True)
            output = StringIO()
            with patch(
                "sys.argv", ["analyze_composed_panel", "--receipts", str(root), "--partial"]
            ):
                with redirect_stdout(output):
                    main()
            cli_report = json.loads(output.getvalue())
            with self.assertRaisesRegex(ValueError, "strict complete mode"):
                analyze(root)

        self.assertEqual(report["slots"]["missing"], 1)
        self.assertEqual(report["slots"]["incomplete"], 1)
        self.assertEqual(report["pairs"]["pairs_with_missing_slot"], 1)
        self.assertEqual(report["pairs"]["pairs_with_incomplete_slot"], 1)
        self.assertEqual(report["pairs"]["pairs_with_unrecorded_slot"], 1)
        self.assertEqual(report["pairs"]["paired_parseable_denominator"], 119)
        self.assertEqual(report["pairs"]["paired_evaluated_denominator"], 119)
        self.assertEqual(cli_report["mode"], "partial")
        self.assertEqual(cli_report["slots"]["missing"], 1)

    def test_sparse_only_and_evaluation_failure_are_counted(self):
        jobs = plan(ROUTES)
        sparse_id = next(
            request_id for request_id, route, _ in jobs
            if request_id == f"prose-composed_deadzone_cap-2-sparse-{route}"
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_panel(root)
            # Replace one exact candidate with an expression matching the three
            # sparse anchors while failing the full finite domain.
            request_id, route, prompt = next(job for job in jobs if job[0] == sparse_id)
            record = ProviderResponseRecord(
                request_id, route, route + "-fixture", prompt_digest(prompt),
                '["min",2,["abs","x"]]', "stop", input_tokens=None,
                output_tokens=None, elapsed_seconds=0.0,
            )
            (root / (request_id + ".jsonl")).write_text(json.dumps(record.to_json()) + "\n")
            with patch(
                "scripts.analyze_composed_panel.verify",
                side_effect=RuntimeError("private details"),
            ):
                failed_evaluation = analyze(root)

        self.assertEqual(failed_evaluation["slots"]["evaluation_failure"], 240)
        self.assertEqual(failed_evaluation["pairs"]["paired_parseable_denominator"], 120)

        # The ordinary verifier classifies the anchor-matching candidate as
        # sparse-only in its own slot.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_panel(root)
            (root / (sparse_id + ".jsonl")).write_text(json.dumps(record.to_json()) + "\n")
            ordinary = analyze(root)
        self.assertEqual(ordinary["slots"]["sparse_only"], 1)
        self.assertEqual(ordinary["slots"]["input_tokens_total"], 2390)
        self.assertEqual(ordinary["slots"]["input_token_receipts"], 239)
        self.assertEqual(ordinary["slots"]["elapsed_seconds_total"], 59.75)
        self.assertEqual(ordinary["pairs"]["paired_evaluated_denominator"], 120)
        self.assertEqual(ordinary["paired_outcomes"]["sparse_only"]["exact"], 1)
        self.assertEqual(ordinary["paired_outcomes"]["exact"]["exact"], 119)

    def test_summary_and_cli_never_emit_response_text_or_error_details(self):
        jobs = plan(ROUTES)
        secret_response = "RESPONSE_TEXT_CANARY"
        service_id = jobs[0][0]
        overrides = {
            service_id: ("", "failed", "error", "credential-canary-123"),
            jobs[1][0]: (secret_response, "completed", "stop", None),
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_panel(root, overrides)
            report = analyze(root)
            output = StringIO()
            with patch("sys.argv", ["analyze_composed_panel", "--receipts", str(root)]):
                with redirect_stdout(output):
                    main()

        serialized = json.dumps(report) + output.getvalue()
        self.assertNotIn(secret_response, serialized)
        self.assertNotIn("credential-canary-123", serialized)
        self.assertNotIn("sk-test-secret", serialized)

    def test_rejects_mismatched_and_unexpected_receipts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_panel(root)
            target = root / (plan(ROUTES)[0][0] + ".jsonl")
            row = json.loads(target.read_text(encoding="utf-8"))
            row["prompt_sha256"] = "0" * 64
            target.write_text(json.dumps(row) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "does not match"):
                analyze(root)
            target.unlink()
            (root / "unexpected.jsonl").write_text("{}\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unexpected JSONL"):
                analyze(root, partial=True)


if __name__ == "__main__":
    unittest.main()
