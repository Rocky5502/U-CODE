"""Run deterministic ContractPairs checks or replay saved provider receipts offline."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path

from ucode.contract_benchmark import (
    omission_effect,
    build_tasks,
    prompt_for,
    run_controls,
    panel_records,
    vote_metrics_by_split,
    uncertainty_only_rows,
    uncertainty_only_report,
    specification_ablation_predictions,
)
from ucode.contract_protocol import load_contract_protocol
from ucode.provider_registry import GATEWAY_PROVIDER_SPECS, read_jsonl
from ucode.selective_evaluation import evaluate_selective_policies

DATA = Path("data/formal_verification/contract_pairs/tasks.jsonl")
PROTOCOL = Path("configs/contract_protocol.json")
HISTORICAL_GLM_PROVIDER_IDS = (
    "openai",
    "anthropic",
    "google",
    "deepseek",
    "moonshot_kimi",
    "glm",
)
HISTORICAL_GLM_REPLICATES = 1


def write_rows(path, rows):
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, sort_keys=True, allow_nan=False) + "\n")


def _validate_single_model_per_provider(receipts):
    models = {}
    for receipt in receipts:
        previous = models.setdefault(receipt.provider_id, receipt.model_id)
        if previous != receipt.model_id:
            raise ValueError("use a single model per provider for one panel")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("dist/contract_pairs"))
    parser.add_argument(
        "--receipts", type=Path, nargs="+", help="one or more cached hosted-provider JSONL files"
    )
    parser.add_argument(
        "--expected-providers",
        nargs="+",
        choices=tuple(spec.provider_id for spec in GATEWAY_PROVIDER_SPECS) + ("glm",),
        default=None,
        help="providers whose prompt slots must be present (defaults to the gateway roster)",
    )
    parser.add_argument(
        "--expected-replicates",
        type=int,
        default=None,
        help="receipt slots required per expected prompt/provider pair",
    )
    parser.add_argument(
        "--exploratory-partial-panel",
        action="store_true",
        help="allow an incomplete cached panel and mark its outputs exploratory",
    )
    parser.add_argument(
        "--historical-glm",
        action="store_true",
        help="replay the historical six-provider roster with GLM",
    )
    args = parser.parse_args()
    gateway_provider_ids = tuple(spec.provider_id for spec in GATEWAY_PROVIDER_SPECS)
    if args.historical_glm:
        if not args.receipts:
            parser.error("--historical-glm requires --receipts")
        if args.expected_providers not in (None, list(HISTORICAL_GLM_PROVIDER_IDS)):
            parser.error("--historical-glm fixes the expected provider roster to the historical six")
        if args.expected_replicates not in (None, HISTORICAL_GLM_REPLICATES):
            parser.error("--historical-glm requires one expected receipt per prompt/provider")
        expected_provider_ids = HISTORICAL_GLM_PROVIDER_IDS
        expected_replicates = HISTORICAL_GLM_REPLICATES
    else:
        expected_provider_ids = tuple(args.expected_providers or gateway_provider_ids)
        expected_replicates = (
            1 if args.expected_replicates is None else args.expected_replicates
        )
        if "glm" in expected_provider_ids:
            parser.error("glm receipts require --historical-glm")
    if expected_replicates < 1:
        parser.error("--expected-replicates must be positive")
    if len(set(expected_provider_ids)) != len(expected_provider_ids):
        parser.error("--expected-providers must be unique")
    if args.exploratory_partial_panel and not args.receipts:
        parser.error("--exploratory-partial-panel requires --receipts")
    tasks = [json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines()]
    if tasks != build_tasks():
        parser.error("task file differs from the deterministic generator")
    panel_data = None
    if args.receipts:
        receipts = [row for path in args.receipts for row in read_jsonl(path)]
        try:
            _validate_single_model_per_provider(receipts)
            panel_data = panel_records(
                tasks,
                receipts,
                expected_provider_ids=expected_provider_ids,
                expected_replicates=expected_replicates,
                allow_partial=args.exploratory_partial_panel,
            )
        except ValueError as exc:
            parser.error(str(exc))
    out = args.output_dir
    prompts = out / "prompts"
    prompts.mkdir(parents=True, exist_ok=True)
    for task in tasks:
        if task["variant"] == "exact":
            name = task["task_id"].removesuffix("-exact")
            (prompts / f"{name}.txt").write_text(prompt_for(task), encoding="utf-8")
    summary = {
        "study_use": "engineering_diagnostic_only",
        "qualified_tasks": 0,
        "task_sha256": sha256(DATA.read_bytes()).hexdigest(),
        "cases": len(tasks),
        "families": len({t["group_id"] for t in tasks}),
        "split_cases": Counter(t["split"] for t in tasks),
    }
    if args.receipts:
        predictions, outcomes, checks, labels, votes = panel_data
        write_rows(out / "panel.checks.jsonl", checks)
        write_rows(out / "panel.labels.evaluator_only.jsonl", labels)
        write_rows(out / "panel.votes.jsonl", votes)
        summary.update(
            mode=(
                "cached_panel_exploratory_partial"
                if args.exploratory_partial_panel
                else "cached_panel"
            ),
            requests=len(receipts),
            checks=Counter(c["status"] for c in checks),
            expected_provider_ids=list(expected_provider_ids),
            expected_replicates=expected_replicates,
            grid_completeness=(
                "not_enforced_exploratory"
                if args.exploratory_partial_panel
                else "complete"
            ),
        )
        diagnostics = vote_metrics_by_split(checks, labels, votes)
        summary["unverified_selection_by_split"] = diagnostics
        summary["unverified_selection_diagnostics"] = diagnostics["test"]
        name = "panel.summary.json"
    else:
        predictions, outcomes, evidence = run_controls(tasks)
        write_rows(out / "evidence.jsonl", evidence)
        summary.update(
            mode="deterministic_controls",
            unique_checks=len(evidence),
            checks=Counter(row["receipt"]["status"] for row in evidence),
            proved_but_wrong=sum(
                p.policy_id == "verify_all" and p.release_eligible and not o.is_correct
                for p, o in zip(predictions, outcomes)
            ),
        )
        name = "summary.json"
    prefix = "panel." if args.receipts else ""
    write_rows(out / (prefix + "predictions.jsonl"), (asdict(p) for p in predictions))
    write_rows(out / (prefix + "outcomes.evaluator_only.jsonl"), (asdict(o) for o in outcomes))
    summary["omission_effect"] = omission_effect(predictions, outcomes)
    summary["observed_cases"] = len({p.task_id for p in predictions})
    summary["evaluated"] = {p.split for p in predictions} == {"train", "calibration", "test"}
    if summary["evaluated"]:
        protocol = load_contract_protocol(PROTOCOL)
        rule = protocol["calibration_and_thresholding"]
        plan = protocol["inferential_plan"]
        report = evaluate_selective_policies(
            predictions,
            outcomes,
            target_group_risk=rule["default_target_group_risk"],
            confidence=rule["confidence"],
            threshold_grid=rule["threshold_grid"],
            primary_comparator=protocol["primary_comparator"],
            registered_policy_count=len(protocol["policy_arms"]),
            minimum_correct_retention=rule["minimum_correct_retention_for_primary_comparison"],
            bootstrap_replicates=plan["bootstrap_replicates"],
            bootstrap_seed=plan["bootstrap_seed"],
        )
        ablation = uncertainty_only_rows(tasks, predictions, receipts if args.receipts else None)
        report["uncertainty_only_diagnostic"] = uncertainty_only_report(
            ablation, outcomes, protocol
        )
        ablation_predictions = specification_ablation_predictions(predictions)
        outcomes_by_id = {outcome.assignment_id: outcome for outcome in outcomes}
        ablation_outcomes = [
            replace(
                outcomes_by_id[prediction.assignment_id.removesuffix("-without-specification")],
                assignment_id=prediction.assignment_id,
                pair_id=prediction.pair_id,
            )
            for prediction in ablation_predictions
        ]
        report["specification_signal_ablation"] = evaluate_selective_policies(
            [prediction for prediction in predictions if prediction.policy_id == "verify_all"]
            + ablation_predictions,
            [outcome for outcome in outcomes if outcome.assignment_id.endswith("-verify_all")]
            + ablation_outcomes,
            target_group_risk=rule["default_target_group_risk"],
            confidence=rule["confidence"],
            threshold_grid=rule["threshold_grid"],
            primary_comparator="verify_all",
            registered_policy_count=len(protocol["policy_arms"]),
            minimum_correct_retention=rule["minimum_correct_retention_for_primary_comparison"],
            bootstrap_replicates=plan["bootstrap_replicates"],
            bootstrap_seed=plan["bootstrap_seed"],
        )
        key = "calibration_among_eligible_proofs"
        full = report["policies"]["ucode_calibrated_selective_verification"]["test"][key]
        without = report["specification_signal_ablation"]["policies"][
            "ucode_without_specification_signal"
        ]["test"][key]
        report["proof_brier_gain_from_specification"] = (
            without["brier_score"] - full["brier_score"]
            if full["brier_score"] is not None and without["brier_score"] is not None else None
        )
        report["status"] = summary["mode"] + "_diagnostic_only"
        summary["minimum_zero_error_groups"] = report["minimum_zero_error_groups"]
        (out / (prefix + "evaluation.json")).write_text(
            json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8"
        )
    (out / name).write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    main()
