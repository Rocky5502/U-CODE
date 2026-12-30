"""Sensitivity to small committees and target detection from original votes."""
import argparse
import csv
import io
import json
from collections import defaultdict
from fractions import Fraction
from statistics import mean
from scripts import benchmark_extension as be
from scripts import benchmark_order as audit
from scripts import transfer_benchmarks as cross
from scripts import voter_swap
from scripts.literal_control import compare
from scripts.swap_sensitivity import summarize

OUT=be.OUT.with_name('benchmark_controls.json')


def collapse(groups,fields,pairs):
    rows={key:{k:mean(r[k] for r in masks) for k in fields}
          for key,masks in groups.items() if masks}
    sums={k:mean(r[k] for r in rows.values()) if rows else None for k in fields}
    for name,a,b in pairs:
        sums[name]=summarize([r[a]-r[b] for r in rows.values()]) if rows else None
    return dict(tasks=len(rows),masks=sum(len(g) for g in groups.values()),details=rows,**sums)


def width(tasks):
    groups={k:defaultdict(list) for k in ('two','wider','multiple')}
    for key,wrong,truth in be.panels(tasks):
        if len(wrong)>=2:
            groups['multiple'][key].append(compare(wrong,truth))
        if len(wrong)<3:
            continue
        result=voter_swap.compare(wrong,truth,True)
        if len(wrong)==3 and result['member_correct_vote']!=1:
            raise ValueError('one common voter must be exposed')
        groups['two' if len(wrong)==3 else 'wider'][key].append(
            dict(member_before=result['member_wrong_vote'],member_after=result['member_correct_vote'],
                 held_before=result['wrong_vote'],held_after=result['correct_vote']))
    multiple=collapse(groups.pop('multiple'),('uniform','absent','present'),
                      [('insertion','present','absent')])
    swaps={k:collapse(data,('member_before','member_after','held_before','held_after'),
                      [('member_gain','member_after','member_before'),
                       ('held_gain','held_after','held_before')]) for k,data in groups.items()}
    return dict(multiple=multiple,**swaps)


def freeze(source,visible):
    """Choose a test from the unlabelled committee, using only the visible pass condition."""
    voters=sorted({tuple(r[:visible]+r[visible+1:]) for r in source['partitions'] if r[visible]==0})
    if not voters:
        return (),()
    scores=voter_swap.split(voters)
    peak=max(scores)
    return voters,tuple(i for i,x in enumerate(scores) if x==peak)


def estimate(targets,chosen):
    width=len(targets[0])
    return dict(uniform=Fraction(sum(x!=0 for t in targets for x in t),len(targets)*width),
                natural=Fraction(sum(t[k]!=0 for t in targets for k in chosen),
                                 len(targets)*len(chosen)))


def natural(paired):
    data={k:defaultdict(list) for k in ('nonempty','all','same_masks','disjoint')}
    for key,src,dst in paired:
        if src['m']!=dst['m'] or src['m']<3:
            raise ValueError('incompatible inputs')
        for x in range(src['m']):
            voters,choices=freeze(src,x)
            if not voters:
                continue
            targets=cross.survivors(dst,x)
            if not targets:
                continue
            observed=estimate(targets,choices)
            data['nonempty'][key].append(observed)
            wrong=[v for v in voters if any(v)]
            if len(wrong)<2:
                continue
            data['all'][key].append(observed)
            seen={cross.support(v) for v in wrong}
            outside=[v for v in targets if cross.support(v) not in seen]
            if outside:
                data['same_masks'][key].append(observed)
                data['disjoint'][key].append(estimate(outside,choices))
    return {name:collapse(groups,('uniform','natural'),[('gain','natural','uniform')])
            for name,groups in data.items()}


def run():
    data={model:be.load(model) for model in audit.MODELS}
    orders=audit.load()
    by_dataset={}
    for name in be.src.SIZES:
        rows=[data[m][name] for m in audit.MODELS]
        paired=cross.pair(*rows,*(orders[m][name] for m in audit.MODELS))
        by_dataset[name]=dict(
            width={m:width(be.views(data[m][name],'prefix')) for m in audit.MODELS},
            natural={'Seed_to_DeepSeek':natural(paired),
                     'DeepSeek_to_Seed':natural([(k,b,a) for k,a,b in paired])})
    return by_dataset


def natural_csv(report):
    stream=io.StringIO()
    writer=csv.writer(stream,lineterminator='\n')
    writer.writerow(['dataset','direction','scope','tasks','masks','uniform_pct','natural_pct',
                     'gain_pp','improved','tied','worse','loo_min_pp','loo_max_pp'])
    def pct(value):
        return '' if value is None else f'{100*float(value):.6f}'
    for name,bench in report.items():
        for direction,cohorts in bench['natural'].items():
            for scope,stats in cohorts.items():
                effect=stats['gain'] or {}
                limits=effect.get('leave_one_task_out_mean') or {}
                writer.writerow([name,direction,scope,stats['tasks'],stats['masks'],
                                 pct(stats['uniform']),pct(stats['natural']),pct(effect.get('macro_mean')),
                                 *(effect.get(k,'') for k in ('positive','tied','negative')),
                                 pct(limits.get('min')),pct(limits.get('max'))])
    return stream.getvalue()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check',action='store_true')
    args=parser.parse_args()
    report=run()
    raw=json.dumps(report,sort_keys=True,indent=2,default=str)+'\n'
    for path,content in [(OUT,raw),(OUT.with_name('benchmark_natural.csv'),natural_csv(report))]:
        if args.check:
            if path.read_bytes()!=content.encode():
                raise SystemExit('control results differ')
        else:
            path.parent.mkdir(exist_ok=True,parents=True)
            path.write_bytes(content.encode())
    for name,stats in report.items():
        for group,arms in stats.items():
            for model,cohorts in arms.items():
                for condition,v in cohorts.items():
                    print(name,model,condition,v['tasks'],v['masks'],
                          *[k+'='+be.percentage(value['macro_mean']) for k,value in v.items()
                            if value and k in ('insertion','member_gain','held_gain','gain')])
