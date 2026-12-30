"""Print an offline ContractPairs Z3 cross-check as JSON. No certificate is issued.

With z3-solver available, run from the repository root with
PYTHONPATH=.:src python -m scripts.crosscheck_contract_smt --summary

Disagreements exit with code 1 after printing the report. Unknowns (including
timeouts) and skipped requests count toward neither agreements nor disagreements.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from ucode.provider_registry import read_jsonl
from ucode.smt_crosscheck import DEFAULT_TIMEOUT_MS, crosscheck


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--receipts",
        type=Path,
        nargs="+",
        help="use cached provider JSONL files in place of deterministic controls",
    )
    parser.add_argument(
        "--timeout-ms",
        type=int,
        default=DEFAULT_TIMEOUT_MS,
        help="per-check solver timeout in milliseconds (default %(default)s)",
    )
    parser.add_argument("--summary", action="store_true", help="omit contract and candidate rows")
    args = parser.parse_args(argv)
    receipts = None
    if args.receipts:
        receipts = (r for path in args.receipts for r in read_jsonl(path))
    try:
        report = crosscheck(receipts, timeout_ms=args.timeout_ms)
    except (ImportError, OSError, ValueError) as exc:
        parser.error(str(exc))
    if args.summary:
        del report["contracts"]
    print(json.dumps(report, allow_nan=False, indent=2, sort_keys=True))
    return int(report["summary"]["disagreements"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
