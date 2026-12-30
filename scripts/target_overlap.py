"""Check equality and two-target reversals under reference insertion.

Run python3 -B -m scripts.target_overlap [--check] from the project root.
"""
import argparse
from collections import Counter
from itertools import combinations
import json
from pathlib import Path
import sys

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import insertion_certificate as cert, position_study
from scripts.transfer_benchmarks import support


OUT = Path(__file__).resolve().parents[1] / "dist" / "study" / "target_overlap.json"


def law_counts(voters, result):
    """Check each score gap separately from the certificate's averaged regrets."""
    old, new = set(result["old_maximizers"]), set(result["new_maximizers"])
    truth = (0,) * len(voters[0])
    entered = cert.pair_counts(voters, new - old)
    dropped = cert.pair_counts((*voters, truth), old - new)
    unit = (all(result["old_max_pairs"] - p == 1 for p in entered.values())
            and all(result["new_max_pairs"] - q == 1 for q in dropped.values()))
    nested = old <= new or new <= old
    counts = cert.counts(result)
    if counts["tight"] != (nested and unit):
        raise AssertionError("gain equals TV iff maximizers nest and all crossing gaps are one")
    return dict(**counts, nested_changed=int(nested and old != new),
                unit_regrets_changed=int(unit and old != new),
                nested_unit_changed=int(nested and unit and old != new))


def mass_shifts(old, new):
    """Compare uniform probabilities using the common denominator |old| * |new|."""
    shift = {j: (j in new) * len(old) - (j in old) * len(new) for j in set(old) | set(new)}
    return {j for j in shift if shift[j] < 0}, {j for j in shift if shift[j] > 0}


def mask_counts(voters, targets, free):
    """Count unordered row pairs on one eligible mask, testing novelty per pair."""
    result = cert.verify(voters, targets, free)
    counts = law_counts(voters, result)
    fell, rose = mass_shifts(result["old_maximizers"], result["new_maximizers"])
    gain, losses = result["member_gain"], result["target_losses"]
    known = set(map(support, voters))
    patterns = list(map(support, targets))
    pairs = reversals = joint_failures = joint_successes = 0
    novel_pairs = novel_reversals = 0
    unique, unique_losses = set(), set()
    for i, j in combinations(range(len(targets)), 2):
        x, y = patterns[i], patterns[j]
        loss = losses[i] + losses[j] > gain
        pairs += 1
        if loss:
            reversals += 1
            joint_failures += any(x[k] and y[k] for k in fell)
            joint_successes += any(not x[k] and not y[k] for k in rose)
        if x != y and x not in known and y not in known:
            novel_pairs += 1
            pair = frozenset((x, y))
            unique.add(pair)
            if loss:
                novel_reversals += 1
                unique_losses.add(pair)

    # Without either shared outcome the sum of the two losses is at most TV.
    if joint_failures != reversals or joint_successes != reversals:
        raise AssertionError("losing pair lacks a joint failure or joint success")
    counts.update(joint_failure_pairs=joint_failures, joint_success_pairs=joint_successes,
                  loss_tight_masks=int(reversals > 0 and gain == result["tau"]))
    multiple = len(voters) >= 2
    for prefix, include, eligible, losing in (
        ("", True, pairs, reversals),
        ("two_voter_", multiple, pairs, reversals),
        ("novel_", True, novel_pairs, novel_reversals),
        ("strict_", multiple, novel_pairs, novel_reversals),
    ):
        counts[prefix + "eligible_masks"] = int(include and eligible > 0)
        counts[prefix + "loss_masks"] = int(include and losing > 0)
        counts[prefix + "eligible_pairs"] = eligible if include else 0
        counts[prefix + "loss_pairs"] = losing if include else 0
    counts["strict_eligible_pattern_pairs"] = len(unique) if multiple else 0
    counts["strict_loss_pattern_pairs"] = len(unique_losses) if multiple else 0
    return counts


def observed(paired):
    totals = Counter()
    seen = set()
    for key, source, target in paired:
        if key in seen:
            raise ValueError("duplicate paired task")
        seen.add(key)
        for _, voters, targets, free in cert.masks(source, target):
            if len(targets) >= 2:
                totals.update(mask_counts(voters, targets, free))
    return totals


def run():
    groups, totals = {}, Counter()
    for dataset, direction, paired in position_study.sets():
        group = observed(paired)
        groups.setdefault(dataset, {})[direction] = dict(group)
        totals.update(group)
    return dict(
        schema="target_overlap_v1", groups=groups, totals=dict(totals),
        definitions=dict(
            eligible="One visible test, at least one faulty voter and two faulty targets. "
                     "Keep distinct passing nonzero rows per side. Count each direction separately.",
            changed="Uniform laws on the old and new pair-score maximizers differ.",
            tight="Delta (total voter detection gain) equals tau (total variation), including zero.",
            tight_changed="Delta equals tau and tau is positive.",
            nested_unit_changed="On changed laws, one maximizer set contains the other and every "
                                "entrant is one below the old maximum, every departure one below "
                                "the new maximum. Checked for equivalence to tight_changed per mask.",
            loss="Two target detection losses sum to strictly more than Delta. Count unordered "
                 "row pairs and masks with any such pair under the indicated filter.",
            joint_failure_pairs="Losing pairs both failing at some position losing probability.",
            joint_success_pairs="Losing pairs both correct at some position gaining probability.",
            two_voter="Require at least two distinct faulty voter rows.",
            novel="Require different target failure patterns, each absent from all voter patterns. "
                  "A pattern records exactly which test positions fail.",
            strict="Apply both two_voter and novel. Pattern pairs collapse repeated unordered "
                   "pairs of failure patterns within each mask.",
        ),
    )


def write(report, check, path=OUT):
    payload = (json.dumps(report, sort_keys=True, indent=2) + "\n").encode("utf-8")
    if check:
        if not path.is_file() or path.read_bytes() != payload:
            raise ValueError("missing or stale target overlap report")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare without writing")
    args = parser.parse_args()
    try:
        report = run()
        write(report, args.check)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    totals = report["totals"]
    print("Verified" if args.check else "Wrote", OUT.name)
    print("Changed laws", totals["changed"], "tight changes", totals["tight_changed"])
    for prefix in ("", "strict_"):
        print(prefix + "loss_masks", totals[prefix + "loss_masks"], "of",
              totals[prefix + "eligible_masks"], "losing pairs", totals[prefix + "loss_pairs"])


if __name__ == "__main__":
    main()
