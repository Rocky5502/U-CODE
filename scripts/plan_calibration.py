"""Calculate the calibration requirements from a prospective protocol without labels."""
import argparse
import json
from pathlib import Path

from ucode.calibration_planning import planning_table
from ucode.contract_protocol import load_contract_protocol


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--protocol",
        type=Path,
        default=Path("configs/contract_protocol.json"),
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = planning_table(load_contract_protocol(args.protocol))
    text = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
