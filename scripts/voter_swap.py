"""Equal-width replacement with either voting or nonvoting scored behaviors."""
from collections import Counter, defaultdict
from fractions import Fraction
from itertools import combinations
import json
from pathlib import Path
from statistics import mean

from scripts import literal_control as lit

ROOT = Path(__file__).resolve().parents[1]


def split(rows):
    return [len(rows)**2 - sum(n*n for n in Counter(c).values()) for c in zip(*rows)]


def rate(scores, hits, denominator):
    peak = max(scores)
    return Fraction(sum(h for h,s in zip(hits,scores) if s == peak),
                    denominator * scores.count(peak))


def compare(wrong, truth, held):
    """Average over the chosen swap and, if held, a distinct nonvoting target."""
    n = len(wrong)
    if (n < 2 + int(held) or not truth or truth in wrong or len(set(wrong)) != n or
            any(len(v) != len(truth) for v in wrong)):
        raise ValueError("need enough distinct wrong vectors on a common domain")
    scores = []
    for h in wrong if held else (None,):
        voters = tuple(v for v in wrong if v != h)
        d = len(voters)
        counts = [Counter(c) for c in zip(*voters)]
        gains = split(voters)
        for j in voters:
            # Removing j removes d-count(j) pairs. Adding truth then restores
            # d-1-count(truth)+I[j==truth] pairs, before doubling for Gini.
            swap = [p + 2*(c[a]-c[b]-int(a!=b)) for p,c,a,b in zip(gains,counts,j,truth)]
            common = [d-c[b]-int(a!=b) for c,a,b in zip(counts,j,truth)]
            hits = [int(a!=b) for a,b in zip(h,truth)] if held else common
            k = 1 if held else d-1
            values = (rate(gains,hits,k),rate(swap,hits,k),Fraction(sum(hits),k*len(truth)))
            if held:
                values += (rate(gains,common,d-1),rate(swap,common,d-1))
            scores.append(values)
    keys = ('wrong_vote','correct_vote','uniform')
    if held:
        keys += ('member_wrong_vote','member_correct_vote')
    return dict(zip(keys,map(mean,zip(*scores)),strict=True),ordered_choices=len(scores))


def controls():
    from scripts.run_composed_control import run_composed_control, DOMAIN, ANCHORS
    for task in run_composed_control()['intent_results']:
        def project(r):
            return tuple(y for x,y in zip(DOMAIN,r['output_vector_by_domain_order'])
                         if x not in ANCHORS)
        rows = [v for v in task['behavior_classes'] if v['passes_sparse_task']]
        truth, = (project(v) for v in rows if v['reference_equivalent'])
        yield task['task_ids']['sparse'],tuple(project(v) for v in rows if not v['reference_equivalent']),truth


def literal_cases():
    for task in lit.load_data()['tasks']:
        inputs, labels = zip(*task['cases'])
        wrong = lit.grammar(inputs,type(labels[0]) is bool) - {labels}
        for mask in combinations(range(len(inputs)),3):
            free = [i for i in range(len(inputs)) if i not in mask]
            rows = tuple(tuple(v[i] for i in free) for v in wrong if all(v[i]==labels[i] for i in mask))
            yield str(task['id']),rows,tuple(labels[i] for i in free)


def external_panels():
    from scripts.external_traces import load
    for i,t in enumerate(load()):
        if 'partitions' not in t:
            continue
        rows = set(map(tuple,t['partitions']))
        for j in range(t['m']):
            yield str(i),tuple(v[:j]+v[j+1:] for v in rows if not v[j] and any(v)),(0,)*(t['m']-1)


def evaluate(panels):
    grouped = defaultdict(list)
    total = 0
    all_tasks = set()
    for task,wrong,truth in panels:
        all_tasks.add(task)
        total += 1
        for held, mode in [(False,'retained'),(True,'held_out')]:
            if len(wrong) >= 2+held:
                grouped[mode,task].append(compare(wrong,truth,held))
    report = dict(tasks=len(all_tasks),panels=total)
    for mode in ['retained','held_out']:
        effects = {}
        for (arm,task),rows in sorted(grouped.items()):
            if mode != arm:
                continue
            metrics = [k for k in rows[0] if k != 'ordered_choices']
            effects[task] = {k:mean(r[k] for r in rows) for k in metrics}
            effects[task].update(masks=len(rows), choices=sum(r['ordered_choices'] for r in rows))
        if not effects:
            report[mode] = None
            continue
        deltas = [v['correct_vote']-v['wrong_vote'] for v in effects.values()]
        report[mode] = dict(eligible=len(effects), tasks=effects,
                            masks=sum(v['masks'] for v in effects.values()),
                            choices=sum(v['choices'] for v in effects.values()),
                            wins=sum(d>0 for d in deltas), ties=deltas.count(0),
                            losses=sum(d<0 for d in deltas),
                            **{k:mean(v[k] for v in effects.values())
                               for k in metrics})
    return report


def run(hosted=False):
    out = {'mutants':evaluate(controls()),'public_assertions':evaluate(literal_cases()),
           'external':evaluate(external_panels())}
    if hosted:
        from scripts import draw_stability as d
        s = d.replay.load_snapshot(d.SNAPSHOT, expected_sha256=d.FILE_SHA256)
        d.replay.validate_snapshot(s)
        ys = {r['task_id']:tuple(r['outputs'][d.replay.DOMAIN.index(x)] for x in d.replay.QUERY_INPUTS)
              for r in s['reference_labels']['tasks']}
        for name,records in d.freeze_committees(s['selection']).items():
            out[name] = evaluate((k,tuple(sorted(set(rows)-{ys[k]})),ys[k]) for k,_,rows,_ in records)
    return out


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hosted',action='store_true',help="also use the private local numeric snapshot")
    args = parser.parse_args()
    result = run(args.hosted)
    dest = ROOT/'dist/study'/('voter_swap.json' if args.hosted else 'voter_swap_controls.json')
    dest.parent.mkdir(exist_ok=True, parents=True)
    dest.write_text(json.dumps(result,indent=2,default=str)+'\n')
    for name, rec in result.items():
        for arm in ('retained','held_out'):
            print(name,arm,{k:round(float(v),5) for k,v in (rec[arm] or {}).items() if k!='tasks'})
