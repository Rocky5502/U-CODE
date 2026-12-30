"""Measure agreement-based test selection against an exact position-only ceiling."""
import argparse
from collections import Counter
import csv
from fractions import Fraction as F
from itertools import combinations
import io
import json
from math import prod
from statistics import mean
from scripts import benchmark_extension as study, benchmark_order as audit
from scripts import transfer_benchmarks as transfer
from scripts.swap_sensitivity import summarize

OUT=study.OUT.with_name('position_study.json')
METHODS=('uniform','first','last','learned','oracle','gini','entropy','least_confidence',
         'distinct','worst_tie','best_tie','ceiling')


def maximum(values):
    best=max(values.values())
    return tuple(j for j,v in values.items() if v==best)


def choices(source,visible):
    """Filter on the visible answers. Use only equality on every remaining input."""
    free=[j for j in range(source['m']) if j not in visible]
    voters={tuple(row[j] for j in free) for row in source['partitions']
            if all(row[j]==0 for j in visible)}
    if not voters:
        return None
    counts={j:tuple(Counter(column).values()) for j,column in zip(free,zip(*voters),strict=True)}
    # Max entropy at fixed size is equivalent to min product n_i^n_i, with exact ties.
    scores={'gini':lambda c:-sum(n*n for n in c),
            'least_confidence':lambda c:-max(c),
            'entropy':lambda c:-prod(n**n for n in c),
            'distinct':len}
    return {name:maximum({j:f(v) for j,v in counts.items()}) for name,f in scores.items()}


def masks(source,target,size):
    m=source['m']
    if target['m']!=m or not 1<=size<=m-2:
        raise ValueError('visible set must leave at least two aligned inputs')
    for visible in combinations(range(m),size):
        policy=choices(source,visible)
        if not policy:
            continue
        wrong={tuple(v) for v in target['partitions'] if any(v) and all(v[x]==0 for x in visible)}
        if not wrong:
            continue
        rewards={j:F(sum(v[j]!=0 for v in wrong),len(wrong))
                 for j in range(m) if j not in visible}
        yield visible,policy,rewards


def analysis(paired,size):
    by_task={}
    totals={}
    for key,source,target in paired:
        entries=list(masks(source,target,size))
        if not entries:
            continue
        if key in by_task:
            raise ValueError('duplicate question')
        by_task[key]=entries
        for v,_,rewards in entries:
            col=totals.setdefault(v,Counter())
            for j,x in rewards.items():
                col[j]+=x/len(entries)
    n=len(by_task)
    if n==0:
        return dict(tasks=0,masks=0,rates={k:None for k in METHODS},
                    details={},differences={},oracle_actions={},refitted_deletion_range=None)
    oracle={v:maximum(c) for v,c in totals.items()}
    best_total=sum(max(c.values()) for c in totals.values())
    detail={}
    refitted=[]
    for key,entries in by_task.items():
        out=Counter()
        deletion=best_total
        for v,policies,rewards in entries:
            train={j:totals[v][j]-x/len(entries) for j,x in rewards.items()}
            deletion+=max(train.values())-max(totals[v].values())
            actions=dict(policies,uniform=tuple(rewards),first=(min(rewards),),last=(max(rewards),),
                         learned=maximum(train),oracle=oracle[v])
            for name,selected in actions.items():
                out[name]+=mean(rewards[j] for j in selected)
            out['worst_tie']+=min(rewards[j] for j in policies['gini'])
            out['best_tie']+=max(rewards[j] for j in policies['gini'])
            out['ceiling']+=max(rewards.values())
        detail[key]=dict(masks=len(entries),**{k:out[k]/len(entries) for k in METHODS})
        if n>1:
            refitted.append(-deletion)
    rate={k:mean(v[k] for v in detail.values()) for k in METHODS}
    if rate['oracle']!=best_total/n or rate['oracle']<max(rate[k] for k in ('uniform','first','last')):
        raise AssertionError('position ceiling mismatch')
    if refitted:
        vals=[(rate['gini']*n-d['gini']+shift)/(n-1)
              for d,shift in zip(detail.values(),refitted,strict=True)]
        bounds=dict(min=min(vals),max=max(vals))
    else:
        bounds=None
    diffs={k:summarize([d['gini']-d[k] for d in detail.values()]) for k in METHODS if k!='gini'}
    return dict(tasks=n,masks=sum(d['masks'] for d in detail.values()),rates=rate,details=detail,
                differences=diffs,refitted_deletion_range=bounds,
                oracle_actions={','.join(map(str,v)):list(js) for v,js in sorted(oracle.items())})


def sets():
    a,b=(study.load(m) for m in audit.MODELS)
    order=audit.load()
    for name in a:
        pairs=transfer.pair(a[name],b[name],order['Seed'][name],order['DeepSeek'][name])
        yield name,'Seed_to_DeepSeek',pairs
        yield name,'DeepSeek_to_Seed',[(q,y,x) for q,x,y in pairs]


def run():
    result={}
    for name,direction,paired in sets():
        result.setdefault(name,{})[direction]={str(k):analysis(paired,k) for k in (1,3)}
    return result


def pct(v):
    return '' if v is None else f'{100*float(v):.6f}'


def rows(data):
    for name,directions in data.items():
        for direction,frames in directions.items():
            for size,s in frames.items():
                values=dict(dataset=name,direction=direction,visible=size,tasks=s['tasks'],masks=s['masks'])
                values.update({k+'_pct':pct(s['rates'][k]) for k in METHODS})
                for key in METHODS:
                    if key=='gini':
                        continue
                    d=s['differences'].get(key,{})
                    values['gini_minus_'+key+'_pp']=pct(d.get('macro_mean'))
                    for k in ['positive','tied','negative']:
                        values[key+'_'+k]=d.get(k,'')
                for bound in ['min','max']:
                    values['refitted_loo_'+bound+'_pp']=pct((s['refitted_deletion_range'] or {}).get(bound))
                yield values


def write(report,check):
    lines=list(rows(report))
    buf=io.StringIO()
    writer=csv.DictWriter(buf,fieldnames=list(lines[0]),lineterminator='\n')
    writer.writeheader()
    writer.writerows(lines)
    for path,text in [(OUT,json.dumps(report,sort_keys=True,indent=2,default=str)+'\n'),
                      (OUT.with_suffix('.csv'),buf.getvalue())]:
        if check:
            if path.read_bytes()!=text.encode():
                raise ValueError('position report differs')
        else:
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(text.encode())
    for line in lines:
        print(*(line[k] for k in ('dataset','direction','visible','tasks','masks','gini_pct',
              'first_pct','last_pct','learned_pct','oracle_pct','gini_minus_oracle_pp',
              'refitted_loo_min_pp','refitted_loo_max_pp')))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check',action='store_true')
    write(run(),parser.parse_args().check)
