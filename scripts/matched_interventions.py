"""Compare insertion, deletion and replacement on the same ordered (h, j) pairs.

Run python3 -B -m scripts.matched_interventions [--check] from the project root.
"""
import argparse
from collections import defaultdict
from fractions import Fraction
import json
from statistics import mean

from scripts import benchmark_extension as be
from scripts import literal_control, voter_swap
from scripts.swap_sensitivity import summarize


OUT = be.OUT.with_name("matched_interventions.json")
ARMS = {"original": "V", "insertion": "V + f", "deletion": "V - j",
        "replacement": "V - j + f"}
TARGETS = ("common_member", "held_out")
CONTRASTS = {
    "insertion": ("insertion", "original"),
    "deletion": ("deletion", "original"),
    "replacement": ("replacement", "original"),
    "insertion_after_deletion": ("replacement", "deletion"),
    "deletion_after_insertion": ("replacement", "insertion"),
}


def mean_rates(rows):
    return {target: {arm: mean(r[target][arm] for r in rows) for arm in ARMS}
            for target in TARGETS}


def detection(rows, truth, queries):
    hits = sum(row[i] != truth[i] for i in queries for row in rows)
    return Fraction(hits, len(queries) * len(rows))


def conditional(voters, h, truth):
    """Fix h and average over j. Each arm uses one tie set for both scores."""
    original = literal_control.choose(voters)
    insertion = literal_control.choose(voters + (truth,))
    pairs = []
    for j in voters:
        common = tuple(v for v in voters if v != j)
        queries = {
            "original": original,
            "insertion": insertion,
            "deletion": literal_control.choose(common),
            "replacement": literal_control.choose(common + (truth,)),
        }
        member = {a: detection(common, truth, q) for a, q in queries.items()}
        held = {a: detection((h,), truth, q) for a, q in queries.items()}
        if member["replacement"] < member["deletion"]:
            raise ArithmeticError("insertion decreased detection on C")
        pairs.append({"common_member": member, "held_out": held})

    # The first two query laws are independent of j. Each voter appears in
    # |V|-1 common sets, so both j-averages must equal direct scoring on V.
    rates = mean_rates(pairs)
    member = rates["common_member"]
    direct = literal_control.compare(voters, truth)
    if (member["original"], member["insertion"]) != (direct["absent"], direct["present"]):
        raise ArithmeticError("conditional scores averaged over j differ from scoring V")
    if member["insertion"] < member["original"]:
        raise ArithmeticError("insertion decreased detection on V")
    return rates


def compare(wrong, truth):
    """Average one mask over all distinct ordered choices of h and j."""
    n = len(wrong)
    if (n < 3 or not truth or truth in wrong or len(set(wrong)) != n
            or any(len(row) != len(truth) for row in wrong)):
        raise ValueError("need at least three distinct wrong rows on a common domain")
    rows = [conditional(tuple(v for v in wrong if v != h), h, truth) for h in wrong]
    return dict(ordered_choices=n * (n - 1), rates=mean_rates(rows))


def effects(rates):
    """Both paths end at replacement. The gap is paired within each task."""
    result = {}
    for target, values in rates.items():
        changes = {k: values[a] - values[b] for k, (a, b) in CONTRASTS.items()}
        if not (changes["deletion"] + changes["insertion_after_deletion"]
                == changes["replacement"]
                == changes["insertion"] + changes["deletion_after_insertion"]):
            raise ArithmeticError("replacement paths disagree")
        result[target] = changes
    result["member_minus_held_out"] = {
        k: result["common_member"][k] - result["held_out"][k] for k in CONTRASTS
    }
    return result


def check_swap(report, prior):
    """Compare both endpoints and denominators with voter_swap.evaluate."""
    if prior is None and not report["tasks"]:
        return
    if (prior is None or report["details"].keys() != prior["tasks"].keys()
            or report["tasks"] != prior["eligible"]):
        raise ArithmeticError("eligible tasks differ from voter_swap")

    def check(row, old, label):
        member, held = row["rates"]["common_member"], row["rates"]["held_out"]
        observed = dict(masks=row["masks"], choices=row["choices"],
                        wrong_vote=held["original"], correct_vote=held["replacement"],
                        member_wrong_vote=member["original"],
                        member_correct_vote=member["replacement"])
        if any(value != old[k] for k, value in observed.items()):
            raise ArithmeticError(f"{label} differs from voter_swap")

    check(report, prior, "macro average")
    for task, row in report["details"].items():
        check(row, prior["tasks"][task], f"task {task}")
    change = report["effects"]["held_out"]["replacement"]
    if (change["positive"], change["tied"], change["negative"]) != (
            prior["wins"], prior["ties"], prior["losses"]):
        raise ArithmeticError("replacement signs differ from voter_swap")


def evaluate(panels, min_width=2):
    """Filter on |V| before averaging masks within tasks, then tasks equally."""
    if min_width < 2:
        raise ValueError("need a nonempty C after deletion")
    eligible = [(k, w, f) for k, w, f in panels if len(w) - 1 >= min_width]
    grouped = defaultdict(list)
    for task, wrong, truth in eligible:
        grouped[task].append(compare(wrong, truth))
    details = {}
    for task, masks in sorted(grouped.items()):
        rates = mean_rates([mask["rates"] for mask in masks])
        details[task] = dict(masks=len(masks), choices=sum(m["ordered_choices"] for m in masks),
                             rates=rates, effects=effects(rates))

    report = dict(min_width=min_width, tasks=len(details), masks=len(eligible),
                  choices=sum(r["choices"] for r in details.values()),
                  conditional_checks=sum(len(w) for _, w, _ in eligible),
                  rates=None, effects=None, details=details)
    if details:
        report["rates"] = mean_rates([r["rates"] for r in details.values()])
        report["effects"] = {}
        for target, changes in effects(report["rates"]).items():
            stats = {k: summarize([r["effects"][target][k] for r in details.values()])
                     for k in changes}
            if any(stats[k]["macro_mean"] != value for k, value in changes.items()):
                raise ArithmeticError("mean task effect differs from contrast of mean rates")
            report["effects"][target] = stats
    check_swap(report, voter_swap.evaluate(eligible)["held_out"])
    return report


def widths(panels):
    panels = list(panels)
    return {"all": evaluate(panels), "wider": evaluate(panels, min_width=3)}


def run():
    groups = {"Codeforces": widths(voter_swap.external_panels())}
    for model in ("Seed", "DeepSeek"):
        data = be.load(model)
        for dataset in ("CodeContests", "LiveCodeBench"):
            rows = be.views(data[dataset], "prefix")
            if any(t["m"] != 8 for t in rows):
                raise ValueError("expected eight recorded tests per problem")
            groups[f"{dataset}_{model}"] = widths(be.panels(rows))
    groups["HumanEval_expressions"] = {"all": evaluate(voter_swap.literal_cases())}
    return {
        "groups": groups,
        "design": {
            "frames": "One visible test on Codeforces and on the eight-test prefixes of "
                      "CodeContests and LiveCodeBench. Three visible HumanEval assertions.",
            "voters": "W contains distinct wrong survivors. Hold out h, set V = W - h, "
                      "choose j in V and score C = V - j and h. The reference is f.",
            "width": "Number of voters in V before intervention.",
            "arms": ARMS,
            "queries": "One uniform draw among maximum pair splits, including zero ties. "
                       "Use the same draw for C and h within each arm.",
            "weighting": "Average ordered (h, j) pairs within masks, masks within tasks, "
                         "then tasks equally.",
            "conditional_checks": "For each mask and h, scoring C averaged over j equals "
                                  "scoring V directly for both original and insertion.",
            "effects": {k: f"{a} - {b}" for k, (a, b) in CONTRASTS.items()},
            "units": "Exact detection probabilities and differences. Signs count tasks. "
                     "Deletion ranges omit one task at a time.",
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify the stored report without writing")
    args = parser.parse_args()
    report = run()
    raw = (json.dumps(report, indent=2, sort_keys=True, default=str) + "\n").encode()
    if args.check:
        if not OUT.is_file() or OUT.read_bytes() != raw:
            raise SystemExit("matched intervention report missing or different")
        print(f"Verified {OUT.name}")
    else:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_bytes(raw)
        print(f"Wrote {OUT.name}")


if __name__ == "__main__":
    main()
