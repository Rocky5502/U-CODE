"""Validate the offline formal-verification benchmark manifest."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from ucode.formal_manifest import load_benchmark_manifest_with_bindings


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "path",
        nargs="?",
        default=Path(__file__).resolve().parents[1]
        / "data/formal_verification/benchmark_manifest.json",
    )
    args = parser.parse_args()
    records, bindings = load_benchmark_manifest_with_bindings(Path(args.path))
    print(
        json.dumps(
            {
                "valid": True,
                "benchmark_count": len(records),
                "task_bindings": list(bindings),
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
