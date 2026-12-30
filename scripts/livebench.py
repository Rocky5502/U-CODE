"""Matched cross-model test selection on LiveBench, with widths and runs kept distinct."""
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import permutations
import argparse
import csv
import io
import json

from scripts import benchmark_extension as old
from scripts import external_traces, livebench_import as imp, model_sweep as sweep
from scripts import common_support as shared, position_study as pos
from scripts.check_position_study import recompute, check_frame

OUTPUT=pos.OUT.with_name('livebench.json')
ROOT=imp.ROOT
MODELS=imp.base.MODELS
DIGEST='cc1b1fb1655a06e0c487a3e413b075e3f5bf62ba7320db0357e14e38cf5782ef'
ARMS=('observed','removed','inserted')


def prior():
    earlier={key:set() for key in ('task_hash','normalized','test_hash')}
    previous=old.load('Seed')
    for group in [*previous.values(),external_traces.load()]:
        for r in group:
            for key in earlier:
                if key in r:
                    earlier[key].add(r[key])
    joint={(r['task_hash'],r['normalized'],r['test_hash'])
           for r in previous['LiveCodeBench'] if 'test_hash' in r}
    return earlier,joint


def index(rows,earlier):
    earlier,joint=earlier
    joint_matches=0
    names=Counter(r['data']['task_hash'] for r in rows)
    groups={'full':{},'prefix':{}}
    diag=Counter()
    total=0
    for row in rows:
        t=row['data']
        sweep.validate_record(t,row)
        total+=t['attempted']
        joint_matches+=int((t['task_hash'],t['normalized'],t.get('test_hash')) in joint)
        if names[t['task_hash']]!=1:
            diag['nonunique']+=1
            continue
        if any(t.get(k) in vals for k,vals in earlier.items()):
            diag['prior_match']+=1
            continue
        if 'partitions' in t:
            group='full'
            matrix=t
        elif 'prefix' in t:
            group='prefix'
            matrix=t['prefix']
        else:
            diag[t['excluded']]+=1
            continue
        key=(t['task_hash'],t['test_hash'],row['order'],matrix['m'])
        groups[group][key]=dict(m=matrix['m'],partitions=matrix['partitions'])
    counts={g:dict(tasks=len(items),slots=16*len(items),
              retained=sum(len(m['partitions']) for m in items.values()),
              empty=sum(not m['partitions'] for m in items.values()),
              widths=dict(Counter(str(m['m']) for m in items.values()))) for g,items in groups.items()}
    if len(rows)!=sum(len(x) for x in groups.values())+sum(diag.values()):
        raise ValueError('unaccounted LiveBench task')
    return groups,dict(tasks=len(rows),slots=total,excluded=dict(diag),
                       distinct_questions=len(names),joint_livecodebench=joint_matches,
                       multiplicities=dict(Counter(map(str,names.values()))),**counts)


def score(groups):
    """Combine width strata by contributing problems. The fitted ceiling can use all labels."""
    entries=[]
    for width,paired in sorted(groups.items()):
        x=pos.analysis(paired,1)
        check_frame(recompute(paired,1),json.loads(json.dumps(x,default=str)))
        entries.append((width,x))
    n=sum(x['tasks'] for _,x in entries)
    rates={m:sum(x['tasks']*x['rates'][m] for _,x in entries if x['tasks'])/n if n else None
           for m in ('gini','uniform','learned','oracle','entropy')}
    return dict(tasks=n,masks=sum(x['masks'] for _,x in entries),rates=rates,
                widths={str(w):x['tasks'] for w,x in entries},
                gini_minus_oracle=rates['gini']-rates['oracle'] if n else None,
                gini_minus_uniform=rates['gini']-rates['uniform'] if n else None)


def frame(indexes):
    pairs={}
    matched=set.intersection(*(set(p) for p in indexes.values()))
    same=defaultdict(dict)
    for key in sorted(matched):
        same[key[-1]][key[0]]={m:indexes[m][key] for m in MODELS}
    for a,b in permutations(MODELS,2):
        groups=defaultdict(list)
        for key in sorted(set(indexes[a])&set(indexes[b])):
            groups[key[-1]].append((key[0],indexes[a][key],indexes[b][key]))
        pairs[a+'_to_'+b]=dict(matched=sum(map(len,groups.values())),**score(groups))
    by_width={str(w):shared.analyze(rows) for w,rows in same.items()}
    n=sum(v['tasks'] for v in by_width.values())
    rates={k:sum(x['rates'][k]*x['tasks'] for x in by_width.values() if x['tasks'])/n
           if n else None for k in shared.METHODS}
    gains={k:rates[k]-rates['oracle'] if n else None for k in ARMS}
    return dict(directions=pairs,matched=len(matched),tasks=n,masks=sum(x['masks'] for x in by_width.values()),
                rates=rates,vs_position=gains,by_width=by_width)


def load():
    raw=(ROOT/'livebench.json').read_bytes()
    if sha256(raw).hexdigest()!=DIGEST:
        raise ValueError('unrecognized LiveBench reduction')
    if len(imp.inventory())!=45:
        raise ValueError('wrong inventory size')
    data=json.loads(raw)
    if data['inventory']!=imp.PIN or sorted(data['runs'])!=['0','1','2']:
        raise ValueError('unrecognized LiveBench inputs')
    earlier=prior()
    for run,models in data['runs'].items():
        if set(models)!=set(MODELS):
            raise ValueError('incomplete model set')
        by_model={}
        counts={}
        for name,rows in models.items():
            if len(rows)!=128:
                raise ValueError('unexpected row count')
            by_model[name],counts[name]=index(rows,earlier)
        yield run,by_model,counts


def run():
    report={}
    for run_id,models,counts in load():
        report[run_id]=dict(counts=counts)
        for kind in ('prefix','full'):
            report[run_id][kind]=frame({k:v[kind] for k,v in models.items()})
    return report


def rows(result):
    for run_id,doc in sorted(result.items()):
        for kind in ('prefix','full'):
            frame=doc[kind]
            for pair,v in frame['directions'].items():
                yield dict(run=run_id,frame=kind,pair=pair,matched=v['matched'],tasks=v['tasks'],
                           masks=v['masks'],**{k+'_pct':pos.pct(x) for k,x in v['rates'].items()},
                           vs_position_pp=pos.pct(v['gini_minus_oracle']),
                           vs_uniform_pp=pos.pct(v['gini_minus_uniform']))


def write(result,check=False):
    lines=list(rows(result))
    buf=io.StringIO()
    writer=csv.DictWriter(buf,fieldnames=list(lines[0]),lineterminator='\n')
    writer.writeheader()
    writer.writerows(lines)
    exact=json.dumps(result,sort_keys=True,default=str,indent=2)+'\n'
    for file,content in [(OUTPUT,exact),(OUTPUT.with_suffix('.csv'),buf.getvalue())]:
        if check:
            if file.read_bytes()!=content.encode():
                raise ValueError('changed LiveBench report')
        else:
            file.parent.mkdir(parents=True,exist_ok=True)
            file.write_bytes(content.encode())
    for run_id,v in result.items():
        for kind in ('prefix','full'):
            z=v[kind]
            print(run_id,kind,z['matched'],z['tasks'],z['masks'],
                  {k:pos.pct(x) for k,x in z['vs_position'].items()})


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--check',action='store_true')
    write(run(),p.parse_args().check)
