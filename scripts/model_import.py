"""Verify the five public contest panels and reduce them without saving original solutions."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from scripts import import_benchmarks as src
from scripts.benchmark_order import order_key
from scripts.benchmark_ranges import Ranges

ROOT=src.ROOT.with_name('model_study')
CACHE=ROOT.parents[1]/'dist'/'study'/'model_reduction'
MODELS=('Seed','DeepSeek','Qwen','ReasonFlux','AZR')
DAMAGED='ff99d0e2b870abfe0e3f262330dde3a425204a8832e598fb91619fbe393bdf7d'


def manifest(model):
    raw=json.loads((ROOT/'sources.json').read_bytes())
    expected=[(dataset,i) for dataset,n in src.SIZES.items() for i in range(n)]
    files=raw['models'][model]
    if (raw['revision']!=src.cf.REV or set(raw['models'])!=set(MODELS)
            or [(m['dataset'],m['chunk']) for m in files]!=expected
            or any(not m['path'].startswith('temp_data/main/') or '_0/' not in m['path']
                   or '..' in m['path'] for m in files)):
        raise ValueError('unexpected release inventory')
    return files


def norm(s):
    return ' '.join(s.split())


def screen(rec,n):
    tests=[(norm(x),norm(y)) for x,y in zip(rec['test_input'][:n],rec['test_output'][:n],strict=True)]
    xs,ys=rec.get('example_input'),rec.get('example_output')
    result=dict(examples=None,pairs=None)
    if (isinstance(xs,list) and isinstance(ys,list) and len(xs)==len(ys)
            and all(isinstance(s,str) for s in xs+ys)):
        refs={(norm(x),norm(y)) for x,y in zip(xs,ys)}
        ins={x for x,y in refs}
        result.update(examples=[i for i,(x,y) in enumerate(tests) if x in ins],
                      pairs=[i for i,t in enumerate(tests) if t in refs])
    for name,key in [('prompt','code_generation_prompt'),('question','question')]:
        text=rec.get(key)
        result[name]=None
        if isinstance(text,str) and text.strip():
            s=' '+norm(text)+' '
            result[name]=[]
            for i,(x,y) in enumerate(tests):
                if len(x)+len(y)+3>len(s):
                    continue
                p=s.find(' '+x+' ')
                if p>=0 and s.find(' '+y+' ',p+len(x)+1)>=0:
                    result[name].append(i)
    return result


def verified_prefix(stream,meta,count,offset):
    """Yield only complete objects in one known, byte-verified zero-padded shard."""
    h=sha256()

    class Reader:
        size=0

        def read(self,n):
            data=stream.read(n)
            if data and self.size+len(data)>offset:
                tail=data[max(0,offset-self.size):]
                if tail.strip(b'\0'):
                    raise ValueError('unexpected bytes in damaged region')
            h.update(data)
            self.size+=len(data)
            return data

    reader=Reader()
    seen=0
    try:
        for record in src.array_items(reader,4*1024*1024):
            seen+=1
            yield record
    except json.JSONDecodeError as e:
        if (seen==count and e.doc[e.pos:e.pos+1]=='\0' and reader.size==meta['size']
                and h.hexdigest()==meta['sha256']):
            return
        raise
    raise ValueError('expected the known damaged record')


def reduce(stream,meta):
    rows=[]
    records=(verified_prefix(stream,meta,48,501219328) if meta['sha256']==DAMAGED
             else src.verified(stream,meta))
    for rec in records:
        task=src.project(rec)
        item=dict(data=task)
        if 'prefix' in task:
            item.update(order=order_key(rec),exposure=screen(rec,8))
        elif 'partitions' in task:
            item.update(order=order_key(rec),exposure=screen(rec,task['m']))
        rows.append(item)
    if not rows:
        raise ValueError('empty source')
    return rows


def shard(model,meta,cache,workers):
    dest=cache/model/src.name(meta)
    if dest.exists():
        raw=json.loads(dest.read_bytes())
        if raw['source']!=meta or not raw['tasks']:
            raise ValueError('cached shard mismatch')
        return
    with Ranges(src.cf.BASE+meta['path'],meta['size'],workers) as response:
        rows=reduce(response,meta)
    if model in ('Seed','DeepSeek'):
        old=json.loads((src.directory(model)/dest.name).read_bytes())['tasks']
        if old!=[v['data'] for v in rows]:
            raise ValueError('prior reduction differs')
    dest.parent.mkdir(parents=True,exist_ok=True)
    tmp=dest.with_suffix('.partial')
    tmp.write_bytes(src.encode(dict(source=meta,tasks=rows)))
    tmp.replace(dest)
    print('verified',model,dest.name,len(rows),flush=True)


def collect(model,cache):
    out={n:[] for n in src.SIZES}
    for meta in manifest(model):
        doc=json.loads((cache/model/src.name(meta)).read_bytes())
        if doc['source']!=meta or not doc['tasks']:
            raise ValueError('incorrect reduction')
        for row in doc['tasks']:
            if model in ('Seed','DeepSeek'):
                row=dict(row,data={'task_hash':row['data']['task_hash']})
            out[meta['dataset']].append(row)
    return src.encode(dict(model=model,revision=src.cf.REV,datasets=out,
                          sources_sha256=sha256(src.encode(manifest(model))).hexdigest()))


def assemble(cache,dest):
    files={m+'.json':collect(m,cache) for m in MODELS}
    files['digests.json']=src.encode({name:sha256(raw).hexdigest() for name,raw in files.items()})
    dest.mkdir(exist_ok=True,parents=True)
    for name,raw in files.items():
        path=dest/name
        if path.exists() and path.read_bytes()!=raw:
            raise ValueError('derived files differ from the previous reduction')
        if not path.exists():
            path.write_bytes(raw)
        print('checked',name,sha256(raw).hexdigest())


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--model',choices=MODELS,nargs='+',default=MODELS)
    p.add_argument('--workers',type=int,default=3,choices=range(1,9))
    p.add_argument('--cache',type=Path,default=CACHE)
    p.add_argument('--output',type=Path,default=ROOT)
    p.add_argument('--assemble',action='store_true')
    p.add_argument('--dataset',choices=list(src.SIZES))
    p.add_argument('--chunk',type=int,nargs='+')
    a=p.parse_args()
    if a.assemble:
        assemble(a.cache,a.output)
    else:
        failed=[]
        for m in a.model:
            for f in manifest(m):
                if (a.dataset and f['dataset']!=a.dataset) or (a.chunk and f['chunk'] not in a.chunk):
                    continue
                try:
                    shard(m,f,a.cache,a.workers)
                except (ValueError,OSError) as error:
                    print('failed',m,src.name(f),type(error).__name__,flush=True)
                    failed.append([m,src.name(f)])
        if failed:
            raise SystemExit(f'Incomplete sources {failed}')
