"""Print offline ContractPairs behavioral witnesses as JSON to stdout.

Run with PYTHONPATH=src python -m scripts.analyze_contract_witnesses
from the repository root. No receipt files are required for the controls.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path
from statistics import mean

from ucode.contract_witnesses import analyze_controls, analyze_panel, one_point_audit
from ucode.provider_registry import read_jsonl


def _summary(cases):
    statuses = Counter(row["status"] for case in cases for row in case.candidates)
    # Keep every request in the status counts, but give each proved behavior
    # one vote per task in the descriptive mean.
    proved = {
        (case.task_id, row["behavior_sha256"]): row["mean_disagreement"]
        for case in cases
        for row in case.candidates
        if row["status"] == "proved"
    }
    scores = [v for v in proved.values() if v is not None]
    selected = [case for case in cases if case.selected_x is not None]
    gains = [case.partition_disagreement[case.selected_x] for case in selected]
    return {
        "tasks": len(cases),
        "checks": sum(statuses.values()),
        "status_counts": statuses,
        "replayed": statuses["proved"] + statuses["counterexample"],
        "distinct_proved_behaviors": len(proved),
        "scored_proved_behaviors": len(scores),
        "mean_proved_disagreement": mean(scores) if scores else None,
        "selected_points": Counter(case.selected_x for case in selected),
        "mean_expected_eliminated_fraction": mean(gains) if gains else None,
    }


def _details(case):
    row = asdict(case)
    row["distinct_proved_behaviors"] = len(row.pop("versions"))
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--receipts",
        type=Path,
        nargs="+",
        help="replay cached provider JSONL files in place of deterministic controls",
    )
    parser.add_argument(
        "--summary", action="store_true", help="omit per-contract and per-candidate details"
    )
    parser.add_argument(
        "--audit", action="store_true", help="after selection, evaluate hypothetical rejections"
    )
    args = parser.parse_args(argv)
    try:
        if args.receipts:
            cases = analyze_panel(r for path in args.receipts for r in read_jsonl(path))
        else:
            cases = analyze_controls()
    except (ValueError, OSError) as exc:
        parser.error(str(exc))

    report = {
        "study_use": "engineering_diagnostic_only",
        "mode": "cached_panel" if args.receipts else "deterministic_controls",
        "assumptions": {
            "peers": "Distinct proved output vectors on this task, excluding the focal vector.",
            "any_disagreement": "Fraction of peers differing on at least one free input.",
            "local_disagreement": "Fraction of peers differing at each free input.",
            "mean_disagreement": "Mismatches divided by peer count times free input count.",
            "mean_proved_disagreement": "Mean over scored, distinct proved behaviors per task "
            "pooled within each variant.",
            "coverage": "Full contract gives zero. Free inputs without peers give null.",
            "partition_disagreement": "Expected fraction eliminated under a uniform prior on "
            "all distinct proved behaviors and a noiseless answer.",
            "selection": "Smallest maximizer of positive partition disagreement, else null.",
        },
        "by_variant": {
            variant: _summary([case for case in cases if case.variant == variant])
            for variant in ("exact", "sparse")
        },
    }
    if not args.summary:
        report["contracts"] = [_details(case) for case in cases]
    if args.audit:
        report["one_point_audit"] = {
            "unit": "One distinct proved behavior per task. Compare only tasks with a selection.",
            "fixed": "Smallest free input.",
            "uniform": "Exact expectation over all free inputs per task.",
            **one_point_audit(cases),
        }
    print(json.dumps(report, allow_nan=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
