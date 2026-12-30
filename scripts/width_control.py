"""All fixed-width slot subsets, separately within each five-route draw."""
from fractions import Fraction
from itertools import combinations
from statistics import mean
import json
from scripts import draw_stability as d, count_replay as cr
from scripts.derive_column_counts import errors, partitions
from ucode.composed_contracts import build_composed_tasks


def summarize(records, labels, families, size):
    tasks = {}
    subsets = 0
    for task, _, rows, _ in records:
        metrics = []
        for panel in combinations(rows, size):
            subsets += 1
            wrong = tuple(v for v in panel if v != labels[task])
            n, hits = errors(wrong, labels[task])
            indices = cr.freeze(partitions(panel))['gini']
            delta = (mean(Fraction(hits[i]) for i in indices) - Fraction(sum(hits),14))/2
            metrics.append((Fraction(n), delta, Fraction(len(set(panel)) == 1)))
        if metrics:
            tasks[task] = tuple(map(mean, zip(*metrics)))

    def gain(exclude=None):
        retained = [v for k,v in tasks.items() if families[k] != exclude]
        n = sum(v[0] for v in retained)
        return sum(v[1] for v in retained)/n if n else None

    return dict(eligible=len(tasks), excluded=len(records)-len(tasks), subsets=subsets,
                unanimous=mean(v[2] for v in tasks.values()) if tasks else None,
                gain=gain(), leave_family_out={k: gain(k) for k in sorted(set(families.values()))},
                by_task=tasks)


def calculate():
    s = d.replay.load_snapshot(d.SNAPSHOT, expected_sha256=d.FILE_SHA256)
    d.replay.validate_snapshot(s)
    labels = {r['task_id']: tuple(r['outputs'][d.replay.DOMAIN.index(x)]
                                  for x in d.replay.QUERY_INPUTS)
              for r in s['reference_labels']['tasks']}
    ids = sorted((t['task_id'],t['group_id']) for t in build_composed_tasks() if t['variant']=='sparse')
    families = {k: g for k,(_,g) in zip(d.replay.TASK_IDS, ids, strict=True)}
    return {name: {n: summarize(records, labels, families, n) for n in range(1,6)}
            for name,records in d.freeze_committees(s['selection']).items() if name != 'pooled'}


if __name__ == '__main__':
    target = d.OUTPUT.with_name('width_control.json')
    target.parent.mkdir(parents=True, exist_ok=True)
    report = calculate()
    target.write_text(json.dumps(report, indent=2, default=str) + '\n')
    for g,tables in report.items():
        for w,r in tables.items():
            values = [float(v) for v in r['leave_family_out'].values() if v is not None]
            print(g,w,r['eligible'],r['subsets'],float(r['unanimous'] or 0),float(r['gain'] or 0),
                  (min(values),max(values)) if values else None)
