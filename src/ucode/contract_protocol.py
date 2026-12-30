"""Validation for the separate prospective finite-domain study protocol."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_REQUIRED_RQS = {"RQ1", "RQ2", "RQ3", "RQ4"}
_REQUIRED_PROVIDERS = {"openai", "anthropic", "google", "deepseek", "moonshot_kimi", "qwen"}
_REQUIRED_SPLITS = {"train", "calibration", "test"}


def validate_contract_protocol(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or payload.get("schema_version") != "1.0":
        raise ValueError("protocol must be an object with schema_version 1.0")
    if payload.get("status") != "prospective_no_qualified_tasks_or_results":
        raise ValueError(
            "contract protocol must preserve prospective status until evidence gates pass"
        )
    rqs = payload.get("research_questions")
    if (
        not isinstance(rqs, list)
        or {item.get("id") for item in rqs if isinstance(item, dict)} != _REQUIRED_RQS
        or len(rqs) != 4
    ):
        raise ValueError("protocol must contain exactly RQ1, RQ2, RQ3, and RQ4")
    for item in rqs:
        for field in ("question", "primary_metrics", "split"):
            if field not in item or not item[field]:
                raise ValueError(f"{item.get('id', 'RQ')} is missing {field}")
    providers = payload.get("provider_panel")
    if (
        not isinstance(providers, list)
        or {item.get("provider_id") for item in providers if isinstance(item, dict)}
        != _REQUIRED_PROVIDERS
        or len(providers) != 6
    ):
        raise ValueError("provider panel must contain exactly the six registered provider slots")
    policy_arms = payload.get("policy_arms")
    if (
        not isinstance(policy_arms, list)
        or len(policy_arms) < 3
        or len(policy_arms) != len(set(policy_arms))
    ):
        raise ValueError("policy_arms must be a nonempty unique list of at least three policies")
    if set(policy_arms) != {
        "ucode_calibrated_selective_verification", "verify_all", "single_model_unverified",
        "self_consistency", "cross_provider_vote", "uncertainty_selective_without_formal_evidence",
        "ucode_without_specification_signal",
    }:
        raise ValueError("the seven implementation-study arms must be preserved")
    if payload.get("primary_comparator") != "verify_all":
        raise ValueError("primary_comparator must name a registered policy arm")
    calibration = payload.get("calibration_and_thresholding")
    if not isinstance(calibration, dict):
        raise ValueError("calibration_and_thresholding is required")
    for key in ("confidence", "default_target_group_risk"):
        value = calibration.get(key)
        if type(value) not in (int, float) or not 0 < value < 1:
            raise ValueError(f"{key} must be strictly between zero and one")
    if calibration.get("risk_bound_method") != "exact_binomial_bonferroni":
        raise ValueError("the protocol must register the exact binomial risk bound")
    risk_scope = calibration.get("risk_guarantee_scope")
    if not isinstance(risk_scope, dict):
        raise ValueError("risk_guarantee_scope must distinguish releases from diagnostics")
    if set(risk_scope.get("eligible_selective_arms", [])) != {
        "ucode_calibrated_selective_verification",
        "ucode_without_specification_signal",
    }:
        raise ValueError("only the two registered proof-gated selective arms receive a risk claim")
    if risk_scope.get("unthresholded_comparator") != "verify_all":
        raise ValueError("verify_all must remain an unthresholded comparator")
    if set(risk_scope.get("diagnostic_only_arms", [])) != {
        "single_model_unverified",
        "self_consistency",
        "cross_provider_vote",
        "uncertainty_selective_without_formal_evidence",
    }:
        raise ValueError("unverified selection rules must remain separate diagnostics")
    if risk_scope.get("diagnostic_risk_claim") is not False:
        raise ValueError("unverified diagnostic arms cannot receive proof-backed risk claims")
    if risk_scope.get("familywise_slots") != 7:
        raise ValueError("familywise correction must preserve seven conservative policy slots")
    retention = calibration.get("minimum_correct_retention_for_primary_comparison")
    if type(retention) not in (int, float) or not 0 <= retention <= 1:
        raise ValueError("minimum correct retention must be a probability")
    if calibration.get("test_labels_used_for_selection") is not False:
        raise ValueError("test labels may not be used for selection")
    grid = calibration.get("threshold_grid")
    if (
        not isinstance(grid, list)
        or not grid
        or any(type(value) not in (int, float) or not 0 <= value <= 1 for value in grid)
    ):
        raise ValueError("threshold_grid must be a nonempty list of probabilities")
    if len(grid) != len(set(grid)) or any(
        grid[index] >= grid[index + 1] for index in range(len(grid) - 1)
    ):
        raise ValueError("threshold_grid must be unique and strictly increasing")
    if calibration.get("threshold_grid_status") != "fixed_before_calibration_labels_are_accessed":
        raise ValueError("threshold grid must be frozen before calibration labels are accessed")
    split_policy = payload.get("split_policy")
    if (
        not isinstance(split_policy, dict)
        or set(split_policy.get("required_splits", [])) != _REQUIRED_SPLITS
    ):
        raise ValueError("protocol must require disjoint train, calibration, and test splits")
    if split_policy.get("group_overlap_allowed") is not False:
        raise ValueError("lineage groups must not overlap across splits")
    if not all(split_policy.get(k) for k in ("sampling_frame", "group_exposure", "benchmark_weights")):
        raise ValueError("sampling frame and exposure must be specified")
    if split_policy.get("assignments_per_lineage") != {
        "intents": 1, "providers": 6, "draws_per_provider": 3, "variants_per_draw": 2,
        "maximum_per_policy": 36,
    }:
        raise ValueError("lineage exposure must match the prospective design")
    if split_policy.get("test_oracle_hidden_from_policies") is not True:
        raise ValueError("test oracle must be hidden")
    if payload.get("inferential_plan", {}).get("paired_endpoint") != (
        "wrong_releases_prevented_at_minimum_correct_retention"
    ):
        raise ValueError("incorrect primary endpoint")
    diagnostics = payload.get("diagnostics")
    if not isinstance(diagnostics, dict):
        raise ValueError("protocol diagnostics are required")
    floor = diagnostics.get("witness_audit_exploration_floor")
    if type(floor) not in (int, float) or not 0 <= floor <= 1:
        raise ValueError("witness audit exploration floor must be a probability")
    if floor != 0.5:
        raise ValueError("witness audit exploration floor must be frozen at 0.5")
    if diagnostics.get("witness_audit_query_budget") != 1:
        raise ValueError("witness audit query budget must be one")
    admission = payload.get("admission")
    if not isinstance(admission, dict):
        raise ValueError("protocol admission status is required")
    if type(admission.get("qualified_tasks")) is not int or admission["qualified_tasks"] != 0:
        raise ValueError("prospective source protocol requires zero qualified tasks")
    if admission.get("results_measured") is not False:
        raise ValueError("source protocol cannot claim results without an admitted study")
    return payload


def load_contract_protocol(path: str | Path) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as handle:
        return validate_contract_protocol(json.load(handle))
