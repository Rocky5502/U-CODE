"""Reduce verified CoSPlay shards to anonymous column partitions for offline use."""
import argparse
import codecs
from collections import Counter
from hashlib import sha256
import http.client
import json
from pathlib import Path
import unicodedata
from urllib.request import urlopen

from scripts import import_external_traces as cf

ROOT = Path(__file__).resolve().parents[1]/'data'/'benchmark_extension'
SIZES = {'CodeContests': 5, 'LiveCodeBench': 11}
MODEL = 'ByteDance-Seed_Seed-Coder-8B-Instruct'


def path_for(dataset, i, model='Seed'):
    code = {'CodeContests':'CC','LiveCodeBench':'LCB'}[dataset]
    if model=='DeepSeek':
        return (f'temp_data/main/Deepseek-16B/DS_16B_{code}_0/'
                f'outputs_results_eval_DeepSeek-Coder-V2-Lite-Instruct_{dataset}_chunk_{i}.json')
    if model!='Seed':
        raise ValueError('unknown model')
    return (f'temp_data/main/Seed-8B/{MODEL}_{code}_7b_0/'
            f'outputs_results_eval_{MODEL}_{dataset}_chunk_{i}.json')


def directory(model):
    if model not in ('Seed','DeepSeek'):
        raise ValueError('unknown model')
    return ROOT if model=='Seed' else ROOT/'deepseek'


def sources(model='Seed'):
    data = json.loads((directory(model)/'sources.json').read_text())
    expected = [(name,i) for name,n in SIZES.items() for i in range(n)]
    if (data['revision']!=cf.REV or [(r['dataset'],r['chunk']) for r in data['files']] != expected
            or any(r.get('model','Seed')!=model for r in data['files'])):
        raise ValueError('unexpected benchmark source list')
    return data['files']


def array_items(stream, block=1024*1024):
    """Read a JSON array of records. At most one incomplete object is buffered."""
    reader = codecs.getincrementaldecoder('utf-8')()
    decoder = json.JSONDecoder()
    state = 'start'
    text = ''
    while True:
        raw = stream.read(block)
        text += reader.decode(raw,final=not raw)
        while True:
            text = text.lstrip()
            if not text:
                break
            if state=='start' and text[0]=='[':
                state, text = 'first', text[1:]
            elif state in ('first','comma') and text[0]==']':
                state, text = 'done', text[1:]
            elif state=='comma' and text[0]==',':
                state, text = 'next', text[1:]
            elif state in ('first','next') and text[0]=='{':
                try:
                    obj,end = decoder.raw_decode(text)
                except json.JSONDecodeError:
                    if not raw:
                        raise
                    break
                state, text = 'comma', text[end:]
                yield obj
            else:
                raise ValueError('invalid JSON record array')
        if not raw:
            if state!='done':
                raise ValueError('incomplete JSON array')
            break


def verified(stream,meta):
    digest = sha256()

    class CountingReader:
        size = 0

        def read(self, n):
            b = stream.read(n)
            self.size += len(b)
            if self.size>meta['size']:
                raise ValueError('file larger than pinned source')
            digest.update(b)
            return b

    reader = CountingReader()
    yield from array_items(reader)
    if reader.size!=meta['size'] or digest.hexdigest()!=meta['sha256']:
        raise ValueError('size or digest differs from pinned release')


def fingerprint(value):
    return sha256(value.encode('utf-8')).hexdigest()


def project(rec):
    if not isinstance(rec.get('question'),str) or not rec['question'].strip():
        raise ValueError('missing task identity')
    text = rec['question']
    normalized = ' '.join(unicodedata.normalize('NFKC',text).casefold().split())
    keys = ['test_input','test_output','test_exe_results','test_bool_table']
    ins, ys, rows, flags = [rec.get(k) for k in keys]
    ids = dict(task_hash=fingerprint(text),normalized=fingerprint(normalized))
    if not all(isinstance(r,list) for r in (ins,ys,rows,flags)):
        return dict(ids,m=0,attempted=0,excluded='schema')
    if not all(isinstance(r,list) for r in rows+flags):
        return dict(ids,m=len(ins),attempted=len(rows),excluded='schema')
    if ins and len(ins)==len(ys) and all(isinstance(x,str) for x in ins+ys):
        tests = sorted((' '.join(x.split()),' '.join(y.split())) for x,y in zip(ins,ys))
        ids['test_hash'] = fingerprint(json.dumps(tests,separators=(',',':')))
    ids['widths'] = sorted({len(r) for r in rows+flags})
    reduced = cf.reduce_record(rec)
    if reduced.get('excluded') == 'unequal_lengths' and ids['widths']==[8] and len(ins)>8:
        reduced['prefix'] = cf.reduce_record(dict(rec,test_input=ins[:8],test_output=ys[:8]))
    return dict(ids,**reduced)


def name(meta):
    return f"{meta['dataset']}_{meta['chunk']:02d}.json"


def encode(d):
    return (json.dumps(d,sort_keys=True,indent=2)+'\n').encode('ascii')


def get_one(meta, output):
    model = meta.get('model','Seed')
    filename = path_for(meta['dataset'],meta['chunk'],model)
    digest_path = directory(model)/'digests.json'
    target = output/name(meta)
    if target.exists():
        if digest_path.exists():
            digests=json.loads(digest_path.read_text())
            if sha256(target.read_bytes()).hexdigest()!=digests[target.name]:
                raise ValueError('cached partition differs from frozen digest')
        if json.loads(target.read_text())['source']!=meta:
            raise ValueError('wrong source for cached reduction')
        return
    for attempt in range(5):
        try:
            with urlopen(cf.BASE+filename,timeout=100) as response:
                records = [project(r) for r in verified(response,meta)]
            break
        except (OSError, http.client.IncompleteRead, ValueError) as exc:
            print(target.name,'attempt',attempt+1,type(exc).__name__,flush=True)
            if attempt==4:
                raise
    if not records:
        raise ValueError('empty shard')
    payload = encode(dict(revision=cf.REV,source=meta,path=filename,tasks=records))
    if digest_path.exists():
        digests=json.loads(digest_path.read_text())
        if sha256(payload).hexdigest()!=digests[target.name]:
            raise ValueError('new partition differs from frozen digest')
    target.write_bytes(payload)
    print(target.name,len(records),Counter(r.get('excluded','eligible') for r in records),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path)
    parser.add_argument('--model',choices=('Seed','DeepSeek'),default='Seed')
    parser.add_argument('--dataset',choices=SIZES)
    parser.add_argument('--chunk',type=int)
    args=parser.parse_args()
    if args.output is None:
        args.output=directory(args.model)
    args.output.mkdir(parents=True,exist_ok=True)
    failed=[]
    for meta in sources(args.model):
        if (args.dataset and meta['dataset']!=args.dataset) or (
                args.chunk is not None and args.chunk!=meta['chunk']):
            continue
        try:
            get_one(meta,args.output)
        except (OSError, http.client.IncompleteRead, ValueError) as exc:
            failed.append(name(meta))
            print(name(meta),type(exc).__name__,str(exc)[:70],flush=True)
    if failed:
        raise SystemExit(f'Incomplete shards {failed}')


if __name__=='__main__':
    main()
