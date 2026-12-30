"""Audit the population scored after reference insertion.

Run python3 -B -m scripts.count_boundary [--check] from the project root.
All inputs are local reduced data. No candidate programs are executed.
"""
import argparse
from collections import Counter, defaultdict
from fractions import Fraction as F
from itertools import combinations, product
import json
from pathlib import Path
from statistics import mean
import sys

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import benchmark_extension, insertion_certificate, position_study, voter_swap


OUT = Path(__file__).resolve().parents[1] / "dist" / "study" / "count_boundary.json"


def hits(row, truth, choices):
    return F(sum(row[x] != truth[x] for x in choices), len(choices))


def shared_choices(old, new):
    """Exactly the (a,b) attainable by using the same priority twice.

    Distinct common winners would have to precede each other. Otherwise
    put a winner exclusive to one set first, then the other winner.
    """
    for a, b in product(old, new):
        if a == b or a not in new or b not in old:
            yield a, b


def insertion(voters, truth, free=None):
    """One vote and one unit of detection per row, including repeated copies."""
    free = tuple(range(len(truth)) if free is None else free)
    if (not voters or not free or len(set(free)) != len(free)
            or any(x < 0 or x >= len(truth) for x in free)
            or any(len(row) != len(truth) for row in voters)):
        raise ValueError("expected aligned voters and distinct free inputs")

    def pairs(counts, size):
        return (size ** 2 - sum(n ** 2 for n in counts.values())) // 2

    p, q, errors = {}, {}, {}
    for x in free:
        counts = Counter(row[x] for row in voters)
        errors[x] = len(voters) - counts[truth[x]]
        p[x] = pairs(counts, len(voters))
        counts[truth[x]] += 1
        q[x] = pairs(counts, len(voters) + 1)
        if q[x] - p[x] != errors[x]:
            raise ArithmeticError("incorrect insertion increment")

    old, new = map(insertion_certificate.maximizers, (p, q))
    a_set, b_set = set(old), set(new)
    u = F(len(a_set - b_set), len(old))
    v = F(len(b_set - a_set), len(new))
    tv = sum(abs(F(x in b_set, len(new)) - F(x in a_set, len(old))) for x in free) / 2
    switch = 1 - F(len(a_set & b_set), len(a_set | b_set))
    before = mean(F(errors[x]) for x in old)
    after = mean(F(errors[x]) for x in new)
    gain = after - before
    regret_p = mean(F(max(p.values()) - p[x]) for x in new)
    regret_q = mean(F(max(q.values()) - q[x]) for x in old)
    if not (gain == regret_p + regret_q and regret_p >= v and regret_q >= u
            and gain >= u + v >= switch >= tv == max(u, v)):
        raise ArithmeticError("uniform tie or integer regret bound failed")
    if (not a_set & b_set or len(old) == len(new)) and gain < 2 * tv:
        raise ArithmeticError("two-target bound failed")

    # The maximum loss is attained by a nonvoter whose error set
    # consists of exactly the coordinates that lose probability.
    loss_set = tuple(x for x in free
                     if F(x in a_set, len(old)) > F(x in b_set, len(new)))
    drop = F(len(set(loss_set) & a_set), len(old)) - F(len(set(loss_set) & b_set), len(new))
    capacity = gain // tv if tv else None
    if drop != tv or (tv and not capacity * drop <= gain < (capacity + 1) * drop):
        raise ArithmeticError("capacity witness failed")
    priority_pairs = 0
    for a, b in shared_choices(old, new):
        lower = int(a not in b_set) + int(b not in a_set)
        if not errors[b] - errors[a] >= lower >= int(a != b):
            raise ArithmeticError("shared priority bound failed")
        priority_pairs += 1
    return dict(old=old, new=new, before=before, after=after, voter_gain=gain,
                u=u, v=v, tv=tv, regret_p=regret_p, regret_q=regret_q,
                switch=switch, priority_pairs=priority_pairs, capacity=capacity, loss_set=loss_set)


def matched_mask(wrong, truth):
    """Score V and every C = V - j on the same tie sets for each h."""
    n = len(wrong)
    if (n < 3 or not truth or len(set(wrong)) != n or truth in wrong
            or any(len(row) != len(truth) for row in wrong)):
        raise ValueError("need three or more distinct wrong rows on one domain")
    r = n - 1
    results = []
    for h in wrong:
        voters = tuple(row for row in wrong if row != h)
        bounds = insertion(voters, truth)
        old, new = bounds["old"], bounds["new"]
        held = hits(h, truth, new) - hits(h, truth, old)
        gain = bounds["voter_gain"]
        if abs(held) > bounds["tv"] or gain + held < 0:
            raise ArithmeticError("protected count decreased or target exceeded TV")
        # Subtract j's detection from the full count, keeping j's vote.
        common = []
        for arm, choices in (("before", old), ("after", new)):
            count = bounds[arm]
            average = mean(count - hits(j, truth, choices) for j in voters)
            if average / (r - 1) != count / r:
                raise ArithmeticError("averaging over j changed the voter rate")
            common.append(average)
        delta_c = common[1] - common[0]
        results.append(dict(voter_count=gain, common_count=delta_c, held_out=held,
                            voter_rate=gain / r, common_rate=delta_c / (r - 1),
                            protected_count=gain + held, matched_count=delta_c + held))
    return dict(voters=r, ordered_pairs=n * r,
                changes={k: mean(row[k] for row in results) for k in results[0]})


def matched(panels):
    """Keep the S13 weighting for effects. Count mask and task signs separately."""
    groups = defaultdict(list)
    for key, wrong, truth in panels:
        if len(wrong) >= 3:
            groups[key].append(matched_mask(wrong, truth))

    def summarize(min_width):
        masks, problems = [], []
        for entries in groups.values():
            eligible = [m for m in entries if m["voters"] >= min_width]
            if eligible:
                masks.extend(eligible)
                problems.append({k: mean(m["changes"][k] for m in eligible)
                                 for k in eligible[0]["changes"]})
        effects = {k: mean(row[k] for row in problems) for k in problems[0]} if problems else {}
        return dict(tasks=len(problems), masks=len(masks),
                    ordered_pairs=sum(m["ordered_pairs"] for m in masks),
                    matched_loss_masks=sum(m["changes"]["matched_count"] < 0 for m in masks),
                    protected_loss_masks=sum(m["changes"]["protected_count"] < 0 for m in masks),
                    matched_loss_tasks=sum(t["matched_count"] < 0 for t in problems),
                    protected_loss_tasks=sum(t["protected_count"] < 0 for t in problems),
                    mean_changes=effects)

    return dict(all=summarize(2), wider=summarize(3))


def pair_effect(voters, targets, free):
    """A reversal requires a strictly negative change for some distinct pair."""
    truth = (0,) * len(voters[0])
    result = insertion(voters, truth, free)
    old, new = result["old"], result["new"]
    gain, tv = result["voter_gain"], result["tv"]
    losses = [hits(t, truth, old) - hits(t, truth, new) for t in targets]
    if any(abs(loss) > tv for loss in losses):
        raise ArithmeticError("target loss exceeds TV")
    losing = [(i, j) for i, j in combinations(range(len(targets)), 2)
              if losses[i] + losses[j] > gain]

    # A shared order can lose two targets only on a unit voter gain.
    priority_loss = False
    for a, b in shared_choices(old, new):
        if (a != b and sum((row[b] != 0) - (row[a] != 0) for row in voters) == 1
                and sum(t[a] != 0 and t[b] == 0 for t in targets) >= 2):
            priority_loss = True
            break
    if losing and (gain >= 2 * tv or not priority_loss):
        raise ArithmeticError("uniform loss inconsistent with priority or TV bound")
    return dict(**result, losses=losses, losing=losing, priority_loss=priority_loss)


def observed(paired):
    counts = Counter(tasks=0, masks=0, priority_pairs=0, eligible_masks=0,
                     unchanged=0, disjoint=0, equal_overlapping_changed=0,
                     shrank=0, expanded=0, guaranteed_by_gain=0, priority_loss_masks=0,
                     loss_masks=0, loss_pairs=0, loss_shrank=0, loss_expanded=0,
                     loss_nested=0, loss_gain_equals_tv=0, loss_gain_equals_u_plus_v=0)
    reversals = []
    seen = set()
    for key, source, target in paired:
        if key in seen:
            raise ValueError("duplicate aligned task")
        seen.add(key)
        contributes = False
        for visible, voters, targets, free in insertion_certificate.masks(source, target):
            contributes = True
            result = pair_effect(voters, targets, free)
            counts["masks"] += 1
            counts["priority_pairs"] += result["priority_pairs"]
            if len(targets) < 2:
                continue
            counts["eligible_masks"] += 1
            a, b = set(result["old"]), set(result["new"])
            if a == b:
                shape = "unchanged"
            elif a.isdisjoint(b):
                shape = "disjoint"
            elif len(a) == len(b):
                shape = "equal_overlapping_changed"
            else:
                shape = "shrank" if len(a) > len(b) else "expanded"
            counts[shape] += 1
            gain = result["voter_gain"]
            capacity = result["capacity"]
            label = "unlimited" if capacity is None else str(capacity)
            counts["capacity_" + label] += 1
            counts["guaranteed_by_gain"] += gain >= 2 * result["tv"]
            counts["priority_loss_masks"] += result["priority_loss"]
            if not result["losing"]:
                continue
            counts["loss_masks"] += 1
            counts["loss_pairs"] += len(result["losing"])
            counts["loss_" + shape] += 1
            counts["loss_nested"] += a < b or b < a
            counts["loss_gain_equals_tv"] += gain == result["tv"]
            counts["loss_gain_equals_u_plus_v"] += gain == result["u"] + result["v"]
            i, j = result["losing"][0]
            losses = result["losses"]
            reversals.append(dict(task=key, visible=visible, voters=len(voters),
                                  targets=len(targets), old=result["old"], new=result["new"],
                                  u=result["u"], v=result["v"], tv=result["tv"],
                                  voter_gain=gain, pair=(i, j), pair_losses=(losses[i], losses[j]),
                                  combined_change=gain - losses[i] - losses[j]))
        counts["tasks"] += contributes
    return dict(counts=dict(counts), reversals=reversals)


def least_confidence():
    voters = ("010", "011", "100", "111", "200")
    truth, h = "000", "101"

    def score(rows):
        sizes = tuple(max(Counter(col).values()) for col in zip(*rows, strict=True))
        choices = tuple(i for i, size in enumerate(sizes) if size == min(sizes))
        return dict(largest_buckets=sizes, choices=choices,
                    voters=sum(hits(v, truth, choices) for v in voters),
                    held_out=hits(h, truth, choices))

    old, new = score(voters), score(voters + (truth,))
    gain = new["voters"] - old["voters"]
    return dict(voters=voters, truth=truth, target=h, old=old, new=new, voter_gain=gain,
                combined_change=gain + new["held_out"] - old["held_out"])


def examples():
    def scored(voters, targets):
        truth = "000"
        result = insertion(voters, truth)
        old, new = result["old"], result["new"]
        target_change = sum(hits(t, truth, new) - hits(t, truth, old) for t in targets)
        distinct_gain = sum(hits(t, truth, new) - hits(t, truth, old) for t in set(voters))
        return dict(voters=voters, truth=truth, targets=targets, **result,
                    target_change=target_change,
                    combined_change=result["voter_gain"] + target_change,
                    distinct_combined_change=distinct_gain + target_change)

    wrong = ("01", "10", "11")
    return dict(
        matched=dict(wrong=wrong, truth="00", **matched_mask(wrong, "00")),
        least_confidence=least_confidence(),
        two_targets=scored(("010", "110"), ("100", "101")),
        equal_overlap=scored(("001", "011", "112", "222"), ("100", "200")),
        repeated_voter=scored(("011", "101", "101"), ("010",)),
    )


def run():
    cohorts = {"Codeforces": matched(voter_swap.external_panels())}
    for model in ("Seed", "DeepSeek"):
        for dataset, tasks in benchmark_extension.load(model).items():
            prefix = benchmark_extension.views(tasks, "prefix")
            if any(t["m"] != 8 for t in prefix):
                raise ValueError("expected eight prefix tests")
            cohorts[f"{dataset}_{model}"] = matched(benchmark_extension.panels(prefix))
    cohorts["HumanEval_expressions"] = matched(voter_swap.literal_cases())

    directions = {}
    totals = Counter()
    for dataset, direction, paired in position_study.sets():
        group = observed(paired)
        directions[f"{dataset}_{direction}"] = group
        totals.update(group["counts"])
    return dict(
        schema="count_boundary_v2", examples=examples(), matched=cohorts,
        directional=dict(groups=directions, totals=dict(totals)),
        assumptions=dict(
            scope="Descriptive counts on the local reduced data. Masks and directions can "
                  "share problems and are not independent trials.",
            frames="One visible answer on Codeforces and the eight-test CodeContests and "
                   "LiveCodeBench prefixes. Three visible cases on the HumanEval expression "
                   "control. Its wider subset is an additional diagnostic.",
            rows="Keep distinct wrong rows passing the visible answers. Remove exact rows, "
                 "then insert the reference once. Zero denotes truth in contest partitions. "
                 "Other output labels are local to each column and model.",
            selection="One free test uniformly among maximizers of disagreeing unordered "
                      "voter pairs, including zero ties. Use the same test for all scores "
                      "within each arm. Changes are after minus before. Ratios are exact.",
            matched="Hold out h from W. V = W minus h votes in both arms. Remove j from "
                    "scoring only to form C = V minus j. All requires |V| >= 2, wider >= 3. "
                    "Average ordered (h,j) pairs within masks, masks within tasks, then tasks "
                    "equally. A loss is strictly negative at the indicated aggregation level.",
            counts="Protected counts V and h. Matched counts C and h. Averaging over j "
                   "preserves the voter rate and multiplies the voter count by (r-1)/r "
                   "for r = |V|. The corresponding weights on h in the combined rates are "
                   "1/(r+1) and 1/r.",
            weights="Integer voting multiplicities work when scored with the same number of "
                    "copies. The repeated_voter example also scores each distinct voter once. "
                    "For voter rate weight 1-alpha and target mean weight alpha, the gain is "
                    "at least (1-alpha)(u+v)/r - alpha*tv for 0 <= alpha <= 1.",
            directional="Pair Seed and DeepSeek by unique question, full test-set and ordered "
                        "prefix fingerprints. Require wrong survivors on both sides. Count "
                        "task-direction and mask-direction occurrences. Eligibility for pair "
                        "statistics requires two distinct target rows, even if their failure "
                        "positions coincide. Count each losing mask once.",
            uniform="For old and new maximizing sets A and B, u = |A-B|/|A| and v = |B-A|/|B|. "
                    "Voter count gain is at least u+v. Each target loses at most tv = max(u,v). "
                    "Disjoint sets or equal sizes protect two targets in expectation. "
                    "guaranteed_by_gain counts eligible masks with voter gain >= 2*tv.",
            capacity="On masks with at least two targets, capacity_k guarantees k arbitrary "
                     "outside rows. Unlimited means the query laws are identical. The bound "
                     "is sharp when targets can use distinct fresh wrong output labels.",
            priority="priority_pairs counts attainable ordered winner pairs across all masks "
                     "using one common priority per comparison. A change gains at least one "
                     "voter. switch is its probability under a uniform random priority. "
                     "priority_loss_masks counts masks admitting some order and target pair "
                     "with a combined loss. The order may differ across masks.",
            indexing="Zero-based original test indices. Each reversal gives the first losing "
                     "pair indexed into lexicographically sorted target rows on that mask. "
                     "Pair losses are before minus after. Shape counts classify eligible masks "
                     "with disjoint sets counted separately from size changes.",
        ),
    )


def write(report, check, path=OUT):
    payload = (json.dumps(report, indent=2, sort_keys=True, default=str) + "\n").encode()
    if check:
        if not path.is_file() or path.read_bytes() != payload:
            raise ValueError(f"missing or stale count boundary report at {path}")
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
    except (OSError, ValueError, ArithmeticError) as exc:
        parser.exit(1, f"{exc}\n")
    print("Verified" if args.check else "Wrote", OUT)
    for name, cohort in report["matched"].items():
        all_masks = cohort["all"]
        print(name, "matched losses", f"{all_masks['matched_loss_masks']}/{all_masks['masks']}")
    counts = report["directional"]["totals"]
    print("Two-target losses", f"{counts['loss_masks']}/{counts['eligible_masks']}",
          "shrank", counts["loss_shrank"], "expanded", counts["loss_expanded"])


if __name__ == "__main__":
    main()
