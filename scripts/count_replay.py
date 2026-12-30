"""One-query score reconstruction from per-column counts only."""
from fractions import Fraction
from math import prod
from pathlib import Path
import json

DATA = Path(__file__).resolve().parents[1] / "data" / "column_counts.json"


def load():
    return json.loads(DATA.read_text())


def freeze(columns):
    if not columns:
        return {}
    n = sum(columns[0])
    if (not n or len(columns) != 14 or any(
        sum(c) != n or not all(type(a) is int and a > 0 for a in c) for c in columns
    )):
        raise ValueError("invalid vote partition")
    choices = {'uniform': tuple(range(14))}
    for name, cost in (('gini', lambda c: sum(a*a for a in c)),
                       ('entropy', lambda c: prod(a**a for a in c)),
                       ('least_confidence', max)):
        scores = list(map(cost, columns))
        choices[name] = tuple(i for i, x in enumerate(scores) if x == min(scores))
    choices['first'] = choices['gini'][:1]
    choices['fallback'] = choices['uniform'] if all(len(c)==1 for c in columns) else choices['first']
    return choices


def score(tasks, arm, unit):
    total = 0
    hits = {}
    for task in tasks:
        plan = freeze(task['votes'][arm])
        count, by_column = task[unit]
        if (len(by_column) != 14 or (count and not plan)
                or any(not 0 <= h <= count for h in by_column)):
            raise ValueError('invalid mismatch counts')
        if not count:
            continue
        total += count
        for name, indices in plan.items():
            d = Fraction(sum(by_column[i] for i in indices), len(indices))
            hits[name] = hits.get(name, 0) + d
        hits['ceiling'] = hits.get('ceiling', 0) + max(by_column)
    if not total:
        return {'denominator': 0}
    hits['guarded'] = (hits['gini'] + hits['uniform']) / 2
    return dict(denominator=total, **{k: Fraction(v, total) for k,v in hits.items()})


def run():
    return {group: {arm: {unit: score(tasks, arm, unit) for unit in ('behaviors','responses')}
                    for arm in ('natural','absent','present')}
            for group,tasks in load().items()}


if __name__ == '__main__':
    print(json.dumps(run(), default=str, indent=2))
