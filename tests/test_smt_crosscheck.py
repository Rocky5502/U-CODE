"""Offline ContractPairs SMT checks, skipped when the optional solver is absent."""
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts.crosscheck_contract_smt import main
from ucode import contract_benchmark as benchmark
from ucode.provider_registry import ProviderResponseRecord, prompt_digest
from ucode.smt_crosscheck import _check_negation, crosscheck

try:
    import z3
except ImportError:
    z3 = None


EXACT, SPARSE = benchmark.build_tasks()[:2]
REFERENCE = '["+",["*",2,"x"],1]'


def receipt(rid, text=REFERENCE, task=EXACT):
    return ProviderResponseRecord(
        rid, "openai", "offline", prompt_digest(benchmark.prompt_for(task)), text, "stop"
    )


def run_cli(*args):
    output = StringIO()
    with redirect_stdout(output):
        code = main(args)
    return code, json.loads(output.getvalue())


@unittest.skipIf(z3 is None, "optional z3-solver required")
class SMTCrosscheckTests(unittest.TestCase):
    def test_all_controls_match_replayed_benchmark_without_using_oracle(self):
        with patch.object(benchmark, "oracle", side_effect=AssertionError("oracle accessed")):
            code, report = run_cli()
        self.assertEqual(code, 0)
        self.assertEqual(report["mode"], "deterministic_controls")
        self.assertEqual(report["study_use"], "engineering_diagnostic_only")
        self.assertIn("No proof certificate", report["scope"])
        self.assertEqual(report["z3_version"], z3.get_version_string())
        total = report["summary"]
        self.assertEqual(total["tasks"], 96)
        self.assertEqual(total["agreements"], 288)
        self.assertEqual(total["disagreements"], 0)
        self.assertEqual(total["validated_counterexamples"], 144)
        self.assertEqual(
            total["smt_counts"], {"sat": 144, "unsat": 144, "unknown": 0, "not_run": 0}
        )
        self.assertEqual(report["by_variant"]["exact"]["smt_counts"]["sat"], 96)
        self.assertEqual(report["by_variant"]["sparse"]["smt_counts"]["sat"], 48)

        tasks = benchmark.build_tasks()
        _, _, evidence = benchmark.run_controls(tasks)
        expected = {e["pair_id"]: e["receipt"] for e in evidence}
        for task, case in zip(tasks, report["contracts"], strict=True):
            self.assertEqual(case["specification_sha256"], benchmark.digest(task))
            for row in case["candidates"]:
                replayed = expected.pop(row["candidate_id"])
                self.assertEqual(row["candidate_sha256"], replayed["candidate_sha256"])
                self.assertEqual(row["status"], replayed["status"])
                if row["status"] == "proved":
                    self.assertEqual(row["smt_status"], "unsat")
                    self.assertNotIn("counterexample", row)
                    continue
                self.assertEqual(row["smt_status"], "sat")
                witness = row["counterexample"]
                x = witness["x"]
                self.assertEqual(witness["expected"], dict(task["obligations"])[x])
                self.assertEqual(witness["actual"], replayed["outputs"][benchmark.DOMAIN.index(x)])
                self.assertNotEqual(witness["actual"], witness["expected"])
                self.assertTrue(row["counterexample_validated"])
        self.assertFalse(expected)

    def test_symbolic_query_uses_only_syntax_and_stated_obligations(self):
        program = benchmark.load_expression(REFERENCE)
        changed = [*EXACT["obligations"][:-1], [8, 18]]
        with patch.object(benchmark, "_scalar", side_effect=AssertionError), patch.object(
            benchmark, "_vector", side_effect=AssertionError
        ):
            result = _check_negation(program, changed, 5000)
            self.assertEqual(result["counterexample"], {"x": 8, "expected": 18, "actual": 17})
            self.assertEqual(
                _check_negation(program, SPARSE["obligations"], 5000), {"smt_status": "unsat"}
            )

    def test_integer_arithmetic_and_parser_bounds(self):
        term = 32
        for _ in range(5):
            term = ["*", term, term]  # 63 nodes, result exceeds 64 bits.
        records = [receipt("big", json.dumps(term))]
        for i, text in enumerate(
            (
                "true",
                "33",
                "1.5",
                '["exec",0]',
                '["+",1]',
                " " * 4097 + "0",
                '["abs",' * 12 + "1" + "]" * 12,
                json.dumps(["abs", term]),
            )
        ):
            records.append(receipt(str(i), text))
        report = crosscheck(records)
        self.assertEqual(report["summary"]["smt_counts"]["not_run"], 16)
        for case in report["contracts"]:
            row = next(r for r in case["candidates"] if r["candidate_id"] == "big")
            self.assertTrue(row["counterexample_validated"])
            self.assertEqual(row["counterexample"]["actual"], 32**32)

    def test_cached_files_keep_errors_and_bind_both_variants(self):
        failed = replace(
            receipt("failed"),
            status="failed",
            response_text="",
            response_sha256=None,
            error_category="timeout",
            finish_reason="error",
        )
        records = [
            receipt("good"),
            receipt("bad", "not an expression"),
            failed,
            receipt("zero", "0"),
        ]
        files = [
            StringIO("".join(json.dumps(r.to_json()) + "\n" for r in batch))
            for batch in (records[:2], records[2:])
        ]
        with patch.object(Path, "open", side_effect=files):
            code, report = run_cli("--receipts", "a.jsonl", "b.jsonl", "--timeout-ms", "3000")
        self.assertEqual(code, 0)
        self.assertEqual(report, crosscheck(reversed(records), timeout_ms=3000))
        self.assertEqual(report["mode"], "cached_panel")
        self.assertEqual(report["timeout_ms"], 3000)
        self.assertNotIn("response_text", json.dumps(report))
        self.assertNotIn("not an expression", json.dumps(report))
        self.assertEqual(report["summary"]["timeouts"], 0)
        for task, case in zip((EXACT, SPARSE), report["contracts"], strict=True):
            self.assertEqual(case["task_id"], task["task_id"])
            rows = {r["candidate_id"]: r for r in case["candidates"]}
            self.assertEqual(rows["good"]["smt_status"], "unsat")
            self.assertEqual(rows["zero"]["smt_status"], "sat")
            self.assertEqual(rows["bad"]["status"], "parse_error")
            self.assertEqual(rows["failed"]["status"], "provider_error")
            for name in ("bad", "failed"):
                self.assertEqual(rows[name]["smt_status"], "not_run")
                self.assertIsNone(rows[name]["agrees_with_replay"])

    def test_rejects_invalid_panels_timeouts_and_failed_replays(self):
        a = receipt("a")
        for records in (
            [],
            [a, a],
            [replace(a, prompt_sha256="0" * 64)],
            [a, replace(a, request_id="b", model_id="other")],
        ):
            with self.assertRaises(ValueError):
                crosscheck(records)
        for timeout in (0, -1, True, 1.2, 2**32):
            with self.assertRaises(ValueError):
                crosscheck([a], timeout_ms=timeout)
        with patch.object(benchmark, "replay", return_value=False):
            for r in (a, receipt("bad", "0")):
                with self.assertRaisesRegex(ValueError, "replay mismatch"):
                    crosscheck([r])

    def test_timeout_and_other_unknowns_are_neither_matches_nor_mismatches(self):
        with patch.object(z3, "Solver") as factory:
            solver = factory.return_value
            solver.check.return_value = z3.unknown
            solver.reason_unknown.side_effect = ["timeout", "incomplete"]
            report = crosscheck([receipt("a")], timeout_ms=17)
            solver.set.assert_called_with(timeout=17)
            solver.model.assert_not_called()
        counts = report["summary"]
        self.assertEqual(counts["replayed"], 2)
        self.assertEqual(counts["smt_counts"]["unknown"], 2)
        self.assertEqual(counts["unknown_reasons"], {"timeout": 1, "incomplete": 1})
        self.assertEqual(counts["timeouts"], 1)
        self.assertEqual(counts["agreements"], 0)
        self.assertEqual(counts["disagreements"], 0)
        for case in report["contracts"]:
            self.assertIsNone(case["candidates"][0]["agrees_with_replay"])

    def test_wrong_model_value_or_unconstrained_input_fails_validation(self):
        with patch.object(z3, "Solver") as factory:
            solver = factory.return_value
            solver.check.return_value = z3.sat
            # Wrong output at x=0, then a real failure outside the sparse obligations.
            solver.model.return_value.eval.side_effect = list(map(z3.IntVal, (0, 3, 1, 0)))
            report = crosscheck([receipt("zero", "0")])
        self.assertEqual(report["summary"]["invalid_counterexamples"], 2)
        self.assertEqual(report["summary"]["disagreements"], 2)
        self.assertEqual(report["summary"]["validated_counterexamples"], 0)

    def test_disagreement_survives_summary_and_sets_exit_code(self):
        data = StringIO(json.dumps(receipt("zero", "0").to_json()))
        with patch.object(Path, "open", return_value=data), patch.object(z3, "Solver") as factory:
            factory.return_value.check.return_value = z3.unsat
            code, report = run_cli("--summary", "--receipts", "cached.jsonl")
        self.assertEqual(code, 1)
        self.assertNotIn("contracts", report)
        self.assertEqual(report["summary"]["disagreements"], 2)


if __name__ == "__main__":
    unittest.main()
