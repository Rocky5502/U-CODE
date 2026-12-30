"""Offline checks of ContractPairs witness denominators and evaluator isolation."""
from collections import Counter
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from scripts.analyze_contract_witnesses import main
from ucode import contract_benchmark as benchmark
from ucode.contract_witnesses import (
    analyze_contract,
    analyze_controls,
    analyze_panel,
    one_point_audit,
)
from ucode.provider_registry import ProviderResponseRecord, prompt_digest


EXACT, SPARSE = benchmark.build_tasks()[:2]


def affine(*bumps):
    """2x + 1 with an independent unit increment at each listed input."""
    term = ["+", ["+", "x", "x"], 1]
    for x in bumps:
        term = ["+", term, ["max", 0, ["-", 1, ["abs", ["-", "x", x]]]]]
    return json.dumps(term)


def receipt(rid, text, task=SPARSE):
    return ProviderResponseRecord(
        rid, "openai", "offline", prompt_digest(benchmark.prompt_for(task)), text, "stop"
    )


def run_cli(*args):
    stream = StringIO()
    with redirect_stdout(stream):
        main(args)
    return json.loads(stream.getvalue())


class ContractWitnessTests(unittest.TestCase):
    def test_conditioning_excludes_own_behavior_and_failed_proofs(self):
        inputs = {
            "a": affine(),
            "b": affine(1),
            "c": affine(2),
            "alias": '["+",1,["*",2,"x"]]',
            "fails_only_at_anchor": affine(0),
        }
        case = analyze_contract(SPARSE, inputs)
        rows = {r["candidate_id"]: r for r in case.candidates}
        self.assertEqual(len(case.versions), 3)
        self.assertEqual(rows["a"]["behavior_sha256"], rows["alias"]["behavior_sha256"])
        self.assertEqual(set(case.free_inputs), set(benchmark.DOMAIN) - set(benchmark.ANCHORS))
        for name in ("a", "alias", "b", "c"):
            row = rows[name]
            self.assertEqual(row["peer_count"], 2)
            self.assertEqual(row["peer_input_pairs"], 28)
            self.assertEqual(row["any_disagreement"], 1)
            self.assertEqual(set(row["local_disagreement"]), set(case.free_inputs))
        self.assertEqual(rows["a"]["local_disagreement"][1], 1 / 2)
        self.assertEqual(rows["a"]["mean_disagreement"], 2 / 28)
        self.assertEqual(rows["b"]["local_disagreement"][1], 1)
        self.assertEqual(rows["b"]["local_disagreement"][2], 1 / 2)
        self.assertEqual(rows["b"]["mean_disagreement"], 3 / 28)
        failed = rows["fails_only_at_anchor"]
        self.assertEqual(failed["status"], "counterexample")
        self.assertEqual(failed["peer_count"], 3)
        self.assertEqual(failed["any_disagreement"], 2 / 3)
        self.assertEqual(failed["mean_disagreement"], 2 / 42)
        self.assertEqual(case.maximizers, (1, 2))
        self.assertEqual(case.selected_x, 1)
        self.assertEqual(case.partition_disagreement[1], 4 / 9)
        self.assertEqual(case, analyze_contract(SPARSE, dict(reversed(inputs.items()))))

    def test_partition_scores_match_exhaustive_independent_draws(self):
        case = analyze_contract(
            SPARSE,
            {
                "a": affine(),
                "b": affine(2),
                "c": affine(2, 3),
                "d": affine(1, 3, 3),
            },
        )
        for x in case.free_inputs:
            i = benchmark.DOMAIN.index(x)
            pairs = [a[i] != b[i] for a in case.versions for b in case.versions]
            self.assertEqual(case.partition_disagreement[x], sum(pairs) / len(pairs))
        self.assertEqual(case.partition_disagreement[1], 6 / 16)
        self.assertEqual(case.partition_disagreement[2], 8 / 16)
        self.assertEqual(case.partition_disagreement[3], 10 / 16)
        self.assertEqual(case.selected_x, 3)

    def test_no_peers_is_missing_and_full_contract_is_structural_zero(self):
        empty = analyze_contract(SPARSE, {"fails": affine(0)})
        self.assertFalse(empty.versions)
        self.assertEqual(set(empty.partition_disagreement.values()), {None})
        single = analyze_contract(SPARSE, {"a": affine(1), "b": affine(1)})
        self.assertEqual(set(single.partition_disagreement.values()), {0})
        for case in (empty, single):
            self.assertIsNone(case.selected_x)
            for row in case.candidates:
                self.assertEqual(row["peer_count"], 0)
                self.assertIsNone(row["mean_disagreement"])
                self.assertIsNone(row["any_disagreement"])
                self.assertEqual(set(row["local_disagreement"].values()), {None})
        full = analyze_contract(EXACT, {"good": affine(), "bad": affine(1)})
        self.assertEqual(full.free_inputs, ())
        self.assertIsNone(full.fixed_x)
        self.assertIsNone(full.selected_x)
        self.assertEqual(full.partition_disagreement, {})
        for row in full.candidates:
            self.assertEqual(row["local_disagreement"], {})
            self.assertEqual(row["mean_disagreement"], 0)
            self.assertEqual(row["any_disagreement"], 0)
        audit = one_point_audit([single, full])
        self.assertEqual(audit["wrong_proofs"], 1)
        self.assertEqual(audit["audited_wrong_proofs"], 0)
        self.assertIsNone(audit["additional_vs_uniform"])

    def test_audit_counts_distinct_proofs_even_when_truth_is_outside_panel(self):
        # All four behaviors share an error at the fixed point. It has zero
        # partition gain and catches more errors than the selected point.
        case = analyze_contract(
            SPARSE,
            {
                "a": affine(-7),
                "b": affine(-7, -2),
                "c": affine(-7, 3),
                "d": affine(-7, -2, 3),
                "duplicate": affine(-7, -2, 3),
                "already_rejected": affine(0),
            },
        )
        self.assertEqual(case.maximizers, (-2, 3))
        self.assertEqual(case.selected_x, -2)
        self.assertEqual(case.fixed_x, -7)
        audit = one_point_audit([case])
        self.assertEqual(audit["audited_wrong_proofs"], 4)
        self.assertEqual(audit["selected_rejections"], 2)
        self.assertEqual(audit["fixed_rejections"], 4)
        self.assertEqual(audit["uniform_expected_rejections"], 8 / 14)
        self.assertEqual(audit["additional_vs_fixed"], -2)
        self.assertEqual(audit["additional_vs_uniform"], 20 / 14)
        with self.assertRaisesRegex(ValueError, "duplicate task"):
            one_point_audit([case, case])

    def test_no_oracle_or_exact_sibling_for_selection(self):
        records = [receipt("a", affine()), receipt("b", affine(2))]
        before = analyze_panel(records)
        text, program, _ = benchmark.FAMILIES["affine"]
        forbidden = Mock(side_effect=AssertionError("evaluator accessed during selection"))
        with patch.dict(benchmark.FAMILIES, {"affine": (text, program, forbidden)}), patch.object(
            benchmark, "oracle", forbidden
        ):
            self.assertEqual(analyze_panel(records), before)
            self.assertEqual(len(analyze_controls()), 96)
            forbidden.assert_not_called()
        # Change the exact sibling and allow only the sparse task to prove.
        changed = dict(EXACT, obligations=[[x, 99] for x in benchmark.DOMAIN])
        with patch.object(benchmark, "build_tasks", return_value=[changed, SPARSE]):
            after = analyze_panel(records)
        self.assertFalse(after[0].versions)
        self.assertEqual(after[1], before[1])
        self.assertEqual(before[1].selected_x, 2)
        self.assertEqual(one_point_audit(before)["selected_rejections"], 1)

        def alternate(x, k):
            return 2 * x + k + 2 * (x == 2)

        with patch.dict(benchmark.FAMILIES, {"affine": (text, program, alternate)}):
            self.assertEqual(analyze_panel(records), before)
            self.assertEqual(one_point_audit(before)["selected_rejections"], 2)

    def test_replay_mismatch_is_fatal_for_proofs_and_counterexamples(self):
        with patch.object(benchmark, "replay", return_value=False):
            for text in (affine(), affine(0)):
                with self.assertRaisesRegex(ValueError, "replay mismatch"):
                    analyze_contract(SPARSE, {"x": text})

    def test_bounded_panel_and_prompt_isolation(self):
        other = benchmark.build_tasks()[2]
        failed = replace(
            receipt("timeout", affine()),
            status="failed",
            response_text="",
            response_sha256=None,
            error_category="timeout",
            finish_reason="error",
        )
        records = [
            receipt("a", affine()),
            receipt("b", affine(3)),
            failed,
            receipt("code", 'print("untrusted")'),
            receipt("huge", " " * 4097 + "0"),
            receipt("deep", '["abs",' * 14 + "1" + "]" * 14),
            receipt("other", affine(), other),
        ]
        exact, sparse, _, second = analyze_panel(records)
        self.assertEqual(len(exact.versions), 1)
        self.assertEqual(sparse.selected_x, 3)
        self.assertEqual(
            Counter(r["status"] for r in sparse.candidates),
            {"provider_error": 1, "parse_error": 3, "proved": 2},
        )
        self.assertEqual(len(second.candidates), 1)
        self.assertFalse(second.versions)
        for row in sparse.candidates:
            if row["status"] != "proved":
                self.assertNotIn("mean_disagreement", row)
        a = records[0]
        for invalid in (
            [],
            [a, a],
            [replace(a, prompt_sha256="0" * 64)],
            [a, replace(a, request_id="new", model_id="mixed")],
        ):
            with self.assertRaises(ValueError):
                analyze_panel(invalid)

    def test_control_parity_and_one_point_totals(self):
        cases = analyze_controls()
        _, _, evidence = benchmark.run_controls(benchmark.build_tasks())
        expected = {
            r["pair_id"]: (r["receipt"]["status"], benchmark.digest(r["receipt"]["outputs"]))
            for r in evidence
        }
        actual = {
            r["candidate_id"]: (r["status"], r["behavior_sha256"])
            for case in cases
            for r in case.candidates
        }
        self.assertEqual(actual, expected)
        self.assertEqual(len(actual), 288)
        for case in cases:
            if case.variant == "sparse":
                self.assertEqual(case.selected_x, 1)
                self.assertEqual(case.partition_disagreement[1], 1 / 2)
                for row in case.candidates:
                    if row["status"] == "proved":
                        self.assertEqual(row["mean_disagreement"], 1 / 14)
        audit = one_point_audit(cases)
        self.assertEqual(audit["wrong_proofs"], 48)
        self.assertEqual(audit["audited_tasks"], 48)
        self.assertEqual(audit["selected_rejections"], 48)
        self.assertEqual(audit["fixed_rejections"], 0)
        self.assertEqual(audit["uniform_expected_rejections"], 48 / 14)
        self.assertEqual(audit["additional_vs_uniform"], 48 * 13 / 14)

    def test_cli_receipts_and_opt_in_audit(self):
        records = [receipt("a", affine()), receipt("b", affine(3)), receipt("c", affine(3))]
        data = "".join(json.dumps(r.to_json()) + "\n" for r in records)
        with patch.object(Path, "open", return_value=StringIO(data)):
            report = run_cli("--receipts", "mock.jsonl")
        self.assertNotIn("one_point_audit", report)
        self.assertNotIn("response_text", json.dumps(report))
        sparse = report["by_variant"]["sparse"]
        self.assertEqual(sparse["status_counts"]["proved"], 3)
        self.assertEqual(sparse["distinct_proved_behaviors"], 2)
        self.assertEqual(report["contracts"][1]["candidates"][0]["local_disagreement"]["3"], 1)
        audited = run_cli("--summary", "--audit")
        self.assertNotIn("contracts", audited)
        self.assertEqual(audited["one_point_audit"]["additional_vs_fixed"], 48)


if __name__ == "__main__":
    unittest.main()
