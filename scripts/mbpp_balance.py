"""Decompose matched MBPP effects by the two hidden inputs' total fault counts."""
import argparse
from collections import Counter
from fractions import Fraction as F
import json
from statistics import mean
from scripts import mbpp_control as mb

OUT = mb.OUT.with_name("mbpp_balance.json")


def panel(wrong, truth):
    if len(truth) != 2 or len(wrong) < 3 or truth in wrong or len(set(wrong)) != len(wrong):
        raise ValueError("expected a matched two-question panel")
    counts = tuple(sum(v[j] != truth[j] for v in wrong) for j in (0, 1))
    balanced = counts[0] == counts[1]
    changes = []
    for h in wrong:
        voters = tuple(v for v in wrong if v != h)
        old = mb.lc.choose(voters)
        new = mb.lc.choose(voters + (truth,))
        # The second column gets the opposite probability change.
        shift = F(0 in new, len(new)) - F(0 in old, len(old))
        total = shift * (counts[0] - counts[1])
        held = shift * ((h[0] != truth[0]) - (h[1] != truth[1]))
        voter = total - held
        if voter < abs(shift) or total < 0 or (balanced and held != -abs(shift)):
            raise ArithmeticError("two-input count identity violated")
        changes.append(dict(held=held, voters=voter, protected=total, moved=abs(shift)))
    return ("equal" if balanced else "unequal"), {
        k: mean(x[k] for x in changes) for k in changes[0]}


def analyze(data):
    if len(set(t["id"] for t in data["tasks"])) != len(data["tasks"]):
        raise ValueError("duplicate task")
    details = {}
    counts = Counter()
    for task in data["tasks"]:
        inputs, truth = zip(*task["cases"])
        if len(truth) != 3:
            raise ValueError("expected three assertions")
        generated = mb.lc.grammar(inputs, type(truth[0]) is bool)
        masks = []
        for i, y in enumerate(truth):
            wrong = tuple(v[:i] + v[i+1:] for v in generated - {truth} if v[i] == y)
            if len(wrong) >= 3:
                masks.append(panel(wrong,truth[:i] + truth[i+1:]))
        if masks:
            counts.update(group for group, _ in masks)
            details[task["id"]] = masks
    if not details:
        raise ValueError("no matched tasks")
    result = {}
    for group in ("equal", "unequal"):
        contribution = {
            k: mean(mean(values[k] if name == group else F() for name, values in masks)
                    for masks in details.values()) for k in ("held", "voters", "protected", "moved")}
        mass = mean(F(sum(g == group for g, _ in masks),len(masks)) for masks in details.values())
        result[group] = dict(masks=counts[group], mass=mass, contribution=contribution)
    return dict(tasks=len(details), masks=sum(counts.values()), groups=result,
                held_out=sum(g["contribution"]["held"] for g in result.values()),
                method="Original problem and mask weights. Split by total errors on the two "
                       "hidden inputs among all wrong survivors before holding out h. "
                       "Contributions are expected count changes, not rates among voters.")


def run():
    data = json.loads(mb.verified((mb.DATA / "cases.json").read_bytes(), mb.CASES_SHA, "cases"))
    result = analyze(data)
    digest = (mb.DATA / "report.sha256").read_text().split()[0]
    saved = json.loads(mb.verified(mb.OUT.read_bytes(), digest, "report"))
    report = saved["groups"]["full"]["matched"]
    if (result["tasks"] != report["problems"] or result["masks"] != report["masks"]
            or result["held_out"] != F(report["held_out"]["effects"]["insertion_minus_original"]["mean"])):
        raise ValueError("inconsistent matched populations")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    check = parser.parse_args().check
    payload = mb.serialize(run())
    if check:
        if OUT.read_bytes() != payload:
            raise ValueError("changed MBPP decomposition")
    else:
        OUT.write_bytes(payload)
