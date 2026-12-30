"""Offline paired analysis of CodeContests and LiveCodeBench on fixed published traces."""
from collections import Counter
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import argparse

from scripts import import_benchmarks as src
from scripts import external_traces as prior
from scripts import voter_swap, swap_sensitivity

OUT = Path(__file__).resolve().parents[1]/'dist'/'study'/'benchmark_extension.json'


def load(model='Seed'):
    directory=src.directory(model)
    digests = json.loads((directory/'digests.json').read_text())
    if set(digests)!={src.name(m) for m in src.sources(model)}:
        raise ValueError('incomplete benchmark release')
    datasets = {name:[] for name in src.SIZES}
    for meta in src.sources(model):
        name = src.name(meta)
        payload = (directory/name).read_bytes()
        if sha256(payload).hexdigest()!=digests[name]:
            raise ValueError('unexpected partition digest')
        obj = json.loads(payload)
        if (obj['source']!=meta or obj['revision']!=src.cf.REV
                or obj['path']!=src.path_for(meta['dataset'],meta['chunk'],model)):
            raise ValueError('source mismatch')
        for t in obj['tasks']:
            for group in ([t,t['prefix']] if 'prefix' in t else [t]):
                if 'excluded' in group:
                    continue
                if (group['attempted']!=16 or len(group['partitions'])+sum(group['rejected'].values())!=16
                        or not 3<=group['m']<=8
                        or any(len(v)!=group['m'] or any(type(x)!=int or x<0 or x>16 for x in v)
                               for v in group['partitions'])):
                    raise ValueError('invalid matrix')
        datasets[meta['dataset']].extend(obj['tasks'])
    return datasets


def overlap(data, earlier):
    fields = ('task_hash','normalized','test_hash')
    totals = {k:Counter(t[k] for rows in data.values() for t in rows if k in t) for k in fields}
    reports, flags = {},{}
    for key,records in data.items():
        matches = {k:{i for i,t in enumerate(records) if k in t and totals[k][t[k]]>1}
                   for k in fields}
        matches['exact_codeforces'] = {i for i,t in enumerate(records) if t['task_hash'] in earlier}
        flags[key] = set.union(*matches.values())
        reports[key] = dict(flagged=len(flags[key]),**{k:len(v) for k,v in matches.items()})
    return reports, flags


def views(tasks,mode):
    if mode=='strict':
        return list(tasks)
    if mode=='prefix':
        return [t['prefix'] for t in tasks if 'prefix' in t]
    raise ValueError('unknown input frame')


def panels(tasks):
    for i,t in enumerate(tasks):
        if 'partitions' not in t:
            continue
        voters = sorted(set(map(tuple,t['partitions'])))
        for x in range(t['m']):
            wrong = tuple(v[:x]+v[x+1:] for v in voters if not v[x] and any(v))
            yield str(i),wrong,(0,)*(t['m']-1)


def insertion(tasks,visible):
    out = prior.evaluate(tasks,visible)
    diffs = [t['present']-t['absent'] for t in out['details']]
    if any(x<0 for x in diffs):
        raise AssertionError('insertion monotonicity violated')
    return dict(out,wins=sum(x>0 for x in diffs),ties=diffs.count(0),
                losses=sum(x<0 for x in diffs),
                gain=swap_sensitivity.summarize(diffs) if diffs else None)


def cohort(tasks):
    valid = [t for t in tasks if 'partitions' in t]
    paired = voter_swap.evaluate(panels(tasks))
    return dict(n=len(tasks), shapes=dict(Counter(t.get('excluded','aligned') for t in tasks)),
                complete_rows=sum(len(t['partitions']) for t in valid),
                rejected=dict(sum((Counter(t['rejected']) for t in valid),Counter())),
                one=insertion(tasks,1),three=insertion(tasks,3),swap=paired,
                effects=swap_sensitivity.analyze_group(paired['held_out']))


def summarize(datasets, earlier):
    audit,flags = overlap(datasets,earlier)
    results = {}
    for name,tasks in datasets.items():
        samples = {}
        for mode in ['strict','prefix']:
            rows = views(tasks,mode)
            primary = cohort(rows)
            unique = views([v for j,v in enumerate(tasks) if j not in flags[name]],mode)
            full = [t for t in rows if len(t.get('partitions',()))==16]
            samples[mode] = dict(primary=primary,all_16=cohort(full),
                                 nonoverlap=cohort(unique) if len(unique)!=len(rows) else 'identical')
        results[name] = dict(samples=samples,overlap=audit[name])
    return dict(revision=src.cf.REV,datasets=results)


def run(model='Seed'):
    result=summarize(load(model),{t['task_hash'] for t in prior.load()})
    return dict(result,model=model)


def percentage(v):
    return 'NA' if v is None else f'{100*float(Fraction(v)):.2f}'


def display(report):
    for name,entry in report['datasets'].items():
        print(name,entry['overlap'])
        for mode,analyses in entry['samples'].items():
            for label,c in analyses.items():
                if c=='identical':
                    continue
                print(mode,label,c['shapes'],c['complete_rows'],c['rejected'])
                for k in ['one','three']:
                    u=c[k]
                    print(k,u['tasks'],u['masks'],*[percentage(u[x]) for x in (
                        'uniform','natural','absent','present','ceiling')])
                if c['effects']['eligible']:
                    print('fixed',c['effects']['eligible'],*[percentage(c['effects'][k]['macro_mean'])
                          for k in ['common_member_gain','nonvoter_gain','member_minus_nonvoter']])


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model',choices=('Seed','DeepSeek'),default='Seed')
    parser.add_argument('--output',type=Path)
    parser.add_argument('--check',action='store_true')
    args=parser.parse_args()
    if args.output is None:
        args.output=OUT if args.model=='Seed' else OUT.with_name('benchmark_deepseek.json')
    result = run(args.model)
    raw = json.dumps(result,indent=2,sort_keys=True,default=str)+'\n'
    if args.check:
        if args.output.read_bytes()!=raw.encode("utf-8"):
            raise SystemExit('stored analysis differs')
    else:
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_bytes(raw.encode("utf-8"))
    display(result)
