"""Reduce pinned CoSPlay CodeForces JSON to anonymous output partitions in memory."""
from collections import Counter
import hashlib
import json
from pathlib import Path
from urllib.request import urlopen

REV = '0e7ad9d91c40694dd156e464f38aa7d3ace83735'
META = 'https://huggingface.co/api/datasets/yomi017/CosPlay/revision/'+REV+'?blobs=true'
BASE = 'https://huggingface.co/datasets/yomi017/CosPlay/resolve/'+REV+'/'
FORMAT = 'temp_data/main/Seed-8B/ByteDance-Seed_Seed-Coder-8B-Instruct_CF_7b_0/outputs_results_eval_ByteDance-Seed_Seed-Coder-8B-Instruct_CodeForces_chunk_{}.json'
ROOT = Path(__file__).resolve().parents[1]/'data'/'external_traces'
EXPECTED = (
    '093d4cea0283d8e374ce106d2374728be14f9b9029ea581f4da812e73d1a4019',
    '969eeba834fa25e971c52fe4e29b208bc8246064c2ab5ef6b4eee74502d1ecb0',
    'd5d03e6c359d1252072a2233ca65cf3b33837dc5ea34f0226af79d1fd1906ad2',
    '2d711802bb39db3997ff75bfb2f96443b0326f64a367a4cbc7b08746e5566b78',
    '7641cafa199c8f863d9c1828f6564761ced2aa9ba8bbc8e6a52645a9f2431974',
    '4caaa4f65a17b58298dfbab397843957e5984bf409fdb9a347c76af8ec92f1a4',
    '2d51c95d1c9dddfbbd6812ed1a5e19b01e966edff807673bd5238d637fb4691a',
    '0b1b23c54de7c5a3d6563a030c808d4c6240b9c3019741fd2578fe677b1feeba',
    'b353f4553a1ae43a9c0bb64a373a514c5ffb65467dfecb9a1c8c008f885c8c48',
    'a3311de488809ec45001cbc8ac673d27ffb2e17db204d925fa75953f519dd7a0',
)


def checked(path, i):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != EXPECTED[i]:
        raise ValueError("unrecognized output partition digest")
    return json.loads(raw)


def reduce_record(rec):
    ins, ys = rec['test_input'], rec['test_output']
    rows, flags = rec['test_exe_results'], rec['test_bool_table']
    m = len(ins)
    result = dict(m=m, attempted=len(rows))
    if len(ys)!=m or len(rows)!=16 or len(flags)!=16 or not all(
            isinstance(x,str) and x.strip() for x in ins+ys):
        return dict(result,excluded='schema')
    if len(set(ins))!=m:
        return dict(result,excluded='duplicate_inputs')
    if m<3:
        return dict(result,excluded='fewer_than_three')
    # One opaque benchmark test (possibly multiline) is one query unit.
    if any(len(r)!=m for r in rows+flags):
        return dict(result,excluded='unequal_lengths')
    labels = [tuple(y.split()) for y in ys]
    tables = [{y:0} for y in labels]
    valid = []
    rejected = Counter()
    for row, passed in zip(rows,flags,strict=True):
        if any(type(b) is not bool for b in passed):
            rejected['invalid_flag'] += 1
            continue
        if any(not isinstance(x,str) or not x.strip() or
               x.strip().startswith(('Traceback','Timeout Error','Runtime Error','Error:'))
               for x in row):
            rejected['missing_or_error'] += 1
            continue
        values = [tuple(x.split()) for x in row]
        if [v==y for v,y in zip(values,labels)] != passed:
            rejected['flag_disagreement'] += 1
            continue
        valid.append([t.setdefault(v,len(t)) for t,v in zip(tables,values)])
    return dict(result,partitions=valid,rejected=dict(rejected))


def fetch(url):
    for attempt in range(4):
        try:
            with urlopen(url, timeout=45) as response:
                return response.read(75_000_001)
        except OSError:
            if attempt == 3:
                raise


def run():
    manifest = json.loads(fetch(META))
    assert manifest['sha']==REV
    files = {r['rfilename']:r for r in manifest['siblings']}
    ROOT.mkdir(exist_ok=True,parents=True)
    for i in range(10):
        p = ROOT/f'chunk_{i}.json'
        filename = FORMAT.format(i)
        meta = files[filename]
        if p.exists() and checked(p,i)['blob']==meta['blobId']:
            continue
        try:
            blob = fetch(BASE+filename)
            digest = hashlib.sha256(blob).hexdigest()
            if len(blob)!=meta['size'] or len(blob)>75_000_000:
                raise ValueError("unexpected size")
            if 'lfs' in meta:
                if meta['lfs']['sha256']!=digest:
                    raise ValueError("invalid LFS digest")
            elif hashlib.sha1(b'blob '+str(len(blob)).encode()+b'\0'+blob).hexdigest()!=meta['blobId']:
                raise ValueError("wrong Git blob")
            tasks = []
            for record in json.loads(blob):
                t = reduce_record(record)
                t['task_hash'] = hashlib.sha256(record['question'].encode()).hexdigest()
                tasks.append(t)
            report = dict(revision=REV,path=filename,blob=meta['blobId'],sha256=digest,tasks=tasks)
            payload = (json.dumps(report,sort_keys=True,indent=2)+'\n').encode()
            if hashlib.sha256(payload).hexdigest()!=EXPECTED[i]:
                raise ValueError("reduction differs from recorded cohort")
            p.write_bytes(payload)
            print(i,len(tasks),Counter(t.get('excluded','eligible') for t in tasks),flush=True)
        except Exception as error:
            print(i,type(error).__name__,str(error)[:60],flush=True)
    if not all((ROOT/f'chunk_{i}.json').exists() and checked(ROOT/f'chunk_{i}.json',i)
               for i in range(10)):
        raise SystemExit('Incomplete run. Retry to fill remaining shards.')


if __name__ == '__main__':
    run()
