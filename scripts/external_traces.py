"""Offline exact replay on the anonymized test output partitions."""
from collections import Counter
from fractions import Fraction
from itertools import combinations
import json
from statistics import mean
from scripts import import_external_traces as src
from scripts import literal_control as lit


def load():
    tasks = []
    for i in range(10):
        raw = src.checked(src.ROOT / f'chunk_{i}.json',i)
        if raw['revision']!=src.REV or raw['path']!=src.FORMAT.format(i):
            raise ValueError('unexpected external data cohort')
        tasks.extend(raw['tasks'])
    if len(tasks)!=467 or len(set(t['task_hash'] for t in tasks))!=467:
        raise ValueError('incomplete or duplicate cohort')
    for task in tasks:
        if 'partitions' not in task:
            continue
        if (len(task['partitions'])+sum(task['rejected'].values())!=16
                or any(len(row)!=task['m'] or any(type(x)!=int or not 0<=x<=16 for x in row)
                       for row in task['partitions'])):
            raise ValueError('malformed partition')
    return tasks


def evaluate(tasks, size):
    rates = []
    counts = Counter()
    keys = ['natural','absent','present','uniform','ceiling']
    for idx,t in enumerate(tasks):
        m = t['m']
        if 'partitions' not in t or m < size+2:
            continue
        counts['eligible_shapes'] += 1
        vectors = {tuple(v) for v in t['partitions']}
        exact = (0,)*m in vectors
        all_rates = []
        for mask in combinations(range(m),size):
            counts['attempted_masks'] += 1
            free = [j for j in range(m) if j not in mask]
            wrong = tuple(tuple(row[j] for j in free) for row in vectors
                          if any(row) and all(row[j]==0 for j in mask))
            if not wrong:
                continue
            result = lit.compare(wrong,(0,)*len(free))
            result['natural'] = result['present' if exact else 'absent']
            all_rates.append(result)
            counts['masks'] += 1
            counts['singletons'] += len(wrong)==1
            counts['occurrences'] += len(wrong)
        if all_rates:
            rates.append(dict(index=idx,exact=exact,masks=len(all_rates),
                              **{k:mean(row[k] for row in all_rates) for k in keys}))
    return dict(visible=size,counts=dict(counts),masks=counts['masks'],tasks=len(rates),
                exact_tasks=sum(r['exact'] for r in rates),details=rates,
                **{k:mean(r[k] for r in rates) if rates else None for k in keys})


def run():
    records=load()
    eligible=[r for r in records if 'partitions' in r]
    return dict(tasks=len(records),shape_counts=dict(Counter(r.get('excluded','eligible') for r in records)),
                kept=sum(len(r['partitions']) for r in eligible),
                rejected=dict(sum((Counter(r['rejected']) for r in eligible),Counter())),
                one=evaluate(records,1),three=evaluate(records,3))


if __name__=='__main__':
    report=run()
    out=src.ROOT.parents[1]/'dist/study/external_traces.json'
    out.parent.mkdir(parents=True,exist_ok=True)
    out.write_text(json.dumps(report,default=str,indent=2)+'\n')
    for k in ['one','three']:
        report[k].pop('details')
    print(json.dumps(report,default=float,indent=2))
