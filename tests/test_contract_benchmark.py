import json
import unittest
from collections import Counter
from dataclasses import asdict, replace
from pathlib import Path

from ucode.contract_benchmark import build_tasks, run_controls, verify, replay, load_expression
from ucode.selective_evaluation import evaluate_selective_policies


class ContractBenchmarkTests(unittest.TestCase):
    def test_frozen_data_are_reproducible_and_family_disjoint(self):
        tasks = build_tasks()
        frozen = Path("data/formal_verification/contract_pairs/tasks.jsonl")
        self.assertEqual([json.loads(line) for line in frozen.read_text().splitlines()], tasks)
        self.assertEqual(len({t["task_id"] for t in tasks}), 96)
        self.assertEqual(
            Counter(t["split"] for t in tasks), {"train": 48, "calibration": 24, "test": 24}
        )
        self.assertEqual(len({(t["group_id"], t["split"]) for t in tasks}), 12)
        self.assertTrue(all("answer" not in t and "oracle" not in t for t in tasks))

    def test_sparse_contract_misses_one_point_and_replay_binds_evidence(self):
        exact, sparse = build_tasks()[:2]
        bad = ["+", ["+", ["*", 2, "x"], 1], ["max", 0, ["-", 1, ["abs", ["-", "x", 1]]]]]
        rejected = verify(exact, bad)
        self.assertEqual(rejected["counterexample"]["x"], 1)
        proof = verify(sparse, bad)
        self.assertTrue(replay(sparse, bad, proof))
        self.assertFalse(replay(exact, bad, proof))
        self.assertFalse(replay(sparse, "x", proof))
        proof["outputs"][0] += 1
        self.assertFalse(replay(sparse, bad, proof))

    def test_rejects_unrecognized_language_and_oversize_programs(self):
        for text in (
            "true",
            "1.5",
            '"import"',
            '["+",1]',
            '["exec",1,2]',
            "null",
            '["*", 200, 1]',
            '["abs",' * 50 + "1" + "]" * 50,
            " " * 5000 + "1",
        ):
            with self.subTest(text=text[:20]), self.assertRaises(ValueError):
                load_expression(text)

    def test_oracle_gap_and_comparator_semantics(self):
        predictions, outcomes, _ = run_controls(build_tasks())
        self.assertEqual(len(predictions), 576)
        self.assertEqual(len(outcomes), 576)
        self.assertTrue(all("is_correct" not in asdict(p) for p in predictions))
        for p, o in zip(predictions, outcomes):
            self.assertEqual(p.assignment_id, o.assignment_id)
        self.assertEqual(
            sum(p.release_eligible and not o.is_correct for p, o in zip(predictions, outcomes)), 96
        )
        report = evaluate_selective_policies(
            predictions,
            outcomes,
            target_group_risk=0.1,
            primary_comparator="verify_all",
            registered_policy_count=7,
        )
        policies = report["policies"]
        self.assertAlmostEqual(policies["verify_all"]["test"]["coverage"], 0.5)
        self.assertAlmostEqual(policies["verify_all"]["test"]["selective_risk"], 1 / 3)
        self.assertEqual(policies["ucode_calibrated_selective_verification"]["test"]["coverage"], 0)
        self.assertEqual(report["minimum_zero_error_groups"], 76)
        self.assertAlmostEqual(report["policy_adjusted_confidence"], 1 - 0.05 / 7)
        with self.assertRaises(ValueError):
            evaluate_selective_policies(
                predictions, outcomes, target_group_risk=0.1, registered_policy_count=1
            )
        self.assertFalse(replace(predictions[0], candidate_sha256=None).release_eligible)

    def test_saved_panel_uses_identical_prompt_for_both_contracts(self):
        from ucode.contract_benchmark import prompt_for, score_panel
        from ucode.provider_registry import ProviderResponseRecord, prompt_digest

        exact, sparse = build_tasks()[:2]
        self.assertEqual(prompt_for(exact), prompt_for(sparse))
        good = ProviderResponseRecord(
            "r1",
            "openai",
            "offline",
            prompt_digest(prompt_for(exact)),
            '["+",["*",2,"x"],1]',
            "stop",
        )
        bad = replace(good, request_id="r2", response_text="unknown", response_sha256=None)
        failed = replace(
            good,
            request_id="r3",
            status="failed",
            response_text="",
            response_sha256=None,
            finish_reason="error",
            error_category="timeout",
        )
        rows, labels, votes = score_panel(build_tasks(), [good, bad, failed])
        self.assertEqual(
            [r["status"] for r in rows],
            ["proved"] * 2 + ["parse_error"] * 2 + ["provider_error"] * 2,
        )
        self.assertEqual(
            [o["is_correct"] for o in labels], [True, True, False, False, False, False]
        )
        self.assertNotIn("is_correct", rows[0])
        self.assertEqual(votes[0]["selected_request"], "r1")
        with self.assertRaises(ValueError):
            score_panel(build_tasks(), [good, good])
        with self.assertRaises(ValueError):
            score_panel(build_tasks(), [replace(good, prompt_sha256="0" * 64)])

    def test_hosted_panel_requires_every_expected_prompt_provider_slot(self):
        from ucode.contract_benchmark import panel_records, prompt_for
        from ucode.provider_registry import (
            GATEWAY_PROVIDER_SPECS,
            ProviderResponseRecord,
            prompt_digest,
        )

        tasks = build_tasks()
        exact_tasks = [task for task in tasks if task["variant"] == "exact"]
        receipts = [
            ProviderResponseRecord(
                request_id=f"{task['task_id']}-r01-{provider.provider_id}",
                provider_id=provider.provider_id,
                model_id=f"{provider.provider_id}-fixture",
                prompt_sha256=prompt_digest(prompt_for(task)),
                response_text="",
                finish_reason="error",
                status="failed",
                error_category="fixture failure",
            )
            for task in exact_tasks
            for provider in GATEWAY_PROVIDER_SPECS
        ]

        predictions, outcomes, checks, _, _ = panel_records(tasks, receipts)
        self.assertEqual(len(receipts), 288)
        self.assertEqual(len(checks), 576)
        self.assertEqual(Counter(check["status"] for check in checks), {"provider_error": 576})
        self.assertEqual(len(predictions), 1152)
        self.assertEqual(len(outcomes), 1152)
        with self.assertRaisesRegex(ValueError, "incomplete.*prompt-provider.*grid"):
            panel_records(tasks, receipts[:-1])

        second_replicate = [
            replace(receipt, request_id=receipt.request_id.replace("-r01-", "-r02-"))
            for receipt in receipts
        ]
        repeated_predictions, _, _, _, _ = panel_records(
            tasks, receipts + second_replicate, expected_replicates=2
        )
        self.assertEqual(len(repeated_predictions), 2304)
        with self.assertRaisesRegex(ValueError, "incomplete.*prompt-provider.*grid"):
            panel_records(
                tasks,
                receipts + second_replicate[:-1],
                expected_replicates=2,
            )

    def test_runner_requires_complete_grid_or_marks_explicit_exploratory_mode(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        from scripts.run_contract_benchmark import main
        from ucode.contract_benchmark import prompt_for
        from ucode.provider_registry import ProviderResponseRecord, prompt_digest

        task = next(task for task in build_tasks() if task["variant"] == "exact")
        receipt = ProviderResponseRecord(
            request_id="one-exploratory-receipt",
            provider_id="openai",
            model_id="openai-fixture",
            prompt_sha256=prompt_digest(prompt_for(task)),
            response_text='["*",2,"x"]',
            finish_reason="stop",
        )
        with TemporaryDirectory() as directory:
            root = Path(directory)
            receipts_path = root / "partial.jsonl"
            receipts_path.write_text(json.dumps(receipt.to_json()) + "\n")
            output = root / "exploratory-output"
            args = [
                "run_contract_benchmark",
                "--receipts",
                str(receipts_path),
                "--expected-providers",
                "openai",
                "--output-dir",
                str(output),
            ]
            with patch("sys.argv", args), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit):
                    main()
            self.assertFalse(output.exists())

            with patch("sys.argv", args + ["--exploratory-partial-panel"]):
                main()
            summary = json.loads((output / "panel.summary.json").read_text())
            self.assertEqual(summary["mode"], "cached_panel_exploratory_partial")
            self.assertEqual(summary["grid_completeness"], "not_enforced_exploratory")

    def test_pinned_index_and_benchmark_checksums(self):
        from hashlib import sha256
        from scripts.check_code2inv_index import check_index, INDEX

        data = json.loads(INDEX.read_text())
        self.assertEqual(check_index(data), {})
        data["pairs"][0]["files"][1]["path"] = "wrong"
        with self.assertRaises(ValueError):
            check_index(data)
        manifest = json.loads(INDEX.with_name("benchmark_manifest.json").read_text())
        by_id = {item["benchmark_id"]: item for item in manifest["benchmarks"]}
        self.assertEqual(
            sha256(INDEX.read_bytes()).hexdigest(), by_id["code2inv"]["metadata_sha256"]
        )
        tasks = INDEX.parent / "contract_pairs/tasks.jsonl"
        self.assertEqual(
            sha256(tasks.read_bytes()).hexdigest(), by_id["contract_pairs_v1"]["source_sha256"]
        )

    def test_missing_cost_is_unknown_and_calibration_labels_do_not_leak(self):
        predictions, outcomes, _ = run_controls(build_tasks())
        idx = next(
            i
            for i, row in enumerate(predictions)
            if row.split == "test" and row.policy_id == "verify_all"
        )
        predictions[idx] = replace(predictions[idx], cost={})
        original = evaluate_selective_policies(predictions, outcomes, target_group_risk=0.1)
        report = original["policies"]["verify_all"]["test"]
        self.assertIsNone(report["cost"]["total"]["verifier_calls"])
        self.assertIsNotNone(report["calibration_among_eligible_proofs"]["brier_score"])
        changed = [
            replace(o, is_correct=not o.is_correct) if o.split == "test" else o for o in outcomes
        ]
        after = evaluate_selective_policies(predictions, changed, target_group_risk=0.1)
        for name, policy in original["policies"].items():
            self.assertEqual(policy["calibrator"], after["policies"][name]["calibrator"])
            self.assertEqual(
                policy["threshold_selection"], after["policies"][name]["threshold_selection"]
            )

    def test_schema_properties_and_uniqueness(self):
        from dataclasses import fields
        from ucode.selective_evaluation import OutcomeRecord, PredictionRecord

        for name, record in [("outcome", OutcomeRecord), ("prediction", PredictionRecord)]:
            schema = json.loads(Path(f"schemas/formal_{name}_record.schema.json").read_text())
            self.assertEqual(set(schema["properties"]), {f.name for f in fields(record)})
            self.assertEqual(len(set(schema["required"])), len(schema["required"]))

    def test_cached_records_bind_prompt_share_cost_and_count_failed_runs(self):
        from ucode.contract_benchmark import panel_records, prompt_for
        from ucode.provider_registry import ProviderResponseRecord, prompt_digest

        tasks = build_tasks()
        saved = [
            ProviderResponseRecord(
                f"r{i}",
                "openai",
                "offline",
                prompt_digest(prompt_for(t)),
                '"x"' if i else "invalid",
                "stop",
                input_tokens=11,
                output_tokens=5,
            )
            for i, t in enumerate(tasks)
            if t["variant"] == "exact"
        ]
        predictions, outcomes, _, _, _ = panel_records(tasks, saved, allow_partial=True)
        self.assertEqual(len(predictions), 192)
        self.assertEqual(len(outcomes), 192)
        self.assertEqual(
            sum(p.cost["api_calls"] for p in predictions if p.policy_id == "verify_all"), 48
        )
        self.assertEqual(
            sum(p.cost["input_tokens"] for p in predictions if p.policy_id == "verify_all"), 528
        )
        self.assertEqual(sum(p.terminal_status == "parse_error" for p in predictions), 4)
        self.assertEqual(predictions[0].provider_request_id, "r0")
        self.assertFalse(predictions[0].release_eligible)
        evaluate_selective_policies(predictions, outcomes, target_group_risk=0.1)

    def test_paired_omission_effect(self):
        from ucode.contract_benchmark import omission_effect

        predictions, outcomes, _ = run_controls(build_tasks())
        result = omission_effect(predictions, outcomes)
        self.assertEqual(result["paired_candidates"], 144)
        self.assertEqual(result["additional_wrong_proofs"], 48)
        self.assertAlmostEqual(result["mean_paired_difference"], 1 / 3)
        with self.assertRaises(ValueError):
            omission_effect(predictions[2:], outcomes[2:])

    def test_protocol_rejects_label_selection_and_invalid_settings(self):
        from ucode.contract_protocol import validate_contract_protocol

        path = Path("configs/contract_protocol.json")
        for key, value in [
            ("confidence", 1),
            ("default_target_group_risk", -0.1),
            ("test_labels_used_for_selection", True),
        ]:
            payload = json.loads(path.read_text())
            payload["calibration_and_thresholding"][key] = value
            with self.assertRaises(ValueError):
                validate_contract_protocol(payload)

    def test_vote_scores_preserve_abstentions_and_count_each_intent_once(self):
        from ucode.contract_benchmark import score_panel, prompt_for, vote_metrics
        from ucode.provider_registry import ProviderResponseRecord, prompt_digest

        tasks = build_tasks()
        receipts = [
            ProviderResponseRecord(
                rid, "openai", "offline", prompt_digest(prompt_for(tasks[task])), text, "stop"
            )
            for rid, task, text in [
                ("a", 0, '"x"'),
                ("b", 0, '["+",["*",2,"x"],1]'),
                ("c", 0, '["+",1,["+","x","x"]]'),
                ("d", 2, "invalid"),
            ]
        ]
        checks, labels, votes = score_panel(tasks, receipts)
        scored = vote_metrics(checks, labels, votes)
        self.assertEqual(scored["self_consistency"]["assigned"], 2)
        self.assertEqual(scored["self_consistency"]["selected_correct"], 1)
        self.assertEqual(scored["self_consistency"]["abstentions"], 1)
        self.assertEqual(scored["single_model_unverified"]["selected_correct"], 0)
        self.assertEqual(scored["cross_provider_vote"]["selected_correct"], 1)
        self.assertTrue(all("is_correct" not in vote for vote in votes))

    def test_vote_scores_are_separated_by_prompt_split(self):
        from ucode.contract_benchmark import prompt_for, score_panel, vote_metrics_by_split
        from ucode.provider_registry import ProviderResponseRecord, prompt_digest

        tasks = build_tasks()
        receipts = [
            ProviderResponseRecord(
                task["task_id"], "openai", "offline", prompt_digest(prompt_for(task)),
                "invalid" if task["split"] == "test" else '"x"', "stop"
            )
            for task in tasks if task["variant"] == "exact"
        ]
        checks, labels, votes = score_panel(tasks, receipts)
        reports = vote_metrics_by_split(checks, labels, votes)
        for policy in ("self_consistency", "single_model_unverified", "cross_provider_vote"):
            self.assertEqual(reports["train"][policy]["assigned"], 24)
            self.assertEqual(reports["calibration"][policy]["assigned"], 12)
            self.assertEqual(reports["test"][policy]["assigned"], 12)
            self.assertEqual(reports["test"][policy]["abstentions"], 12)
            self.assertIsNone(reports["test"][policy]["error_among_selected"])
        broken = [dict(checks[0], split="test"), *checks[1:]]
        with self.assertRaisesRegex(ValueError, "multiple splits"):
            vote_metrics_by_split(broken, labels, votes)

    def test_no_proof_ablation_ignores_verifier_output_and_test_labels(self):
        from ucode.contract_benchmark import uncertainty_only_rows, uncertainty_only_report
        from ucode.contract_protocol import load_contract_protocol

        tasks = build_tasks()
        predictions, outcomes, evidence = run_controls(tasks)
        rows = uncertainty_only_rows(tasks, predictions)
        self.assertEqual(len(rows), 288)
        self.assertTrue(
            all("terminal_status" not in row and "is_correct" not in row for row in rows)
        )
        self.assertEqual(rows[0]["risk"], rows[1]["risk"])
        changed = [
            replace(p, terminal_status="timeout", raw_risk=1 - p.raw_risk) for p in predictions
        ]
        self.assertEqual(rows, uncertainty_only_rows(tasks, changed))
        protocol = load_contract_protocol("configs/contract_protocol.json")
        result = uncertainty_only_report(rows, outcomes, protocol)
        self.assertEqual(result["test"]["assigned"], 72)
        self.assertEqual(result["test"]["selected"], 0)
        self.assertIsNone(result["test"]["error_among_selected"])
        self.assertEqual(result["policy_verifier_calls"], 0)
        changed = [
            replace(o, is_correct=not o.is_correct) if o.split == "test" else o for o in outcomes
        ]
        self.assertEqual(
            result["threshold"], uncertainty_only_report(rows, changed, protocol)["threshold"]
        )
