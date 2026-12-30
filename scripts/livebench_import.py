"""Import the public, frozen LiveBench inventory. Store only verified reduced records."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import sha256
import argparse
import json
from scripts import model_import as base

ROOT=base.ROOT.with_name('heldout')
CACHE=base.CACHE.with_name('livebench_reduction')
PIN='7ef68f6e880162c453ed8bcdb299025b623881c9b3afb862655f886d3c46dc72'


def inventory():
    raw=(ROOT/'sources.json').read_bytes()
    if sha256(raw).hexdigest()!=PIN:
        raise ValueError('changed LiveBench inventory')
    return json.loads(raw)['files']


def label(f):
    return f"{f['model']}_{f['run']}_{f['chunk']}.json"


def fetch(f):
    dest=CACHE/label(f)
    if dest.exists():
        if json.loads(dest.read_bytes())['source']!=f:
            raise ValueError('cached source differs')
        return
    with base.Ranges(base.src.cf.BASE+f['path'],f['size'],3) as response:
        records=base.reduce(response,f)
    tmp=dest.with_suffix('.partial')
    tmp.write_bytes(base.src.encode(dict(source=f,tasks=records)))
    tmp.replace(dest)
    print('verified',dest.name,len(records),flush=True)


def assemble():
    models={i:{name:[] for name in base.MODELS} for i in range(3)}
    for f in inventory():
        doc=json.loads((CACHE/label(f)).read_bytes())
        if doc['source']!=f or not doc['tasks']:
            raise ValueError('invalid reduction')
        models[f['run']][f['model']].extend(doc['tasks'])
    b=base.src.encode(dict(runs=models,inventory=PIN))
    dest=ROOT/'livebench.json'
    if dest.exists() and dest.read_bytes()!=b:
        raise ValueError('existing reduction differs')
    if not dest.exists():
        dest.write_bytes(b)
    print('reduced',sha256(b).hexdigest())


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--assemble',action='store_true')
    p.add_argument('--workers',type=int,choices=range(1,6),default=3)
    p.add_argument('--run',type=int,choices=range(3))
    opts=p.parse_args()
    if opts.assemble:
        assemble()
    else:
        CACHE.mkdir(parents=True,exist_ok=True)
        failed=[]
        with ThreadPoolExecutor(max_workers=opts.workers) as pool:
            jobs={pool.submit(fetch,f):f for f in inventory()
                  if opts.run is None or f['run']==opts.run}
            for job in as_completed(jobs):
                try:
                    job.result()
                except (OSError,ValueError,TypeError,KeyError) as exc:
                    failed.append([label(jobs[job]),type(exc).__name__])
                    print('failed',failed[-1],flush=True)
        if failed:
            raise SystemExit(f'Incomplete {failed}')
