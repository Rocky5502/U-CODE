#!/usr/bin/env python3
"""Run the local WASI CPython authored-fixture boundary checks."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT / "src",):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from ucode.wasi_runtime import run_authored_self_check


def main() -> int:
    argparse.ArgumentParser(description=__doc__).parse_args()
    try:
        report = run_authored_self_check()
    except Exception as exc:
        print(
            json.dumps(
                {"status": "blocked", "error_type": type(exc).__name__, "error": str(exc)},
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 1
    print(json.dumps(report, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
