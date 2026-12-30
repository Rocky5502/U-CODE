"""Reproduce the post hoc HumanEval control on inert literal test pairs."""
from __future__ import annotations

import argparse
import ast
from collections import Counter
from fractions import Fraction
import gzip
import hashlib
from itertools import combinations
import json
import operator
from pathlib import Path
from statistics import mean

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "literal_control"
REVISION = "b9453e8f1865df0a0057a1383767caa400acfbcf"
SOURCE_SHA = "b796127e635a67f93fb35c04f4cb03cf06f38c8072ee7cee8833d7bee06979ef"
RESERVED = {5, 6, 7, 8, 12, 14, 15, 18, 26, 29, 33, 37, 40, 43, 48, 56, 58, 62}


def extract(source):
    """Only direct, typed equalities in the body of check(candidate)."""
    cases = {}
    for node in ast.parse(source).body:
        if not isinstance(node, ast.FunctionDef) or node.name != "check":
            continue
        for statement in node.body:
            if not isinstance(statement, ast.Assert):
                continue
            expr = statement.test
            if (not isinstance(expr, ast.Compare) or len(expr.ops) != 1
                    or not isinstance(expr.ops[0], ast.Eq)):
                continue
            call = expr.left
            if (not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name)
                    or call.func.id != "candidate" or not call.args or call.keywords):
                continue
            try:
                args = [ast.literal_eval(arg) for arg in call.args]
                y = ast.literal_eval(expr.comparators[0])
            except (SyntaxError, ValueError, TypeError):
                continue
            if type(y) not in (bool, int) or not all(
                type(x) in (int, str) or (type(x) is list and all(type(t) is int for t in x))
                for x in args
            ):
                continue
            key = json.dumps(args)
            if key in cases and (cases[key][1] != y or type(cases[key][1]) != type(y)):
                raise ValueError("conflicting expected outputs")
            cases[key] = (args, y)
    return list(cases.values())


def build(source):
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SOURCE_SHA:
        raise ValueError("incorrect HumanEval source digest")
    tasks = []
    exclusions = Counter()
    records = [json.loads(line) for line in gzip.decompress(raw).splitlines()]
    if sorted(r['task_id'] for r in records) != sorted(f'HumanEval/{i}' for i in range(164)):
        raise ValueError("unexpected task set")
    for r in records:
        uid = int(r['task_id'].split('/')[1])
        if uid in RESERVED:
            exclusions['reserved'] += 1
            continue
        cases = extract(r['test'])
        if len(cases) < 5:
            exclusions['fewer_than_five'] += 1
        elif len({(tuple(map(type, args)), type(y)) for args, y in cases}) != 1:
            exclusions['mixed_signatures'] += 1
        else:
            tasks.append(dict(id=uid, cases=cases))
    return dict(source_sha256=SOURCE_SHA, revision=REVISION, exclusions=exclusions, tasks=tasks)


def load_data():
    data = json.loads((DATA / 'cases.json').read_text(encoding='utf-8'))
    if data["source_sha256"] != SOURCE_SHA or data["revision"] != REVISION:
        raise ValueError("incorrect dataset version")
    return data


def features(args):
    out = [-1, 0, 1, 2]
    for x in args:
        if type(x) is int:
            out.extend([x, abs(x), x % 2, x // 2, len(str(abs(x)))])
        else:
            seq = list(map(ord, x)) if type(x) is str else x
            out.extend([len(seq), len(set(seq)), sum(seq), min(seq, default=0),
                        max(seq, default=0), seq[0] if seq else 0, seq[-1] if seq else 0,
                        sum(z > 0 for z in seq), sum(z % 2 for z in seq)])
    return out


def grammar(inputs, boolean):
    """Fixed straight-line expressions over input features. No expected values."""
    columns = set(zip(*(features(args) for args in inputs)))
    ops = (operator.lt, operator.eq, operator.le) if boolean else (
        operator.add, operator.sub, operator.mul, min, max)
    return {tuple(map(op, a, b)) for a in columns for b in columns for op in ops}


def choose(rows):
    """Indices of all maximum pair splits, including ties at zero."""
    scores = [len(rows)**2 - sum(n*n for n in Counter(col).values()) for col in zip(*rows)]
    peak = max(scores)
    return tuple(i for i, s in enumerate(scores) if s == peak)


def compare(wrong, truth):
    if not wrong or not truth or truth in wrong or len(wrong) != len(set(wrong)):
        raise ValueError("expected distinct wrong rows and one target")
    if any(len(row) != len(truth) for row in wrong):
        raise ValueError("domain mismatch")
    before, after = choose(wrong), choose(wrong + (truth,))
    errors = [sum(row[i] != y for row in wrong) for i, y in enumerate(truth)]

    def detection(indices):
        return Fraction(sum(errors[i] for i in indices), len(indices)*len(wrong))

    return dict(uniform=detection(range(len(truth))), absent=detection(before),
                present=detection(after), ceiling=Fraction(max(errors), len(wrong)))


def evaluate_task(task, size=3):
    inputs, labels = zip(*task['cases'])
    vectors = grammar(inputs, type(labels[0]) is bool)
    wrong = sorted(vectors - {labels})
    panels = []
    masks = 0
    for mask in combinations(range(len(inputs)), size):
        masks += 1
        omitted = [i for i in range(len(inputs)) if i not in mask]
        survivors = tuple(tuple(row[i] for i in omitted)
                          for row in wrong if all(row[i] == labels[i] for i in mask))
        if survivors:
            rates = compare(survivors, tuple(labels[i] for i in omitted))
            if rates['present'] < rates['absent']:
                raise AssertionError("insertion decreased detection")
            panels.append(dict(visible=mask, wrong=len(survivors), **rates))
    return dict(id=task['id'], cases=len(inputs), masks=masks, vectors=len(vectors),
                exact=labels in vectors, panels=panels)


def summarize(tasks):
    eligible = [t for t in tasks if t['panels']]
    panels = [p for t in eligible for p in t['panels']]
    out = dict(tasks=len(tasks), cases=sum(t['cases'] for t in tasks),
               masks=sum(t['masks'] for t in tasks), with_exact=sum(t['exact'] for t in tasks),
               contributing=len(eligible), panels=len(panels), wrong=sum(p['wrong'] for p in panels),
               singletons=sum(p['wrong'] == 1 for p in panels),
               strict=sum(p['present'] > p['absent'] for p in panels))
    if eligible:
        for key in ('uniform', 'absent', 'present', 'ceiling'):
            out[key] = mean(mean(p[key] for p in t['panels']) for t in eligible)
        gaps = [mean(p['absent'] - p['uniform'] for p in t['panels']) for t in eligible]
        out.update(wins=sum(g > 0 for g in gaps), losses=sum(g < 0 for g in gaps),
                   ties=sum(g == 0 for g in gaps))
    return out


def run():
    tasks = [evaluate_task(t) for t in load_data()['tasks']]
    diverse = [dict(t, panels=[p for p in t['panels'] if p['wrong'] > 1]) for t in tasks]
    return dict(all_masks=summarize(tasks), multiple_survivors=summarize(diverse), tasks=tasks)


def save(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, default=str, sort_keys=True, indent=2) + '\n',
                    encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build-from', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.build_from:
        save(DATA / 'cases.json', build(args.build_from))
    result = run()
    if args.output:
        save(args.output, result)
    for name in ('all_masks', 'multiple_survivors'):
        print(name, {k: float(v) if isinstance(v, Fraction) else v for k,v in result[name].items()})
