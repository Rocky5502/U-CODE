"""Evaluate cached formal-verification records without model or verifier calls."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from ucode.contract_protocol import load_contract_protocol
from ucode.selective_evaluation import (
    OutcomeRecord,
    PredictionRecord,
    evaluate_selective_policies,
)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid JSON at {path}:{line_number}") from exc
            if not isinstance(value, dict):
                raise ValueError(f"each row must be a JSON object at {path}:{line_number}")
            rows.append(value)
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--predictions",
        type=Path,
        default=Path("data/formal_verification/evaluation_smoke/predictions.jsonl"),
    )
    parser.add_argument(
        "--outcomes",
        type=Path,
        default=Path("data/formal_verification/evaluation_smoke/outcomes.evaluator_only.jsonl"),
    )
    parser.add_argument(
        "--protocol",
        type=Path,
        default=Path("configs/contract_protocol.json"),
    )
    parser.add_argument(
        "--output", type=Path, default=Path("dist/contract_evaluation.json")
    )
    parser.add_argument("--target-group-risk", type=float)
    parser.add_argument("--confidence", type=float)
    parser.add_argument("--ece-bins", type=int, default=10)
    args = parser.parse_args()

    protocol = load_contract_protocol(args.protocol)
    risk_config = protocol["calibration_and_thresholding"]
    predictions = [PredictionRecord(**row) for row in _read_jsonl(args.predictions)]
    unsupported = {row.policy_id for row in predictions} - {
        "verify_all",
        "ucode_calibrated_selective_verification",
    }
    if unsupported:
        parser.error(f"evaluation adapters pending for {sorted(unsupported)}")
    result = evaluate_selective_policies(
        predictions,
        [OutcomeRecord(**row) for row in _read_jsonl(args.outcomes)],
        target_group_risk=(
            args.target_group_risk
            if args.target_group_risk is not None
            else risk_config["default_target_group_risk"]
        ),
        confidence=(args.confidence if args.confidence is not None else risk_config["confidence"]),
        ece_bins=args.ece_bins,
        threshold_grid=risk_config["threshold_grid"],
        minimum_correct_retention=risk_config["minimum_correct_retention_for_primary_comparison"],
        registered_policy_count=len(protocol["policy_arms"]),
        primary_comparator=protocol["primary_comparator"],
        bootstrap_replicates=protocol["inferential_plan"]["bootstrap_replicates"],
        bootstrap_seed=protocol["inferential_plan"]["bootstrap_seed"],
    )
    result["protocol_id"] = protocol["study_id"]
    result["prediction_input"] = str(args.predictions)
    result["outcome_input"] = str(args.outcomes)
    result[
        "warning"
    ] = "Offline evaluation only. Bundled smoke and ContractPairs controls are engineering tests. External admission is not authenticated."
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "written": str(args.output),
                "status": result["status"],
                "policy_count": len(result["policies"]),
                "warning": result["warning"],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
