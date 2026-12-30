"""Offline replay of one-reveal MBPP public assertions using a finite grammar."""
from __future__ import annotations

import argparse
import ast
from collections import Counter
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
from statistics import mean
import sys

if __package__:
    from . import literal_control as lc
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import literal_control as lc


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "mbpp_control"
OUT = ROOT / "dist" / "study" / "mbpp_control.json"
REVISION = "f82046ba5aabbbb427dbfd38a254d26bff08b533"
SOURCE_SHA = "ccf64ceae9c5403bf50a044cb6d505bfd2a2963ee58338ba268fd65beab92a9f"
DESIGN_SHA = "27dd0811e04f3f926a8e99ea1b60670c9a9191d8cc7f9d52320597095c388d89"
LICENSE_SHA = "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"
CASES_SHA = "9e02427bfbfe0aa12f9b20814071a0ecf4da21887f92f61e9e037b0fd2930a52"
POPULATIONS = {"full": range(1, 975), "evaluation": range(11, 511)}
DIRECT = {"absent_minus_uniform": ("absent", "uniform"),
          "present_minus_absent": ("present", "absent"),
          "present_minus_uniform": ("present", "uniform")}
MATCHED = {"original_minus_uniform": ("original", "uniform"),
           "insertion_minus_original": ("insertion", "original"),
           "replacement_minus_original": ("replacement", "original"),
           "replacement_minus_insertion": ("replacement", "insertion"),
           "replacement_minus_deletion": ("replacement", "deletion")}
TARGETS = ("common_member", "held_out")


def serialize(value):
    return (json.dumps(value, sort_keys=True, indent=2, default=str) + "\n").encode()


def parse_assertion(source):
    """Accept only a standalone direct equality. Nothing from the input runs."""
    try:
        body = ast.parse(source.strip()).body
        if len(body) != 1 or not isinstance(body[0], ast.Assert) or body[0].msg is not None:
            return None
        test = body[0].test
        if (not isinstance(test, ast.Compare) or len(test.ops) != 1
                or not isinstance(test.ops[0], ast.Eq)):
            return None
        call = test.left
        if (not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name)
                or not call.args or call.keywords):
            return None
        args = [ast.literal_eval(arg) for arg in call.args]
        answer = ast.literal_eval(test.comparators[0])
    except (SyntaxError, ValueError, TypeError, RecursionError):
        return None
    if type(answer) in (int, bool) and all(
            type(x) in (int, str) or (type(x) is list and all(type(i) is int for i in x))
            for x in args):
        return call.func.id, args, answer
    return None


def extract(tests):
    cases = {}
    names = set()
    for entry in tests:
        parsed = parse_assertion(entry)
        if parsed is None:
            continue
        name, args, label = parsed
        names.add(name)
        key = json.dumps(args)
        if key in cases:
            old = cases[key][1]
            if type(old) is not type(label) or old != label:
                return "conflicting_labels", []
        cases[key] = [args, label]
    if len(names) > 1:
        return "multiple_callees", []
    if len(cases) < 3:
        return "fewer_than_three", []
    if len({(tuple(map(type, x)), type(y)) for x, y in cases.values()}) != 1:
        return "mixed_signatures", []
    return "included", list(cases.values())


def build(raw):
    if sha256(raw).hexdigest() != SOURCE_SHA:
        raise ValueError("incorrect original MBPP source digest")
    outcomes = {}
    tasks = []
    for line in raw.splitlines():
        record = json.loads(line)
        uid = record["task_id"]
        if uid in outcomes or len(record["test_list"]) != 3:
            raise ValueError("unexpected MBPP record")
        outcomes[uid], cases = extract(record["test_list"])
        if cases:
            tasks.append(dict(id=uid, cases=cases))
    if set(outcomes) != set(POPULATIONS["full"]):
        raise ValueError("unexpected MBPP task IDs")
    screening = {name: Counter(outcomes[i] for i in ids) for name, ids in POPULATIONS.items()}
    return dict(revision=REVISION, source_sha256=SOURCE_SHA, screening=screening,
                tasks=sorted(tasks, key=lambda t: t["id"]))


def matched(wrong, truth):
    """Equivalent to matched_interventions.compare, with just literal_control."""
    n = len(wrong)
    if n < 3 or len(truth) < 2 or len(set(wrong)) != n or truth in wrong or any(
            len(row) != len(truth) for row in wrong):
        raise ValueError("need three distinct wrong rows on a common hidden domain")
    arms = ("original", "insertion", "deletion", "replacement", "uniform")
    totals = {target: dict.fromkeys(arms, Fraction()) for target in TARGETS}
    pairs = 0
    for h in wrong:
        voters = tuple(v for v in wrong if v != h)
        errors = [sum(v[i] != y for v in voters) for i, y in enumerate(truth)]
        miss = [int(x != y) for x, y in zip(h, truth)]
        queries = dict(original=lc.choose(voters), insertion=lc.choose(voters + (truth,)),
                       uniform=range(len(truth)))
        conditional = dict.fromkeys(arms, Fraction())
        for j in voters:
            pairs += 1
            common = tuple(v for v in voters if v != j)
            hits = [e - (x != y) for e, x, y in zip(errors, j, truth)]
            queries.update(deletion=lc.choose(common), replacement=lc.choose(common + (truth,)))
            member = {}
            for arm, indices in queries.items():
                member[arm] = Fraction(sum(hits[i] for i in indices), len(indices) * (n - 2))
                conditional[arm] += member[arm]
                totals["held_out"][arm] += Fraction(sum(miss[i] for i in indices), len(indices))
            if member["replacement"] < member["deletion"]:
                raise ArithmeticError("insertion decreased detection on C")
        direct = lc.compare(voters, truth)
        for arm, key in (("original", "absent"), ("insertion", "present"), ("uniform", "uniform")):
            if conditional[arm] != (n - 1) * direct[key]:
                raise ArithmeticError("averaging the common set over j differs from scoring V")
        if conditional["insertion"] < conditional["original"]:
            raise ArithmeticError("insertion decreased detection on V")
        for arm in arms:
            totals["common_member"][arm] += conditional[arm]
    if pairs != n * (n - 1):
        raise ArithmeticError("incorrect ordered pair count")
    return {target: {arm: value / pairs for arm, value in rates.items()}
            for target, rates in totals.items()}


def panel_rates(wrong, truth):
    direct = lc.compare(wrong, truth)
    if direct["present"] < direct["absent"]:
        raise ArithmeticError("insertion decreased detection on W")
    panel = dict(wrong=len(wrong), direct=direct)
    if len(wrong) >= 3:
        panel["matched"] = matched(wrong, truth)
        if any(panel["matched"][t]["uniform"] != direct["uniform"] for t in TARGETS):
            raise ArithmeticError("uniform baseline differs across targets")
    return panel


def average(rows, contrasts, *, by_problem=False):
    """Summarize mask rates for a task or problem rates for a cohort."""
    means = {arm: mean(row[arm] for row in rows) for arm in rows[0]}
    changes = {}
    for key, (a, b) in contrasts.items():
        gaps = [row[a] - row[b] for row in rows]
        effect = means[a] - means[b]
        if effect != mean(gaps):
            raise ArithmeticError("paired difference and difference of means disagree")
        losses = sum(g < 0 for g in gaps)
        if by_problem:
            wins, ties = sum(g > 0 for g in gaps), gaps.count(0)
            if wins + ties + losses != len(rows):
                raise ArithmeticError("problem signs do not partition cohort")
            changes[key] = dict(mean=effect, wins=wins, ties=ties, losses=losses)
        else:
            changes[key] = dict(mean=effect, losing_masks=losses)
    return dict(rates=means, effects=changes)


def evaluate_task(task):
    inputs, truth = zip(*task["cases"])
    if len(inputs) < 3:
        raise ValueError("a reveal must leave two or more inputs")
    vectors = lc.grammar(inputs, type(truth[0]) is bool)
    wrong = sorted(vectors - {truth})
    sizes, panels = [], []
    for i, y in enumerate(truth):
        survivors = tuple(v[:i] + v[i+1:] for v in wrong if v[i] == y)
        sizes.append(len(survivors))
        if survivors:
            panels.append(panel_rates(survivors, truth[:i] + truth[i+1:]))
    task_result = dict(id=task["id"], exact=truth in vectors, vectors=len(vectors),
                       wrong_by_reveal=sizes)
    for name, minimum in (("all", 1), ("multiple", 2), ("matched", 3)):
        selected = [p for p in panels if p["wrong"] >= minimum]
        if not selected:
            continue
        row = dict(masks=len(selected), wrong=sum(p["wrong"] for p in selected))
        if name == "matched":
            row["pairs"] = sum(p["wrong"] * (p["wrong"] - 1) for p in selected)
            for target in TARGETS:
                row[target] = average([p["matched"][target] for p in selected], MATCHED)
        else:
            row["member"] = average([p["direct"] for p in selected], DIRECT)
        task_result[name] = row
    return task_result


def cohort(tasks, name):
    rows = [t[name] for t in tasks if name in t]
    result = dict(problems=len(rows), masks=sum(r["masks"] for r in rows),
                  wrong=sum(r["wrong"] for r in rows))
    if name == "matched":
        result["pairs"] = sum(r["pairs"] for r in rows)
    if rows:
        for target in TARGETS if name == "matched" else ("member",):
            result[target] = average([r[target]["rates"] for r in rows],
                                     MATCHED if name == "matched" else DIRECT, by_problem=True)
    return result


def summarize(tasks):
    sizes = [n for task in tasks for n in task["wrong_by_reveal"]]
    summary = dict(problems=len(tasks), attempted_masks=len(sizes), empty=sizes.count(0),
                   singletons=sizes.count(1), two_survivors=sizes.count(2))
    for name, minimum in (("all", 1), ("multiple", 2), ("matched", 3)):
        result = cohort(tasks, name)
        eligible = [n for n in sizes if n >= minimum]
        if result["masks"] != len(eligible) or result["wrong"] != sum(eligible):
            raise ArithmeticError("cohort totals disagree with per-reveal counts")
        if name == "matched" and result["pairs"] != sum(n * (n - 1) for n in eligible):
            raise ArithmeticError("matched pair totals disagree")
        summary[name] = result
    return summary


def run(data):
    results = [evaluate_task(t) for t in data["tasks"]]
    groups = {}
    for name, ids in POPULATIONS.items():
        tasks = [t for t in results if t["id"] in ids]
        screening = data["screening"][name]
        if len(tasks) != screening["included"] or sum(screening.values()) != len(ids):
            raise ArithmeticError("screening totals disagree")
        summary = summarize(tasks)
        summary["screening"] = screening
        summary["with_exact"] = summarize([t for t in tasks if t["exact"]])
        summary["without_exact"] = summarize([t for t in tasks if not t["exact"]])
        groups[name] = summary
    return dict(experiment="MBPP public assertions, finite grammar, one reveal, one query",
                revision=REVISION, source_sha256=SOURCE_SHA, design_sha256=DESIGN_SHA,
                cases_sha256=CASES_SHA, groups=groups, tasks=results)


def verified(raw, digest, label):
    if sha256(raw).hexdigest() != digest:
        raise ValueError(f"{label} digest mismatch")
    return raw


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-from", type=Path, help="pinned original mbpp.jsonl or - for stdin")
    parser.add_argument("--check", action="store_true", help="verify without writing")
    args = parser.parse_args(argv)
    try:
        verified((DATA / "DESIGN.md").read_bytes(), DESIGN_SHA, "design")
        verified((DATA / "LICENSE").read_bytes(), LICENSE_SHA, "license")
        source = args.build_from
        cases = DATA / "cases.json"
        if source:
            raw = sys.stdin.buffer.read() if str(source) == "-" else source.read_bytes()
            rebuilt = verified(serialize(build(raw)), CASES_SHA, "rebuilt cases")
            if args.check:
                if cases.read_bytes() != rebuilt:
                    parser.error("saved cases differ from pinned source")
            else:
                cases.write_bytes(rebuilt)
        data = json.loads(verified(cases.read_bytes(), CASES_SHA, "cases"))
        payload = serialize(run(data))
        digest = sha256(payload).hexdigest()
        expected = (DATA / "report.sha256").read_text(encoding="ascii")
        if expected != f"{digest}  {OUT.relative_to(ROOT).as_posix()}\n":
            parser.error("replayed report checksum differs")
        if args.check:
            if OUT.exists() and OUT.read_bytes() != payload:
                parser.error("stored report differs from replay")
            if not OUT.exists():
                print("No saved report in this copy. Verified replay against report.sha256.")
                return
        else:
            OUT.parent.mkdir(parents=True, exist_ok=True)
            OUT.write_bytes(payload)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print("Verified" if args.check else "Wrote", OUT.relative_to(ROOT), digest)


if __name__ == "__main__":
    main()
