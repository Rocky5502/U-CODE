"""Generate publication tables from exact five-model comparisons."""
from fractions import Fraction as F
from itertools import permutations
import json
import argparse
from scripts.model_import import MODELS
from scripts.model_sweep import OUT

DATA=OUT.parent
DS={'CodeContests':'CC','LiveCodeBench':'LCB'}
IDS=dict(zip(MODELS,'SDQRA',strict=True))


def pct(x):
    if x is None:
        return 'n/a'
    return f'{float(F(x)*100):.2f}'


def macro(name,rows,width):
    result=['\\newcommand{\\data'+name+'}{%']
    for row in rows:
        if len(row)!=width:
            raise ValueError(name)
        result.append(' & '.join(map(str,row))+r' \\')
    result.append('}')
    return '\n'.join(result)


def summarize(report,screen,support):
    result=[]
    admitted=[]
    shared=[]
    anchors=[]
    allrows={k:[] for k in DS.values()}
    screens=[]
    for name,ds in DS.items():
        for model in MODELS:
            d=report['integrity'][name][model]
            a,b=d['complete'],d['prefix']
            if b['retained_rows']+sum(b['rejected'].values())!=16*b['records']:
                raise ValueError('unaccounted rows')
            admitted.append([ds,model,d['records'],a['records'],a['retained_rows'],
                             b['records'],b['retained_rows'],b['empty'],d['unique_prefix']])
        common=support[name]
        c=common['rates']
        if c:
            shared.append([ds,common['tasks'],common['masks']]+
                          [pct(c[k]) for k in ('uniform','learned','oracle','observed',
                                                'removed','inserted','member_before','member_after')])
        else:
            shared.append([ds,0,0]+['n/a']*8)
        for source,target in permutations(MODELS,2):
            key=f'{source}_to_{target}'
            code=IDS[source]+IDS[target]
            for k in ('1','3'):
                d=report['prefix'][name][key][k]
                rates=d['rates']
                gain=d['differences']['oracle']
                bounds=d['refitted_deletion_range']
                if sum(gain[sign] for sign in ('positive','tied','negative'))!=d['tasks']:
                    raise ValueError('missing task')
                if F(rates['gini'])-F(rates['oracle'])!=F(gain['macro_mean']):
                    raise ValueError('inconsistent position advantage')
                if key in ('Seed_to_DeepSeek','DeepSeek_to_Seed'):
                    anchors.append([ds,code,k]+[pct(rates[m]) for m in (
                        'first','last','learned','entropy','least_confidence','distinct','gini')])
                if k=='1':
                    entry=[code,d['tasks'],d['masks']]+[pct(rates[m]) for m in (
                          'uniform','learned','oracle','gini')]
                    entry.extend([pct(gain['macro_mean']),
                          '/'.join(str(gain[j]) for j in ('positive','tied','negative')),
                          f"[{pct(bounds['min'])}, {pct(bounds['max'])}]"])
                else:
                    entry.extend([d['tasks'],pct(gain['macro_mean'])])
                    allrows[ds].append(entry)
            c=screen[name][key]['screens']['conservative']
            m=screen[name][key]['screens']['prompt_question']
            gain=lambda v:pct((v['gain'] or {}).get('macro_mean'))
            screens.append([ds,code,c['unknown'],c['flagged_tasks'],c['flagged_positions'],
                            c['too_few'],c['tasks'],c['masks'],gain(c),m['tasks'],gain(m)])
    for suffix,items,ncols in [('StudyEntry',admitted,9),('StudyShared',shared,11),
                               ('StudyControls',anchors,10),('StudyScreens',screens,11)]:
        result.append(macro(suffix,items,ncols))
    for ds,items in allrows.items():
        result.append(macro('Study'+ds,items,12))
    return '\n'.join(result)+'\n'


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--check',action='store_true')
    args=p.parse_args()
    text=summarize(*(json.loads((DATA/(name+'.json')).read_bytes())
                     for name in ('model_sweep','exposure_sweep','common_support')))
    dest=DATA/'sweep_tables.tex'
    if args.check:
        if dest.read_bytes()!=text.encode():
            raise ValueError('supplement table mismatch')
    else:
        dest.write_bytes(text.encode())
    print('Checked',text.count('newcommand'),'table datasets')


if __name__=='__main__':
    main()
