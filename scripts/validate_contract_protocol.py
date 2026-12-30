"""Validate the prospective finite-domain protocol without running experiments."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from ucode.contract_protocol import load_contract_protocol


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "path", nargs="?", default="configs/contract_protocol.json"
    )
    args = parser.parse_args()
    protocol = load_contract_protocol(Path(args.path))
    print(
        json.dumps(
            {
                "valid": True,
                "status": protocol["status"],
                "research_questions": 4,
                "provider_slots": len(protocol["provider_panel"]),
                "policy_arms": len(protocol["policy_arms"]),
                "qualified_tasks": protocol["admission"]["qualified_tasks"],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
