"""Verify ordered test prefixes against pinned raw shards without saving any raw tests."""
import argparse
from hashlib import sha256
from http.client import IncompleteRead
import json
from pathlib import Path
from urllib.request import urlopen

from scripts import import_benchmarks as source
from scripts.benchmark_ranges import Ranges

ORDER = source.ROOT / 'test_order.json'
CACHE = source.ROOT.parents[1] / 'dist' / 'study' / 'order_checks'
MODELS = ('Seed','DeepSeek')


def order_key(rec):
    pair = [rec[key][:8] for key in ('test_input','test_output')]
    return source.fingerprint(json.dumps(pair,separators=(',',':')))


def verify(stream,meta,reduced):
    keys=[]
    for rec,task in zip(source.verified(stream,meta),reduced,strict=True):
        if source.project(rec)!=task:
            raise ValueError('reduction does not match pinned shard')
        keys.append(order_key(rec) if 'prefix' in task else None)
    return keys


def reduce_and_check(stream,meta,route):
    rows=[]
    keys=[]
    for rec in source.verified(stream,meta):
        task=source.project(rec)
        rows.append(task)
        keys.append(order_key(rec) if 'prefix' in task else None)
    if not rows:
        raise ValueError('empty source')
    return source.encode(dict(revision=source.cf.REV,source=meta,path=route,tasks=rows)),keys


def check_record(row,meta,raw):
    if (row['source']!=meta or row['partition_sha256']!=sha256(raw).hexdigest()
            or len(row['keys'])!=len(json.loads(raw)['tasks'])):
        raise ValueError('wrong source or reduction for ordered test check')
    for task,key in zip(json.loads(raw)['tasks'],row['keys'],strict=True):
        if 'prefix' in task:
            if not isinstance(key,str) or len(key)!=64 or len(bytes.fromhex(key))!=32:
                raise ValueError('invalid ordered test digest')
        elif key is not None:
            raise ValueError('ordered test digest outside prefix frame')
    return row['keys']


def obtain(model,meta,cache,workers=0):
    name=source.name(meta)
    path=source.directory(model)/name
    raw=path.read_bytes() if path.exists() else None
    route=source.path_for(meta['dataset'],meta['chunk'],model)
    if raw is not None:
        reduced=json.loads(raw)
        if reduced['source']!=meta or reduced['revision']!=source.cf.REV or reduced['path']!=route:
            raise ValueError('source mismatch')
    dest=cache/model/name
    if not dest.exists() or raw is None:
        for i in range(5):
            try:
                stream=(Ranges(source.cf.BASE+route,meta['size'],workers) if workers
                        else urlopen(source.cf.BASE+route,timeout=100))
                with stream as response:
                    if raw is None:
                        raw,keys=reduce_and_check(response,meta,route)
                    else:
                        keys=verify(response,meta,reduced['tasks'])
                break
            except (OSError,IncompleteRead,ValueError) as exc:
                print(model,name,i+1,type(exc).__name__,flush=True)
                if i==4:
                    raise
        lock=path.with_name('digests.json')
        if lock.exists() and sha256(raw).hexdigest()!=json.loads(lock.read_bytes())[name]:
            raise ValueError('unexpected partition digest')
        if path.exists():
            if raw!=path.read_bytes():
                raise ValueError('concurrent reduction mismatch')
        else:
            path.write_bytes(raw)
        dest.parent.mkdir(exist_ok=True,parents=True)
        row=dict(source=meta,partition_sha256=sha256(raw).hexdigest(),keys=keys)
        dest.write_bytes(source.encode(row))
    out=check_record(json.loads(dest.read_bytes()),meta,raw)
    print(model,name,sum(k is not None for k in out),'prefix records checked',flush=True)


def combine(cache):
    records={m:{} for m in MODELS}
    for model in MODELS:
        for meta in source.sources(model):
            name=source.name(meta)
            raw=(source.directory(model)/name).read_bytes()
            row=json.loads((cache/model/name).read_bytes())
            check_record(row,meta,raw)
            records[model][name]=row
    return source.encode(dict(revision=source.cf.REV,files=records))


def load(path=ORDER):
    obj=json.loads(path.read_bytes())
    if obj['revision']!=source.cf.REV or set(obj['files'])!=set(MODELS):
        raise ValueError('unexpected revision or models')
    result={m:{name:[] for name in source.SIZES} for m in MODELS}
    for model in MODELS:
        shards=obj['files'][model]
        if set(shards)!={source.name(meta) for meta in source.sources(model)}:
            raise ValueError('incomplete order table')
        for meta in source.sources(model):
            name=source.name(meta)
            raw=(source.directory(model)/name).read_bytes()
            result[model][meta['dataset']].extend(check_record(shards[name],meta,raw))
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache',type=Path,default=CACHE)
    parser.add_argument('--model',choices=MODELS)
    parser.add_argument('--dataset',choices=source.SIZES)
    parser.add_argument('--chunk',nargs='+',type=int)
    parser.add_argument('--workers',type=int,choices=range(0,9),default=0,
                        help='enable range retries with this many concurrent requests')
    parser.add_argument('--assemble',action='store_true',help='offline. Combine completed checks')
    parser.add_argument('--output',type=Path,default=ORDER)
    args=parser.parse_args()
    if args.assemble:
        raw=combine(args.cache)
        if args.output.exists():
            if raw!=args.output.read_bytes():
                raise ValueError('stored order file differs from the new verification')
        else:
            args.output.write_bytes(raw)
        load(args.output)
        print('Verified order table',sha256(raw).hexdigest())
        return
    for model in MODELS:
        if args.model and args.model!=model:
            continue
        for meta in source.sources(model):
            if args.dataset and args.dataset!=meta['dataset']:
                continue
            if args.chunk and meta['chunk'] not in args.chunk:
                continue
            obtain(model,meta,args.cache,args.workers)


if __name__=='__main__':
    main()
