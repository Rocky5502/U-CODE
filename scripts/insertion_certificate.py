"""Check the reference insertion bounds on finite panels and recorded partitions.

Run python3 -B -m scripts.insertion_certificate [--check] from the project root.
Column indices are zero-based and refer to the original rows, including the
visible column. Label zero means correct. Other labels are local to a column
and model, so only error indicators transfer between models.
"""
import argparse
from collections import Counter
from fractions import Fraction as F
from itertools import combinations, product
import json
from pathlib import Path

from scripts import position_study


OUT = Path(__file__).resolve().parents[1] / "dist" / "study" / "insertion_certificate.json"


def pair_counts(rows, columns):
    return {j: sum(a[j] != b[j] for a, b in combinations(rows, 2)) for j in columns}


def maximizers(scores):
    best = max(scores.values())
    return tuple(j for j, value in scores.items() if value == best)


def average(scores, choices):
    return F(sum(scores[j] for j in choices), len(choices))


def verify(voters, targets, columns):
    """Check a nonempty panel and scoring population on the same free columns."""
    if not voters or not targets or not columns:
        raise ValueError("expected voters, targets and free columns")
    r = len(voters)
    truth = (0,) * len(voters[0])
    p = pair_counts(voters, columns)
    q = pair_counts((*voters, truth), columns)
    errors = {j: sum(v[j] != 0 for v in voters) for j in columns}
    if any(q[j] != p[j] + errors[j] for j in columns):
        raise AssertionError("pair increment differs from voter errors")

    old, new = maximizers(p), maximizers(q)
    regret_p = max(p.values()) - average(p, new)
    regret_q = max(q.values()) - average(q, old)
    member_old = average(errors, old) / r
    member_new = average(errors, new) / r
    gain = r * (member_new - member_old)
    if gain != regret_p + regret_q:
        raise AssertionError("regret identity failed")

    change = [F(j in new, len(new)) - F(j in old, len(old)) for j in columns]
    tau = sum(map(abs, change)) / 2
    entered = F(len(set(new) - set(old)), len(new))
    dropped = F(len(set(old) - set(new)), len(old))
    if regret_p < entered or regret_q < dropped or max(entered, dropped) != tau:
        raise AssertionError("integer regret or uniform tie bound failed")
    if gain < tau or (gain > 0) != (old != new):
        raise AssertionError("member gain bound failed")

    # Among all [0,1] rewards, the worst one is 1 exactly where mass fell.
    worst = sum(min(d, 0) for d in change)
    if worst != -tau or gain + worst < 0:
        raise AssertionError("one additional behavior can reduce total detection")

    def detections(choices):
        return tuple(F(sum(row[j] != 0 for j in choices), len(choices)) for row in targets)

    before, after = detections(old), detections(new)
    losses = tuple(a - b for a, b in zip(before, after, strict=True))
    if any(abs(loss) > tau for loss in losses):
        raise AssertionError("target detection exceeds the TV bound")
    delta_t = -sum(losses) / len(targets)
    # Both sides are affine in alpha, so the endpoints cover the entire interval.
    for alpha in (F(0), F(1, r + 1), F(1)):
        mixed = (1 - alpha) * (member_new - member_old) + alpha * delta_t
        if mixed < tau * ((1 - alpha) / r - alpha):
            raise AssertionError("weighted detection bound failed")

    return dict(
        r=r, old_maximizers=old, new_maximizers=new,
        old_max_pairs=max(p.values()), new_max_pairs=max(q.values()),
        regret_p=regret_p, regret_q=regret_q, tau=tau, member_gain=gain,
        member_old=member_old, member_new=member_new, delta_w=member_new - member_old,
        target_old=before, target_new=after, target_losses=losses, delta_t=delta_t,
    )


def counts(result):
    changed = result["tau"] > 0
    tight = result["member_gain"] == result["tau"]
    return dict(changed=int(changed), tight=int(tight), tight_changed=int(tight and changed))


def exhaustive():
    """Score every possible nonzero target row in each labeled universe."""
    families = []
    seen = set()
    unique = Counter()
    for alphabet, width in ((2, 1), (2, 2), (2, 3), (3, 2)):
        rows = tuple(v for v in product(range(alphabet), repeat=width) if any(v))
        family = Counter()
        for size in range(1, len(rows) + 1):
            for panel in combinations(rows, size):
                result = verify(panel, rows, range(width))
                entry = dict(panels=1, **counts(result))
                family.update(entry)
                # Binary two-column panels recur in the ternary universe.
                if panel not in seen:
                    seen.add(panel)
                    unique.update(entry)
        if family["panels"] != 2 ** len(rows) - 1:
            raise AssertionError("incomplete panel enumeration")
        families.append(dict(alphabet=alphabet, columns=width, **family))
    return dict(families=families, family_panels=sum(f["panels"] for f in families),
                unique=dict(unique))


def wrong_rows(task):
    """Collapse copies of a behavior, preserving distinct wrong answer labels."""
    rows = set()
    for row in task["partitions"]:
        if len(row) != task["m"] or any(type(x) is not int or x < 0 for x in row):
            raise ValueError("invalid partition")
        if any(row):
            rows.add(tuple(row))
    return sorted(rows)


def masks(source, target):
    width = source["m"]
    if width != target["m"] or width < 2:
        raise ValueError("expected aligned tests with a free column")
    left, right = wrong_rows(source), wrong_rows(target)
    for visible in range(width):
        voters = [v for v in left if v[visible] == 0]
        targets = [v for v in right if v[visible] == 0]
        if voters and targets:
            free = tuple(j for j in range(width) if j != visible)
            yield visible, voters, targets, free


def observed(paired):
    """Count masks once, even when several unordered target pairs cause a loss."""
    totals = Counter(tasks=0, masks=0, changed=0, tight=0, tight_changed=0,
                     two_target_eligible_masks=0, two_target_loss_masks=0,
                     two_target_loss_pairs=0, sharp_pair_masks=0, target_mean_loss_masks=0,
                     sharp_population_masks=0)
    witness = population_witness = None
    seen = set()
    for key, source, target in paired:
        if key in seen:
            raise ValueError("duplicate task key")
        seen.add(key)
        eligible = False
        for mask, voters, targets, free in masks(source, target):
            eligible = True
            result = verify(voters, targets, free)
            totals.update(counts(result))
            totals["masks"] += 1
            totals["target_mean_loss_masks"] += result["delta_t"] < 0
            totals["two_target_eligible_masks"] += len(targets) >= 2
            losses = result["target_losses"]
            gain = result["member_gain"]
            pairs = [(i, j) for i, j in combinations(range(len(targets)), 2)
                     if losses[i] + losses[j] > gain]
            if not pairs:
                continue
            totals["two_target_loss_masks"] += 1
            totals["two_target_loss_pairs"] += len(pairs)
            if gain == result["tau"] and losses.count(gain) >= 2:
                totals["sharp_pair_masks"] += 1
            sharp_population = gain == result["tau"] == -result["delta_t"]
            totals["sharp_population_masks"] += sharp_population
            if witness is None or (sharp_population and population_witness is None):
                i, j = pairs[0]
                example = dict(key=key, mask=mask, voters=voters, targets=targets,
                               pair=(i, j), pair_loss=losses[i] + losses[j],
                               combined_count_change=gain - losses[i] - losses[j], **result)
                if witness is None:
                    witness = example
                if sharp_population:
                    population_witness = example
        totals["tasks"] += eligible
    return dict(matched_tasks=len(seen), **totals, first_witness=witness,
                first_sharp_population=population_witness)


def run():
    data = {}
    for dataset, direction, paired in position_study.sets():
        data.setdefault(dataset, {})[direction] = observed(paired)
    return dict(
        schema="insertion_certificate_v1",
        definitions=dict(
            indexing="Zero-based mask and original test indices. Pair indexes sorted targets.",
            selection="Uniform over maximum separated-pair counts before and after adding one zero row.",
            scoring="Distinct nonzero rows passing the single visible test, separately per model.",
            fractions="Exact rational strings. Deltas are new minus old. Losses are old minus new.",
            tight="member_gain = r * delta_w = tau, including unchanged selections.",
            tight_changed="Equality with positive tau.",
            two_target_loss_masks="At least one distinct target pair loses more than member_gain.",
            sharp_pair_masks="Positive member_gain = tau and two distinct targets each lose tau.",
            sharp_population_masks="A sharp pair exists and every target loses tau.",
            first_witness="First losing pair in sets() order, then mask, then sorted target indices.",
            first_sharp_population="First such pair on a mask counted by sharp_population_masks.",
        ),
        exhaustive=exhaustive(), observed=data,
    )


def write(report, check, path=OUT):
    payload = (json.dumps(report, sort_keys=True, indent=2, default=str) + "\n").encode()
    if check:
        if not path.is_file() or path.read_bytes() != payload:
            raise ValueError(f"missing or stale insertion certificate at {path}")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare without writing")
    args = parser.parse_args()
    report = run()
    try:
        write(report, args.check)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print("Verified" if args.check else "Wrote", OUT)
    print("Unique finite panels", report["exhaustive"]["unique"])
    for dataset, directions in report["observed"].items():
        for direction, values in directions.items():
            print(dataset, direction, *(f"{k}={v}" for k, v in values.items()
                                       if isinstance(v, int)))


if __name__ == "__main__":
    main()
