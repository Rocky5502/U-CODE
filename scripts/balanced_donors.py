"""Other-problem control preserving the original distribution of query positions."""
from collections import Counter
from fractions import Fraction as F
from statistics import mean
import argparse
import json
from scripts import model_sweep, common_support, placebo_study

OUT = common_support.OUT.with_name("balanced_donors.json")


def transport(mass):
    """Restore the marginals of an independent product after removing its diagonal.

    Redistribute the diagonal by matching each point on a circle to its antipode.
    The intervals on the circle have lengths proportional to the diagonal entries.
    """
    if not mass or any(v <= 0 for v in mass.values()):
        raise ValueError("need positive masses")
    norm=sum(mass.values())
    probs={k:F(mass[k],norm) for k in sorted(mass)}
    start=F(0)
    blocks={}
    for key, p in probs.items():
        blocks[key]=(start,start+p*p)
        start+=p*p
    half=start/2
    if any(y-x > half for x,y in blocks.values()):
        raise ValueError("antipodal redistribution unavailable in this stratum")
    result={}
    for i,(a,b) in blocks.items():
        row={}
        for j,(x,y) in blocks.items():
            shift=sum(max(0,min(b,y+offset)-max(a,x+offset)) for offset in (-half,half))
            value=shift+(probs[i]*probs[j] if i!=j else 0)
            if i==j and value:
                raise ArithmeticError("recipient is its own donor")
            if value:
                row[j]=value/probs[i]
        if sum(row.values())!=1:
            raise ArithmeticError("recipient mass changed")
        result[i]=row
    for j,p in probs.items():
        if sum(probs[i]*row.get(j,0) for i,row in result.items())!=p:
            raise ArithmeticError("donor mass changed")
    return result


def analyze(rows):
    groups=placebo_study.pools(rows)
    counts=Counter(k for group in groups.values() for k in group)
    effects=Counter()
    task_effects=Counter()
    for index,group in groups.items():
        if not group:
            continue
        p=transport({k:F(1,counts[k]) for k in group})
        for recipient,weights in p.items():
            scores=placebo_study.score(recipient,group)
            delta=sum(w*(scores.donors[k]["inserted"]-scores.donors[k]["removed"])
                      for k,w in weights.items())
            task_effects[recipient]+=delta/counts[recipient]
            effects[str(index)]+=delta/counts[recipient]/len(counts)
    total=mean(task_effects.values())
    if total!=sum(effects.values()):
        raise ArithmeticError("aggregations disagree")
    return dict(tasks=len(counts), masks=sum(counts.values()),
                gain=total, by_stratum=effects, task_effects=task_effects)


def run():
    grouped={}
    for name,a,b,pairs in model_sweep.sets():
        grouped.setdefault(name,{}).setdefault(a,{})[b]=pairs
    return {name:analyze(common_support.intersection(d)) for name,d in grouped.items()}


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    check=parser.parse_args().check
    values=run()
    payload=(json.dumps(values,indent=2,sort_keys=True,default=str)+"\n").encode()
    if check:
        if OUT.read_bytes()!=payload:
            raise ValueError("balanced donor sensitivity changed")
    else:
        OUT.write_bytes(payload)
    for name,row in values.items():
        print(name,row["tasks"],row["masks"],100*float(row["gain"]))
