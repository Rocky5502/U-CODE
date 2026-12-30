"""Compare estimates on tasks with a unique identity and both models eligible."""
from collections import Counter
import argparse
import json
from statistics import mean
from scripts import benchmark_extension as be
from scripts.swap_sensitivity import summarize

MODELS = ('Seed','DeepSeek')


def eligible(tasks):
    keys=[(r['task_hash'],r.get('test_hash')) for r in tasks]
    counts=Counter(key[0] for key in keys)
    return {key:r['prefix'] for key,r in zip(keys,tasks) if counts[key[0]]==1
            and key[1] and 'prefix' in r and 'partitions' in r['prefix']}


def match(first,second):
    data={m:eligible(rows) for m,rows in zip(MODELS,(first,second))}
    paired=sorted(data['Seed'].keys() & data['DeepSeek'].keys())
    arms={}
    for model in MODELS:
        rows=[data[model][key] for key in paired]
        insertion=be.insertion(rows,1)
        replacement=be.voter_swap.evaluate(be.panels(rows))['held_out']
        arms[model]=dict(insertion={str(t['index']):t for t in insertion['details']},
                         replacement=replacement['tasks'] if replacement else {})
    result={'paired_problems':len(paired),'question_hashes':[k[0] for k in paired]}
    for kind in ['insertion','replacement']:
        common=sorted(arms['Seed'][kind].keys() & arms['DeepSeek'][kind].keys(),key=int)
        comparison=result[kind]={'n':len(common)}
        if not common:
            continue
        comparison['indices']=list(map(int,common))
        for model in MODELS:
            rows=[arms[model][kind][k] for k in common]
            if kind=='insertion':
                comparison[model] = dict(
                    gain=summarize([r['present']-r['absent'] for r in rows]),
                    **{key:mean(r[key] for r in rows) for key in ('uniform','natural','present','absent')})
            else:
                comparison[model] = be.swap_sensitivity.analyze_group({'tasks':dict(zip(common,rows))})
    return result


def run():
    seed,deep=(be.load(m) for m in MODELS)
    return {name:match(seed[name],deep[name]) for name in seed}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check',action='store_true')
    args=parser.parse_args()
    report=run()
    out=be.OUT.with_name('benchmark_matched.json')
    raw=json.dumps(report,indent=2,sort_keys=True,default=str)+'\n'
    if args.check:
        if out.read_bytes()!=raw.encode("utf-8"):
            raise SystemExit('matched estimates differ')
    else:
        out.parent.mkdir(exist_ok=True,parents=True)
        out.write_bytes(raw.encode("utf-8"))
    for name,r in report.items():
        print(name,r['paired_problems'],r['insertion']['n'],r['replacement']['n'])
        for arm,metrics in [('insertion',['gain']),('replacement',['common_member_gain','nonvoter_gain'])]:
            if r[arm]['n']:
                for model in MODELS:
                    print(arm,model,*[be.percentage(r[arm][model][k]['macro_mean']) for k in metrics])
