"""Produce manuscript tables from exact offline estimates in the study directory."""
import argparse
from fractions import Fraction
import json

from scripts import benchmark_extension as study

ROOT=study.OUT.parent
OUT=ROOT/'benchmark_tables.tex'
SOURCES={'CodeContests':'CC','LiveCodeBench':'LCB'}
MODELS={'Seed':'Seed','DeepSeek':'DeepSeek'}


def pct(value):
    if value is None:
        return 'NA'
    x=100*float(Fraction(value))
    return f'\u2212{abs(x):.2f}' if x<0 else f'{x:.2f}'


def sign_counts(values):
    return '/'.join(str(values[k]) for k in ('positive','tied','negative')) if values else 'NA'


def span(values):
    interval=values.get('leave_one_task_out_mean') if values else None
    if interval:
        return f"[{pct(interval['min'])}, {pct(interval['max'])}]"
    return 'NA'


def gain(values):
    return pct(values.get('macro_mean') if values else None)


def render(reports,matched,transfer,controls):
    rows={}
    def row(key,*values):
        line=' & '.join(str(v).replace('\u2212','$-$') for v in values)
        rows.setdefault(key,[]).append(line+r' \\')
    for bench,abbr in SOURCES.items():
        for model,short in MODELS.items():
            masks=controls[bench]['width'][model]
            multi=masks['multiple']
            row('Multiple',abbr,short,multi['tasks'],multi['masks'],
                *[pct(multi[k]) for k in ('uniform','absent','present')],
                gain(multi['insertion']),sign_counts(multi['insertion']))
            for key,width in [('two','2'),('wider',r'$\ge 3$')]:
                c=masks[key]
                row('Width',abbr,short,width,c['tasks'],c['masks'],pct(c['member_after']),
                    gain(c['member_gain']),gain(c['held_gain']),sign_counts(c['held_gain']))
            source=reports[model]['datasets'][bench]
            base=source['samples']['strict']['primary']
            capped=source['samples']['prefix']['primary']
            shapes=base['shapes']
            n=base['n']
            strict=shapes.get('aligned',0)
            if sum(shapes.values())!=n or capped['n']>shapes.get('unequal_lengths',0):
                raise ValueError('inconsistent frame counts')
            row('Selection',abbr,short,n,strict,capped['n'],shapes.get('schema',0),
                shapes.get('duplicate_inputs',0),n-strict-capped['n']-shapes.get('schema',0)
                -shapes.get('duplicate_inputs',0),source['overlap']['flagged'])
            for label,arm in [('Full',base),('Eight',capped)]:
                total=16*arm['shapes'].get('aligned',0)
                rejected=arm['rejected']
                errors=rejected.get('missing_or_error',0)
                if total!=arm['complete_rows']+sum(rejected.values()):
                    raise ValueError('program counts do not reconcile')
                row('Rows',abbr,short,label,total,arm['complete_rows'],errors,
                    sum(rejected.values())-errors,arm['one']['tasks'],arm['effects']['eligible'])
                for size,key in [('one','One'),('three','Three')]:
                    u=arm[size]
                    row(key,abbr,short,label,u['tasks'],u['masks'],u['counts'].get('singletons',0),
                        *[pct(u[f]) for f in ('uniform','natural','absent','present','ceiling')])
                    if size=='one':
                        row('Insertion',abbr,short,label,u['exact_tasks'],u['wins'],u['ties'],
                            u['losses'],gain(u['gain']),span(u['gain']))
                effects=arm['effects']
                swaps=arm['swap']['held_out'] or {}
                row('Replacement',abbr,short,label,effects['eligible'],swaps.get('masks',0),
                    swaps.get('choices',0),gain(effects.get('common_member_gain')),
                    gain(effects.get('nonvoter_gain')),sign_counts(effects.get('nonvoter_gain')),
                    span(effects.get('member_minus_nonvoter')))
            complete=source['samples']['prefix']['all_16']
            both=matched[bench]
            for label,num,ins,effects in [
                ('All 16',complete['n'],complete['one'],complete['effects']),
                ('Both',both['paired_problems'],dict(tasks=both['insertion']['n'],
                     gain=both['insertion'].get(model,{}).get('gain')),
                 both['replacement'].get(model,{'eligible':0}))]:
                row('Robust',abbr,short,label,num,ins['tasks'],gain(ins['gain']),
                    effects['eligible'],gain(effects.get('common_member_gain')),
                    gain(effects.get('nonvoter_gain')),sign_counts(effects.get('nonvoter_gain')))
        for direction,label in [('Seed_to_DeepSeek',r'S$\to$D'),('DeepSeek_to_Seed',r'D$\to$S')]:
            for scope,group in [('nonempty','Open'),('all','All'),('same_masks','Same'),('disjoint','New')]:
                r=controls[bench]['natural'][direction][scope]
                if scope!='nonempty':
                    intervention=transfer[bench]['directions'][direction][scope]
                    if (r['tasks']!=intervention['tasks'] or r['masks']!=intervention['masks']
                            or r['uniform']!=intervention['target_uniform']):
                        raise ValueError('natural and cross-model baselines disagree')
                row('Natural',abbr,label,group,r['tasks'],r['masks'],pct(r['uniform']),
                    pct(r['natural']),gain(r['gain']),sign_counts(r['gain']),span(r['gain']))
            for scope,group in [('all','All'),('same_masks','Same'),('disjoint','New')]:
                t=transfer[bench]
                a=t['directions'][direction][scope]
                row('Across',abbr,label,group,t['matched'],a['tasks'],a['masks'],
                    a['replacements'],a['target_occurrences'],gain(a['source_gain']),gain(a['target_gain']))
                row('Target',abbr,label,group,*[pct(a[k]) for k in
                    ('target_uniform','target_before','target_after')],sign_counts(a['target_gain']),
                    span(a['target_gain']),gain(a['gap']))
    return '\n\n'.join('\\newcommand{\\data'+key+'}{%\n'+'\n'.join(lines)+'\n}'
                       for key,lines in rows.items())+'\n'


def run():
    def read(filename):
        return json.loads((ROOT/filename).read_text())
    reports={'Seed':read('benchmark_extension.json'),'DeepSeek':read('benchmark_deepseek.json')}
    if any(r['model']!=m or r['revision']!=study.src.cf.REV for m,r in reports.items()):
        raise ValueError('report source mismatch')
    return render(reports,read('benchmark_matched.json'),read('benchmark_transfer.json'),
                  read('benchmark_controls.json'))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--check',action='store_true')
    args=p.parse_args()
    raw=run()
    if args.check:
        if OUT.read_bytes()!=raw.encode("utf-8"):
            raise SystemExit('tables differ from recomputation')
    else:
        OUT.write_bytes(raw.encode("utf-8"))
    print('Verified' if args.check else 'Wrote',OUT.name)
