"""Describe paired reference gains across equally weighted held-out tasks."""
import argparse
from fractions import Fraction
import json
from pathlib import Path
from statistics import median


STUDY = Path(__file__).resolve().parents[1] / "dist" / "study"


def summarize(values):
    """Summarize exact task effects, deleting one whole task at a time."""
    n = len(values)
    total = sum(values, Fraction())
    low, high = min(values), max(values)
    # Removing the largest effect gives the smallest remaining mean.
    leave_one_out = None
    if n > 1:
        leave_one_out = {
            "min": (total - high) / (n - 1),
            "max": (total - low) / (n - 1),
        }
        if not leave_one_out["min"] <= total/n <= leave_one_out["max"]:
            raise ArithmeticError("deletion range must contain the full mean")
    return {
        "tasks": n,
        "macro_mean": total / n,
        "median": median(values),
        "min": low,
        "max": high,
        "positive": sum(v > 0 for v in values),
        "tied": values.count(0),
        "negative": sum(v < 0 for v in values),
        "leave_one_task_out_mean": leave_one_out,
    }


def analyze_group(held_out):
    tasks = {} if held_out is None else held_out["tasks"]
    result = {"eligible": len(tasks)}
    nonvoters, members, differences = [], [], []
    for row in tasks.values():
        gain = Fraction(row["correct_vote"]) - Fraction(row["wrong_vote"])
        nonvoters.append(gain)
        if row.get("member_correct_vote") is None or row.get("member_wrong_vote") is None:
            continue
        member = Fraction(row["member_correct_vote"]) - Fraction(row["member_wrong_vote"])
        members.append(member)
        differences.append(member - gain)

    if nonvoters:
        result["nonvoter_gain"] = summarize(nonvoters)
    if members:
        result["common_member_gain"] = summarize(members)
        result["member_minus_nonvoter"] = summarize(differences)
    return result


def analyze(report):
    return {
        "arm": "held_out",
        "reference_gain": "correct_vote - wrong_vote within each task and scoring group",
        "weighting": "Equal weight per task with the required rates",
        "groups": {name: analyze_group(group["held_out"]) for name, group in report.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", nargs="?", type=Path, default=STUDY / "voter_swap.json",
                        help="voter swap JSON, including controls-only reports")
    parser.add_argument("-o", "--output", type=Path, help="write JSON here (default stdout)")
    args = parser.parse_args()
    with args.report.open(encoding="utf-8") as source:
        result = analyze(json.load(source, parse_float=Fraction))
    payload = json.dumps(result, indent=2, default=str)
    if args.output:
        args.output.write_text(payload + "\n", encoding="utf-8")
    else:
        print(payload)


if __name__ == "__main__":
    main()
