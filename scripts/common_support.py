"""Compare five source panels and targets on exactly the same problems and masks."""
import argparse
from collections import Counter, defaultdict
from fractions import Fraction as F
from itertools import combinations
import json
from pathlib import Path
from statistics import mean
from scripts.position_study import maximum

OUT=Path(__file__).resolve().parents[1]/'dist'/'study'/'common_support.json'
METHODS=('uniform','learned','oracle','observed','removed','inserted','member_before','member_after')


def intersection(directions):
    """Refuse inconsistencies even if all the other model pairs agree."""
    aligned, common = {}, None
    for source, row in directions.items():
        if set(row)!=set(directions)-{source}:
            raise ValueError('need all directions')
        for target, pairs in row.items():
            seen=set()
            for key,a,b in pairs:
                if key in seen:
                    raise ValueError('duplicate problem')
                seen.add(key)
                for name,panel in ((source,a),(target,b)):
                    prev=aligned.setdefault(key,{}).setdefault(name,panel)
                    if prev!=panel:
                        raise ValueError('different rows for one problem and model')
            common=seen if common is None else common & seen
    return {key:aligned[key] for key in sorted(common or ())}


def frame(task,i):
    """Return per-target means over all other sources for one common visible index."""
    n=next(iter(task.values()))['m']
    free=[j for j in range(n) if j!=i]
    zero=(0,)*n
    actions, rewards={},{}
    for name,panel in task.items():
        if panel['m']!=n:
            raise ValueError('inconsistent positions')
        survivors={tuple(r) for r in panel['partitions'] if r[i]==0}
        wrong=survivors-{zero}
        if not wrong:
            return None
        rewards[name]={j:F(sum(r[j]!=0 for r in wrong),len(wrong)) for j in free}

        def vote(voters):
            return maximum({j:sum(a[j]!=b[j] for a,b in combinations(voters,2)) for j in free})
        actions[name]=dict(observed=vote(survivors),removed=vote(wrong),
                           inserted=vote(wrong|{zero}))
    result={}
    for target,score in rewards.items():
        def rate(name,method):
            return mean(score[j] for j in actions[name][method])
        before,after=rate(target,'removed'),rate(target,'inserted')
        if after<before:
            raise AssertionError('insertion decreased member detection')
        result[target]=dict(reward=score,member_before=before,member_after=after,
                            uniform=mean(score.values()))
        for method in ('observed','removed','inserted'):
            result[target][method]=mean(rate(s,method) for s in task if s!=target)
    return result


def analyze(rows):
    tasks={}
    totals=defaultdict(Counter)
    for q,task in rows.items():
        frames={i:v for i in range(next(iter(task.values()))['m']) if (v:=frame(task,i))}
        if not frames:
            continue
        tasks[q]=frames
        for i,targets in frames.items():
            for target,item in targets.items():
                for j,x in item['reward'].items():
                    totals[i,target][j]+=x/len(frames)
    n=len(tasks)
    counts=dict(tasks=n,aligned=len(rows),masks=sum(map(len,tasks.values())))
    if n==0:
        return dict(**counts,rates=None,deletion=None,details={})
    names=set(next(iter(next(iter(tasks.values())).values())))
    best=sum(max(v.values()) for v in totals.values())
    details={}
    oracles={}
    for q,frames in tasks.items():
        after=best
        for i,targets in frames.items():
            if set(targets)!=names:
                raise ValueError('missing model')
            for target,item in targets.items():
                train=totals[i,target]
                reward=item['reward']
                loo={j:train[j]-x/len(frames) for j,x in reward.items()}
                item['oracle']=mean(reward[j] for j in maximum(train))
                item['learned']=mean(reward[j] for j in maximum(loo))
                after+=max(loo.values())-max(train.values())
        details[q]={method:mean(item[method] for targets in frames.values()
                     for item in targets.values()) for method in METHODS}
        oracles[q]=after/len(names)
    rates={method:mean(item[method] for item in details.values()) for method in METHODS}
    if rates['oracle']!=best/(n*len(names)) or rates['oracle']<rates['uniform']:
        raise AssertionError('unattainable position score')
    ranges={}
    for arm in ('observed','removed','inserted'):
        gains=[(n*rates[arm]-item[arm]-oracles[q])/(n-1)
               for q,item in details.items() if n>1]
        ranges[arm]=[min(gains),max(gains)] if gains else None
    effects={}
    for left,right in [('inserted','removed'),('observed','oracle'),('member_after','member_before'),
                       ('removed','oracle'),('inserted','oracle')]:
        delta=[item[left]-item[right] for item in details.values()]
        effects[left+'_minus_'+right]=dict(mean=mean(delta),positive=sum(x>0 for x in delta),
              tied=delta.count(0),negative=sum(x<0 for x in delta))
    return dict(**counts,rates=rates,effects=effects,details=details,
                deletion=ranges['observed'],refitted_ranges=ranges)


def run():
    from scripts.model_sweep import sets
    grouped={}
    for dataset,source,target,pairs in sets():
        row=grouped.setdefault(dataset,{}).setdefault(source,{})
        if target in row:
            raise ValueError('duplicate pair')
        row[target]=pairs
    if len(grouped)!=2 or any(len(v)!=5 for v in grouped.values()):
        raise ValueError('expected two datasets and five models')
    return {key:analyze(intersection(x)) for key,x in grouped.items()}


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--check',action='store_true')
    data=run()
    text=json.dumps(data,sort_keys=True,default=str,indent=2)+'\n'
    if p.parse_args().check:
        if text.encode()!=OUT.read_bytes():
            raise ValueError('incorrect common support report')
    else:
        OUT.parent.mkdir(exist_ok=True,parents=True)
        OUT.write_bytes(text.encode())
    for name,v in data.items():
        print(name,v['aligned'],v['tasks'],v['masks'])
        if v['rates']:
            print({k:round(float(x)*100,3) for k,x in v['rates'].items()})
            print({k:(s['positive'],s['tied'],s['negative']) for k,s in v['effects'].items()})
            print('deletion', [round(float(x)*100,3) for x in v['deletion'] or []])
