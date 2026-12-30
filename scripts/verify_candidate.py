"""Select and audit one additional finite-domain obligation."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from ucode.framework import audit, select
from ucode.contract_benchmark import digest


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read valid JSON input: {path}") from exc


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", type=Path, required=True, help="sparse contract JSON")
    parser.add_argument("--candidates", type=Path, required=True,
                        help="JSON array of bounded expression trees")
    parser.add_argument("--audit-task", type=Path,
                        help="optional paired exact contract JSON")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--output", type=Path, help="write report here instead of stdout")
    args = parser.parse_args(argv)
    try:
        task = _read_json(args.task)
        candidates = _read_json(args.candidates)
        if not isinstance(candidates, list):
            raise ValueError("candidate input must be a JSON array")
        selection = select(task, candidates, seed=args.seed)
        report = {
            "framework": "ucode-finite-contract-v1",
            "sparse_task_sha256": selection.sparse_sha256,
            "candidate_count": len(candidates),
            "proved_candidates": len(selection.candidate_outputs),
            "rejected_candidates": selection.rejected,
            "distinct_panel_behavior_count": len(set(selection.candidate_outputs)),
            "unanimous": selection.unanimous,
            "query_inputs": list(selection.inputs),
            "selected_input": dict(selection.selected),
            "query_spend": dict(selection.query_spend),
            "query_laws": {
                name: [[x, f"{p.numerator}/{p.denominator}"] for x, p in law]
                for name, law in selection.laws.items()
            },
        }
        if args.audit_task is not None:
            full_task = _read_json(args.audit_task)
            result = audit(selection, full_task)
            report.update({
                "audit_task_sha256": digest(full_task),
                "wrong": result["wrong"],
                "expected_hits": {
                    name: f"{value.numerator}/{value.denominator}"
                    for name, value in result["expected_hits"].items()
                },
            })
        text = json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n"
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(text, encoding="utf-8")
        else:
            sys.stdout.write(text)
    except (OSError, ValueError, TypeError) as exc:
        parser.exit(2, f"error: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
