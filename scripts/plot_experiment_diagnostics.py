#!/usr/bin/env python3
"""Validate aggregate experiment reports and render source-free review figures.

This command is offline. It reads no receipts, source programs, or environment
credentials. Output directories must be new and inside runs/experiment-figures.
"""
from __future__ import annotations

import argparse
from collections import Counter
from fractions import Fraction
import hashlib
import importlib.metadata
import json
import math
from pathlib import Path
import platform
import re
import shutil
import sys
import tempfile
import zlib


ROOT = Path(__file__).resolve().parents[1]
OUTPUT_ROOT = ROOT / "runs/experiment-figures"
COMPOSED_DEFAULT = ROOT / "runs/composed-replications/interim-rep01-rep02-exact-ranking-analysis.json"
SOLVER_DEFAULT = ROOT / "runs/dafnybench/solver-sensitivity-summary.json"
OUTPUT_DEFAULT = OUTPUT_ROOT / "diagnostics-2026-12-27-final"
MAX_INPUT_BYTES = 8 * 1024 * 1024
COMPOSED_EXPERIMENT = "composed_prompt_replication_query_replay_v1"
SOLVER_EXPERIMENT = "dafnybench_solver_status_sensitivity"
SOURCE_COMMIT = "0cd28feed9cd0179b07fdb9d002f8c39063658e4"
SOURCE_ARCHIVE = "17116d35946f518df05a3b531448a9eaf8275f4a80db829143f67b0e1974cf90"
BUNDLED_SOURCE_DIGEST = "a6b7a48465a4ba814a60b84f23a07f228c949ac510a4914004b96cb9ebe47261"
STATUSES = (
    "VERIFIED", "VERIFICATION_FAILED", "SOURCE_ERROR", "NO_OBLIGATIONS",
    "TIMEOUT", "INCONCLUSIVE", "WARNING_AS_ERROR", "SOURCE_CHANGED",
    "TOOL_ERROR", "UNCLASSIFIED",
)
VARIANTS = ("ground_truth", "hints_removed")
PARTITION = (
    "exact", "sparse_only", "neither", "syntax_failure", "service_failure",
    "evaluation_failure", "receipt_failure", "interrupted", "missing",
)
ACCOUNTING = ("planned", "recorded", "completed_responses", "sparse_passing", "sparse_rejected")
TOKEN_COUNTS = (
    "input_tokens_reported_receipts", "input_tokens_total",
    "output_tokens_reported_receipts", "output_tokens_total",
)
# Fixed analysis order, independent of observed rates.
POLICIES = (
    ("uniform_random", "Uniform random"),
    ("max_gini_disagreement", "Maximum Gini disagreement"),
    ("frequency_weighted_disagreement", "Frequency-weighted disagreement"),
    ("greedy_pair_coverage", "Greedy pair coverage"),
    ("fixed_smallest_free_input", "Fixed smallest free input"),
    ("guarded_frontier_lambda_0_5", "Guarded frontier (lambda = 0.5)"),
)
STATUS_LABELS = (
    "Verified", "Verification failed", "Source error", "Zero reported verified count",
    "Timeout", "Inconclusive", "Warning as error", "Source changed",
    "Tool error", "Unclassified",
)


class ValidationError(ValueError):
    """An aggregate input failed a source-free consistency check."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def obj(value, label: str) -> dict:
    require(isinstance(value, dict), f"{label} must be an object")
    return value


def integer(value, label: str, *, minimum: int = 0) -> int:
    require(type(value) is int and minimum <= value <= 10**12,
            f"{label} must be a bounded integer")
    return value


def exact_keys(value, keys, label: str) -> dict:
    value = obj(value, label)
    require(set(value) == set(keys), f"{label} fields do not match the schema")
    return value


def digest(value, label: str) -> str:
    require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None,
            f"{label} must be a SHA-256 digest")
    return value


def rational(value, label: str, *, maximum: int | Fraction = 1) -> Fraction:
    value = exact_keys(value, ("numerator", "denominator"), label)
    numerator = integer(value["numerator"], label)
    denominator = integer(value["denominator"], label, minimum=1)
    result = Fraction(numerator, denominator)
    require(result <= maximum, f"{label} is outside its valid range")
    return result


def partition(value) -> dict:
    value = obj(value, "assigned-slot counts")
    require(set(value) <= {*PARTITION, *ACCOUNTING, *TOKEN_COUNTS},
            "assigned-slot counts contain an unsupported category")
    require({"planned", "recorded", "completed_responses"} <= set(value),
            "assigned-slot accounting is incomplete")
    counts = {key: integer(value.get(key, 0), "assigned-slot count")
              for key in (*PARTITION, *ACCOUNTING, *TOKEN_COUNTS)}
    require(counts["planned"] > 0, "assigned-slot denominator must be positive")
    require(sum(counts[key] for key in PARTITION) == counts["planned"],
            "assigned-slot partition is not disjoint and exhaustive")
    require(counts["exact"] + counts["sparse_only"] == counts["sparse_passing"],
            "sparse-passing count contradicts the disjoint partition")
    require(counts["neither"] == counts["sparse_rejected"],
            "sparse-rejected count contradicts the disjoint partition")
    require(counts["completed_responses"] == sum(counts[key] for key in
            ("exact", "sparse_only", "neither", "syntax_failure", "evaluation_failure")),
            "completed-response accounting is inconsistent")
    require(counts["recorded"] == counts["completed_responses"] + counts["service_failure"],
            "recorded-response accounting is inconsistent")
    require(counts["planned"] - counts["recorded"] == sum(counts[key] for key in
            ("missing", "interrupted", "receipt_failure")),
            "assigned-slot missingness is inconsistent")
    for kind in ("input", "output"):
        receipts, total = f"{kind}_tokens_reported_receipts", f"{kind}_tokens_total"
        require((receipts in value) == (total in value), "token accounting is incomplete")
        require(counts[receipts] <= counts["recorded"], "token receipt count is inconsistent")
        require(counts[receipts] > 0 or counts[total] == 0, "token totals lack receipts")
    return counts


def validate_composed(report) -> dict:
    """Return only whitelisted aggregates from the pinned two-draw report."""
    report = obj(report, "composed report")
    require(report.get("experiment") == COMPOSED_EXPERIMENT,
            "unsupported composed-report schema")
    require(report.get("interim") is True and report.get("replicates") == [1, 2]
            and all(type(item) is int for item in report["replicates"]),
            "the first-party figure requires interim draws 1 and 2")
    require(integer(report.get("task_parameter_cases"), "task cases") == 24
            and integer(report.get("task_families"), "task families") == 12
            and integer(report.get("planned_slots"), "assigned slots") == 480,
            "unexpected first-party design or denominator")
    plans = exact_keys(report.get("plan_sha256_by_replicate"), ("1", "2"), "draw digests")
    for value in plans.values():
        digest(value, "draw plan digest")
    overall = partition(report.get("overall"))
    require(overall["planned"] == 480, "overall assigned-slot denominator is inconsistent")
    draws = exact_keys(report.get("by_replicate"), ("1", "2"), "draw counts")
    draws = [partition(draws[key]) for key in ("1", "2")]
    conditions = exact_keys(report.get("by_condition"), ("examples", "prose"), "condition counts")
    conditions = {key: partition(value) for key, value in conditions.items()}
    for grouping in (draws, list(conditions.values())):
        require(all(row["planned"] == 240 for row in grouping),
                "draw or condition assigned-slot denominator is inconsistent")
        require(all(sum(row[key] for row in grouping) == overall[key] for key in overall),
                "aggregate counts disagree across disjoint partitions")
    replay = exact_keys(report.get("examples_condition_one_query_replay"),
                        ("counts", "baselines"), "conditional replay")
    count_keys = ("committees", "eligible_responses", "empty_committees", "unanimous_committees",
                  "wrong_behaviors", "wrong_committees", "wrong_responses")
    counts = exact_keys(replay["counts"], count_keys, "conditional denominators")
    counts = {key: integer(value, "conditional count") for key, value in counts.items()}
    require((counts["committees"], counts["wrong_responses"], counts["wrong_behaviors"])
            == (24, 125, 38), "unexpected conditional detection denominators")
    require(counts["eligible_responses"] == conditions["examples"]["sparse_passing"]
            and counts["wrong_responses"] == conditions["examples"]["sparse_only"],
            "conditional eligibility disagrees with examples-condition accounting")
    nonempty = counts["committees"] - counts["empty_committees"]
    require(0 < counts["wrong_committees"] <= nonempty == 24
            and counts["unanimous_committees"] <= nonempty
            and counts["wrong_committees"] <= counts["wrong_behaviors"] <= counts["wrong_responses"]
            <= counts["eligible_responses"] <= 10 * nonempty,
            "conditional committee counts are inconsistent")
    baselines = exact_keys(replay["baselines"], (key for key, _ in POLICIES), "six policies")
    policies = []
    metric_keys = ("query_spend", "expected_wrong_response_detections", "response_detection_rate",
                   "expected_wrong_behavior_detections", "behavior_detection_rate",
                   "mean_committee_minimum_wrong_detection_probability")
    for key, label in POLICIES:
        row = exact_keys(baselines[key], metric_keys, "policy metrics")
        require(integer(row["query_spend"], "query spend") == 24,
                "each policy must spend 24 queries")
        clean = {"policy": key, "label": label, "query_spend": 24}
        minimum = rational(row["mean_committee_minimum_wrong_detection_probability"],
                           "committee minimum probability")
        for kind, denominator in (("response", 125), ("behavior", 38)):
            expected = rational(row[f"expected_wrong_{kind}_detections"],
                                "expected detections", maximum=denominator)
            rate = rational(row[f"{kind}_detection_rate"], "detection rate")
            require(rate == expected / denominator,
                    "rational detection rate disagrees with expected count and denominator")
            clean[f"{kind}_expected"] = expected
            clean[f"{kind}_rate"] = rate
        require(clean["response_expected"] >= clean["behavior_expected"],
                "response detections cannot be fewer than behavior detections")
        require(clean["response_expected"] - clean["behavior_expected"]
                <= counts["wrong_responses"] - counts["wrong_behaviors"],
                "response detections contradict behavior multiplicities")
        minimum_sum = minimum * counts["wrong_committees"]
        require(minimum_sum <= clean["behavior_expected"]
                <= counts["wrong_behaviors"] - counts["wrong_committees"] + minimum_sum,
                "committee minimum probability contradicts behavior detections")
        clean["mean_committee_minimum_probability"] = minimum
        policies.append(clean)
    return {"draws": draws, "overall": overall, "conditional_counts": counts, "policies": policies}


def validate_source(value) -> None:
    source = obj(value, "benchmark source")
    require(type(source.get("panel_manifest_version")) is int
            and source["panel_manifest_version"] == 2,
            "corrected filename pairing requires manifest version 2")
    require(source.get("repository") == "sun-wendy/DafnyBench"
            and source.get("commit") == SOURCE_COMMIT
            and source.get("archive_sha256") == SOURCE_ARCHIVE,
            "benchmark source does not match the pinned release")
    digest(source.get("panel_manifest_sha256"), "panel manifest digest")


def status_counts(value, tasks: int) -> dict:
    value = exact_keys(value, STATUSES, "file statuses")
    counts = {key: integer(value[key], "file-status count") for key in STATUSES}
    require(sum(counts.values()) == tasks, "file-status counts do not match their denominator")
    require(counts["SOURCE_CHANGED"] == 0, "source-changed runs cannot be plotted")
    return counts


def outcomes(value, tasks: int) -> dict:
    value = exact_keys(value, (*VARIANTS, "upstream_label_concordant",
                              "upstream_label_comparison_denominator"), "outcome counts")
    counts = {variant: status_counts(value[variant], tasks) for variant in VARIANTS}
    comparison = integer(value["upstream_label_comparison_denominator"], "label denominator")
    concordant = integer(value["upstream_label_concordant"], "label concordance")
    require(comparison == counts["hints_removed"]["VERIFIED"]
            + counts["hints_removed"]["VERIFICATION_FAILED"]
            and concordant == counts["hints_removed"]["VERIFICATION_FAILED"],
            "conditional label accounting is inconsistent")
    return counts


def version(value, label: str, *, solver: bool = False) -> str:
    pattern = (r"(?:Z3 version )?(\d+\.\d+\.\d+)(?:[+.-][0-9A-Za-z.-]+)?(?: - (?:32|64) bit)?"
               if solver else r"(?:Dafny(?: version)? )?(\d+\.\d+\.\d+)(?:[+.-][0-9A-Za-z.-]+)?")
    require(isinstance(value, str) and len(value) <= 128, f"invalid {label} version")
    match = re.fullmatch(pattern, value)
    require(match is not None, f"invalid {label} version")
    return match.group(1)


def execution(value) -> None:
    value = obj(value, "execution context")
    require(type(value.get("model_api_calls")) is int and value["model_api_calls"] == 0
            and value.get("shell") is False and value.get("source_text_or_output_stored") is False,
            "compatibility data must have source-free, model-free execution")
    require(integer(value.get("cores_per_verifier"), "verifier cores", minimum=1) == 1,
            "unsupported verifier execution configuration")
    integer(value.get("workers"), "worker count", minimum=1)
    timeout = value.get("timeout_seconds_per_file")
    require(type(timeout) in (int, float) and math.isfinite(timeout) and 0 < timeout <= 86400,
            "invalid file timeout")


def validate_solver(report) -> dict:
    """Check both variants and transition margins, then retain original files only."""
    report = obj(report, "solver comparison")
    require(type(report.get("comparison_schema_version")) is int
            and report["comparison_schema_version"] == 1
            and report.get("experiment") == SOLVER_EXPERIMENT,
            "unsupported solver-comparison schema")
    validate_source(report.get("source"))
    panel = obj(report.get("panel"), "selected panel")
    require(panel.get("selection_scope") == "selected_panel_only"
            and integer(panel.get("selected_tasks"), "selected tasks") == 60
            and integer(panel.get("eligible_source_tasks"), "eligible tasks") == 574
            and integer(panel.get("provisional_groups"), "selected groups") == 60,
            "compatibility figure requires the corrected 60-task selected panel")
    require(obj(report.get("interpretation"), "comparison scope").get("scope")
            == "selected_panel_only", "inconsistent compatibility scope")
    denominators = exact_keys(report.get("denominators"), ("tasks", "files"), "paired denominators")
    require(integer(denominators["tasks"], "paired tasks") == 60
            and integer(denominators["files"], "paired files") == 120,
            "inconsistent paired compatibility denominators")
    require(report.get("same_non_solver_configuration") is True,
            "solver comparison requires matched non-solver configuration")
    require(type(report.get("solver_executable_changed")) is bool,
            "missing solver executable comparison")
    execution(report.get("common_execution"))
    runs = exact_keys(report.get("runs"), ("left", "right"), "solver runs")
    counts, versions = {}, {}
    for side in ("left", "right"):
        row = obj(runs[side], "solver run")
        digest(row.get("result_sha256"), "run digest")
        digest(row.get("solver_executable_sha256"), "solver digest")
        versions[side] = {"dafny": version(row.get("dafny"), "Dafny"),
                          "z3": version(row.get("z3"), "Z3", solver=True)}
        counts[side] = outcomes(row.get("outcome_counts"), 60)
    require(runs["left"]["dafny"] == runs["right"]["dafny"], "Dafny configurations differ")
    require(report["solver_executable_changed"] is
            (runs["left"]["solver_executable_sha256"] != runs["right"]["solver_executable_sha256"]),
            "solver executable comparison contradicts its digests")
    transitions = exact_keys(report.get("status_transitions"), VARIANTS, "solver transitions")
    changed = Counter()
    changed_total = 0
    for variant in VARIANTS:
        rows = transitions[variant]
        require(isinstance(rows, list) and 0 < len(rows) <= len(STATUSES)**2,
                "invalid solver transition table")
        margins = {side: Counter() for side in ("left", "right")}
        seen = set()
        for row in rows:
            row = exact_keys(row, ("left_status", "right_status", "files"), "solver transition")
            left, right = row["left_status"], row["right_status"]
            require(isinstance(left, str) and isinstance(right, str)
                    and left in STATUSES and right in STATUSES, "unknown solver transition status")
            require((left, right) not in seen, "duplicate solver transition")
            seen.add((left, right))
            count = integer(row["files"], "transition count", minimum=1)
            margins["left"][left] += count
            margins["right"][right] += count
            if left != right:
                changed[(variant, left, right)] += count
                changed_total += count
        require(all(all(margins[side][status] == counts[side][variant][status]
                        for status in STATUSES) for side in margins),
                "solver transition margins contradict file-status counts")
    changes = report.get("changed_files")
    require(isinstance(changes, list) and len(changes) == changed_total,
            "changed-file accounting is incomplete")
    observed, unique, tasks = Counter(), set(), set()
    for row in changes:
        row = exact_keys(row, ("task_id", "variant", "left_status", "right_status"), "changed file")
        # Opaque identifiers are used only to validate uniqueness and are never exported.
        task = row["task_id"]
        require(isinstance(task, str) and 0 < len(task) <= 256, "invalid changed-file identity")
        variant, left, right = row["variant"], row["left_status"], row["right_status"]
        require(isinstance(variant, str) and variant in VARIANTS
                and isinstance(left, str) and left in STATUSES
                and isinstance(right, str) and right in STATUSES and left != right,
                "invalid changed-file status")
        require((task, variant) not in unique, "duplicate changed-file identity")
        unique.add((task, variant))
        tasks.add(task)
        observed[(variant, left, right)] += 1
    require(observed == changed, "changed-file records contradict solver transitions")
    overall = exact_keys(report.get("overall"),
                         ("same_status_files", "changed_status_files", "tasks_with_any_status_change"),
                         "solver totals")
    require(integer(overall["changed_status_files"], "changed files") == changed_total
            and integer(overall["same_status_files"], "unchanged files") == 120 - changed_total
            and integer(overall["tasks_with_any_status_change"], "changed tasks") == len(tasks) <= 60,
            "solver change totals are inconsistent")
    return {"tasks": 60, "paired_files_per_run": 120, "versions": versions,
            "original_counts": {side: counts[side]["ground_truth"] for side in counts},
            "original_changed_files": sum(count for (variant, _, _), count in changed.items()
                                          if variant == "ground_truth")}


def validate_census(report) -> dict:
    """Accept a completed schema-1, schema-2-input compatibility census only."""
    report = obj(report, "census summary")
    require(type(report.get("summary_schema_version")) is int
            and report["summary_schema_version"] == 1
            and type(report.get("input_result_schema_version")) is int
            and report["input_result_schema_version"] == 2
            and report.get("benchmark_id") == "dafnybench_hint_completion_preflight",
            "unsupported census summary schema")
    validate_source(report.get("source"))
    digest(report.get("preflight_result_sha256"), "census result digest")
    panel = obj(report.get("panel"), "census panel")
    coverage = exact_keys(report.get("population_coverage"),
                          ("eligible_source_tasks", "included_tasks", "excluded_eligible_tasks",
                           "all_eligible_tasks_included"), "census coverage")
    require(panel.get("selection_scope") == "eligible_census"
            and obj(report.get("interpretation"), "census scope").get("scope") == "eligible_census"
            and integer(panel.get("selected_tasks"), "census tasks") == 574
            and integer(panel.get("eligible_source_tasks"), "census eligible tasks") == 574,
            "census summary must cover all 574 eligible tasks")
    require(integer(coverage["eligible_source_tasks"], "census population") == 574
            and integer(coverage["included_tasks"], "included census tasks") == 574
            and integer(coverage["excluded_eligible_tasks"], "excluded census tasks") == 0
            and coverage["all_eligible_tasks_included"] is True,
            "incomplete census coverage")
    pairing = obj(report.get("pairing_validation"), "census pairing")
    require(pairing.get("normalized_filenames_match") is True
            and integer(pairing.get("tasks_with_ground_truth_task_id"), "paired census tasks") == 574
            and integer(pairing.get("tasks_with_distinct_ground_truth_task_id"), "cross-ID pairs") <= 574
            and integer(pairing.get("bundled_source_pairs_checked"), "audited pairs") == 782,
            "census pairing validation is incomplete")
    require(digest(pairing.get("bundled_source_records_sha256"), "bundled source digest")
            == BUNDLED_SOURCE_DIGEST, "census pairing does not bind the pinned source records")
    execution(report.get("execution"))
    counts = outcomes(report.get("outcome_counts"), 574)
    denominators = exact_keys(report.get("denominators"),
                              ("panel_tasks", "paired_files", "eligible_upstream_labeled_nonverifying",
                               "upstream_label_comparison_tasks"), "census denominators")
    require(integer(denominators["panel_tasks"], "census tasks") == 574
            and integer(denominators["paired_files"], "census files") == 1148
            and integer(denominators["eligible_upstream_labeled_nonverifying"], "eligible census tasks") == 574
            and integer(denominators["upstream_label_comparison_tasks"], "census label denominator")
            == report["outcome_counts"]["upstream_label_comparison_denominator"],
            "inconsistent census denominators")
    rows = report.get("pair_transition_counts")
    require(isinstance(rows, list) and 0 < len(rows) <= len(STATUSES)**2,
            "missing census pair transitions")
    margins, seen = {key: Counter() for key in VARIANTS}, set()
    for row in rows:
        row = exact_keys(row, ("ground_truth_status", "hints_removed_status", "tasks"), "census transition")
        pair = (row["ground_truth_status"], row["hints_removed_status"])
        require(all(isinstance(item, str) and item in STATUSES for item in pair),
                "unknown census transition status")
        require(pair not in seen, "duplicate census transition")
        seen.add(pair)
        count = integer(row["tasks"], "census transition count", minimum=1)
        for variant, status in zip(VARIANTS, pair):
            margins[variant][status] += count
    require(all(all(margins[variant][status] == counts[variant][status] for status in STATUSES)
                for variant in VARIANTS), "census transition margins contradict status counts")
    tools = obj(report.get("toolchain"), "census toolchain")
    return {"tasks": 574, "paired_files": 1148, "counts": counts,
            "versions": {"dafny": version(tools.get("dafny"), "Dafny"),
                         "z3": version(tools.get("z3"), "Z3", solver=True)}}


def load_report(path: Path) -> tuple[dict, dict]:
    """Reject duplicate JSON keys and non-finite constants without echoing input."""
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "input JSON contains duplicate keys")
            result[key] = value
        return result

    def constant(_):
        raise ValidationError("input JSON contains a non-finite constant")

    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_INPUT_BYTES + 1)
        require(0 < len(raw) <= MAX_INPUT_BYTES, "input size is outside the supported bound")
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant)
    except ValidationError:
        raise
    except (OSError, UnicodeError, ValueError, RecursionError):
        raise ValidationError("input could not be read as bounded UTF-8 JSON") from None
    return obj(result, "input report"), {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}


def jsonable(value):
    if isinstance(value, Fraction):
        return {"numerator": value.numerator, "denominator": value.denominator}
    if isinstance(value, dict):
        return {key: jsonable(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [jsonable(item) for item in value]
    return value


def plotting():
    try:
        import matplotlib
        matplotlib.use("Agg", force=True)
        import matplotlib.pyplot as plt
        from matplotlib import font_manager, ft2font
        import numpy
        import PIL
    except ImportError:
        raise ValidationError("rendering requires locally installed matplotlib, NumPy, and Pillow") from None
    chosen = None
    # Matplotlib ships DejaVu Sans even on minimal Linux installations.
    for family in ("Arial", "Helvetica", "DejaVu Sans"):
        try:
            chosen = (family, Path(font_manager.findfont(family, fallback_to_default=False)))
            break
        except ValueError:
            pass
    require(chosen is not None, "rendering requires Arial, Helvetica or DejaVu Sans")
    family, font_path = chosen
    versions = {"python": platform.python_version(), "matplotlib": matplotlib.__version__,
                "numpy": numpy.__version__, "pillow": PIL.__version__,
                "freetype": ft2font.__freetype_version__, "zlib": zlib.ZLIB_VERSION,
                "backend": matplotlib.get_backend(), "font_family": family,
                "font_sha256": hashlib.sha256(font_path.read_bytes()).hexdigest(),
                "operating_system": platform.system(), "architecture": platform.machine()}
    for package in ("fonttools", "contourpy", "kiwisolver", "cycler", "pyparsing"):
        versions[package] = importlib.metadata.version(package)
    style = {"font.family": family, "font.size": 10, "axes.titlesize": 11,
             "axes.labelsize": 10, "xtick.labelsize": 10, "ytick.labelsize": 10,
             "legend.fontsize": 9.5, "text.color": "black", "axes.labelcolor": "black",
             "axes.edgecolor": "black", "axes.linewidth": 0.7, "axes.spines.top": False,
             "axes.spines.right": False, "svg.fonttype": "none", "pdf.fonttype": 42,
             "ps.fonttype": 42, "svg.hashsalt": "ucode-experiment-diagnostics-v1",
             "pdf.compression": 9, "figure.facecolor": "white", "savefig.facecolor": "white"}
    return matplotlib, plt, style, versions


def clean_axis(axis) -> None:
    axis.grid(axis="x", color="#d5d5d5", linewidth=0.6, linestyle=(0, (3, 3)))
    axis.set_axisbelow(True)
    axis.tick_params(axis="y", length=0, pad=7)


def assigned_figure(plt, data):
    figure, axis = plt.subplots(figsize=(7.4, 3.5))
    figure.subplots_adjust(left=0.13, right=0.98, top=0.78, bottom=0.37)
    figure.text(0.02, 0.96, "Interim first-party assigned-slot accounting", fontsize=12, va="top")
    figure.text(0.02, 0.87, "Two draws | 24 task-parameter cases | 240 assigned slots per draw", fontsize=10)
    labels = ("Exact under finite DSL", "Sparse only", "Neither", "Syntax failure", "Service failure",
              "Evaluation failure", "Receipt failure", "Interrupted", "Missing")
    colors = ("#0072B2", "#E69F00", "#FFFFFF", "#CC79A7", "#B8B8B8",
              "#56B4E9", "#F0E442", "#999999", "#FFFFFF")
    hatches = ("", "", "///", "", "", "//", "xx", "..", "xx")
    left = [0, 0]
    for key, label, color, hatch in zip(PARTITION, labels, colors, hatches):
        widths = [draw[key] for draw in data["draws"]]
        if not any(widths):
            continue
        axis.barh([1, 0], widths, left=left, height=0.54, color=color, edgecolor="black",
                  linewidth=0.55, hatch=hatch, label=label)
        for index, width in enumerate(widths):
            if width:
                axis.text(left[index] + width / 2, 1 - index, str(width), ha="center", va="center",
                          fontsize=10 if width >= 5 else 8,
                          color="white" if key == "exact" else "black",
                          bbox={"facecolor": "white", "edgecolor": "none", "pad": 0.15} if hatch else None)
            left[index] += width
    axis.set_yticks([1, 0], ["Draw 1\nn = 240", "Draw 2\nn = 240"])
    axis.set_ylim(-0.55, 1.55)
    axis.set_xlim(0, 240)
    axis.set_xticks([0, 60, 120, 180, 240])
    axis.set_xlabel("Assigned slots (count)", labelpad=7)
    clean_axis(axis)
    axis.legend(loc="upper left", bbox_to_anchor=(-0.10, -0.48), ncol=3, frameon=False,
                borderaxespad=0, handlelength=1.3, columnspacing=1.1)
    zeros = [label.lower() for key, label in zip(PARTITION, labels) if data["overall"][key] == 0]
    if zeros:
        figure.text(0.02, 0.025, "Zero assigned slots for " + ", ".join(zeros) + ".", fontsize=9)
    return figure


def detection_figure(plt, data):
    figure, axes = plt.subplots(1, 2, figsize=(9.0, 4.5), sharey=True)
    figure.subplots_adjust(left=0.35, right=0.98, top=0.72, bottom=0.17, wspace=0.20)
    figure.text(0.02, 0.97, "Interim first-party exact conditional query detection", fontsize=12, va="top")
    figure.text(0.02, 0.88, "Examples-condition sparse-passing committees | 24 queries per policy", fontsize=10)
    rows = data["policies"]
    y = list(range(len(rows)))
    for axis, kind, denominator, color, marker in zip(
            axes, ("response", "behavior"), (125, 38), ("#0072B2", "#D55E00"), ("o", "s")):
        values = [float(row[f"{kind}_rate"] * 100) for row in rows]
        axis.scatter(values, y, c=color, marker=marker, s=40, linewidths=0.5, edgecolors="black", zorder=3)
        for value, position in zip(values, y):
            axis.annotate(f"{value:.1f}%", (value, position), xytext=(7, 0),
                          textcoords="offset points", va="center", fontsize=10)
        axis.set_xlim(0, 100)
        axis.set_xticks([0, 25, 50, 75, 100])
        axis.set_xlabel("Expected detected (%)", labelpad=7)
        axis.set_title(f"Wrong {kind}s\nn = {denominator}", pad=12)
        clean_axis(axis)
        axis.spines["left"].set_visible(False)
    axes[0].set_yticks(y, [row["label"] for row in rows])
    axes[0].set_ylim(len(rows) - 0.5, -0.5)
    figure.text(0.02, 0.035, "Behaviors are distinct within each task committee. Exact expectations over recorded finite inputs.",
                fontsize=9)
    return figure


def compatibility_figure(plt, data, *, census=False):
    figure, axis = plt.subplots(figsize=(8.0, 5.0))
    figure.subplots_adjust(left=0.34, right=0.97, top=0.74, bottom=0.20)
    if census:
        title = "DafnyBench eligible-census toolchain compatibility"
        subtitle = f"574 tasks | 574 files per variant | Dafny {data['versions']['dafny']} | Z3 {data['versions']['z3']}"
        columns = [data["counts"][variant] for variant in VARIANTS]
        legend = ["Original (ground-truth) files", "Hints-removed files"]
        maximum, ticks = 600, [0, 150, 300, 450, 600]
        scope = "All 574 eligible tasks under the recorded toolchain. LLM effectiveness is outside this scope."
        display = [index for index, key in enumerate(STATUSES)
                   if any(column[key] for column in columns)]
    else:
        title = "DafnyBench selected-panel toolchain compatibility"
        subtitle = f"Corrected filename pairing | 60 tasks | Original files only | Dafny {data['versions']['left']['dafny']}"
        columns = [data["original_counts"][side] for side in ("left", "right")]
        legend = [f"Left run, Z3 {data['versions']['left']['z3']}",
                  f"Right run, Z3 {data['versions']['right']['z3']}"]
        maximum, ticks = 60, [0, 15, 30, 45, 60]
        scope = "60 original files per run. LLM effectiveness is outside this scope."
        display = [index for index, key in enumerate(STATUSES)
                   if any(column[key] for column in columns)]
    figure.text(0.02, 0.97, title, fontsize=12, va="top")
    figure.text(0.02, 0.88, subtitle, fontsize=10)
    for column, color, offset, label, hatch in zip(
            columns, ("#0072B2", "#E69F00"), (-0.18, 0.18), legend, ("", "///")):
        values = [column[STATUSES[index]] for index in display]
        positions = [position + offset for position in range(len(display))]
        axis.barh(positions, values, height=0.31, color=color, edgecolor="black", linewidth=0.55,
                  label=label, hatch=hatch)
        for value, position in zip(values, positions):
            axis.annotate(str(value), (value, position), xytext=(4, 0), textcoords="offset points",
                          va="center", fontsize=10)
    axis.set_yticks(range(len(display)), [STATUS_LABELS[index] for index in display])
    axis.set_ylim(len(display) - 0.55, -0.65)
    axis.set_xlim(0, maximum)
    axis.set_xticks(ticks)
    axis.set_xlabel("Files (count)", labelpad=7)
    clean_axis(axis)
    axis.spines["left"].set_visible(False)
    axis.legend(loc="lower left", bbox_to_anchor=(-0.03, 1.015), ncol=2,
                frameon=False, borderaxespad=0, handlelength=1.4, columnspacing=1.5)
    figure.text(0.02, 0.055, scope, fontsize=9)
    omitted = [STATUS_LABELS[index].lower() for index in range(len(STATUSES)) if index not in display]
    if omitted:
        figure.text(0.02, 0.015, "Zero in both series for " + ", ".join(omitted) + ".", fontsize=8.5)
    return figure


def save_figure(figure, directory: Path, stem: str, title: str) -> list[dict]:
    metadata = {
        "pdf": {"Title": title, "Creator": "U-CODE experiment diagnostics", "CreationDate": None, "ModDate": None},
        "svg": {"Title": title, "Creator": "U-CODE experiment diagnostics", "Date": None},
        "png": {"Title": title, "Software": "U-CODE experiment diagnostics"},
    }
    results = []
    for suffix in ("pdf", "svg", "png"):
        path = directory / f"{stem}.{suffix}"
        figure.savefig(path, format=suffix, dpi=220, bbox_inches="tight", pad_inches=0.08,
                       metadata=metadata[suffix])
        raw = path.read_bytes()
        results.append({"file": path.name, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)})
    return results


def render_bundle(composed, solver, destination: Path, input_manifest: dict, *, census=None) -> dict:
    """Render a new review bundle atomically after all inputs pass validation."""
    destination = Path(destination).resolve()
    allowed = OUTPUT_ROOT.resolve()
    require(destination != allowed and destination.is_relative_to(allowed),
            "output must be a new subdirectory of runs/experiment-figures")
    require(not destination.exists(), "output directory already exists and will not be overwritten")
    matplotlib, plt, style, versions = plotting()
    destination.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".diagnostics-", dir=destination.parent))
    try:
        artifacts = []
        with matplotlib.rc_context(style):
            specs = [(assigned_figure, composed, "interim_assigned_slots", "Interim first-party assigned-slot partition"),
                     (detection_figure, composed, "interim_conditional_detection", "Interim first-party conditional detection"),
                     (compatibility_figure, solver, "dafnybench_original_compatibility", "Selected-panel original-file compatibility")]
            if census is not None:
                specs.append((lambda p, d: compatibility_figure(p, d, census=True), census,
                              "dafnybench_eligible574_compatibility", "Eligible-census compatibility"))
            for builder, data, stem, title in specs:
                figure = builder(plt, data)
                try:
                    artifacts.extend(save_figure(figure, stage, stem, title))
                finally:
                    plt.close(figure)
        manifest = {"manifest_schema_version": 1, "scope": "offline aggregate-only review figures",
                    "inputs": input_manifest, "rendering_versions": versions,
                    "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                    "determinism": "Fixed figure order, policy order, SVG IDs, and absent wall-clock metadata. Byte identity is checked within one rendering environment.",
                    "figures": artifacts, "validated_aggregates": {"interim_first_party": composed,
                    "selected_panel_compatibility": solver}}
        if census is not None:
            manifest["validated_aggregates"]["eligible_census_compatibility"] = census
        (stage / "manifest.json").write_text(json.dumps(jsonable(manifest), indent=2, sort_keys=True,
                                                       allow_nan=False) + "\n", encoding="utf-8")
        require(not destination.exists(), "output directory appeared during rendering")
        stage.rename(destination)
        return manifest
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--composed", type=Path, default=COMPOSED_DEFAULT)
    parser.add_argument("--solver-summary", type=Path, default=SOLVER_DEFAULT)
    parser.add_argument("--census-summary", type=Path, help="optional completed 574-task compatibility summary")
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DEFAULT)
    args = parser.parse_args(argv)
    try:
        report, composed_hash = load_report(args.composed)
        composed = validate_composed(report)
        report, solver_hash = load_report(args.solver_summary)
        solver = validate_solver(report)
        inputs = {"interim_first_party_report": composed_hash, "selected_panel_solver_summary": solver_hash}
        census = None
        if args.census_summary is not None:
            report, census_hash = load_report(args.census_summary)
            census = validate_census(report)
            inputs["eligible_census_summary"] = census_hash
        manifest = render_bundle(composed, solver, args.output_dir, inputs, census=census)
    except ValidationError as error:
        print(f"Figure generation failed because {error}.", file=sys.stderr)
        return 2
    except (OSError, RuntimeError, ValueError):
        # Fixed messages cannot accidentally disclose untrusted text or paths.
        print("Figure generation failed. Check aggregate schema, count/rate consistency, local rendering dependencies, and the new review-output directory.", file=sys.stderr)
        return 2
    print(json.dumps({"figures": len(manifest["figures"]) // 3, "formats": ["pdf", "svg", "png"],
                      "manifest": "manifest.json"}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
