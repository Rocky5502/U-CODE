"""Verify public run-0 Codeforces sources and keep only anonymous full-list reductions."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha1, sha256
from http.client import HTTPException
import io
import json
from pathlib import Path
import ssl
import time
from urllib.request import HTTPSHandler, HTTPRedirectHandler, Request, build_opener

from scripts import import_benchmarks as src
from scripts.check_position_study import fingerprint
from scripts.model_import import MODELS, manifest
from scripts.model_sweep import validate_matrix

ROOT = src.ROOT.with_name("cf_replication")
DIST = ROOT.parents[1] / "dist" / "study"
META = DIST / "public_metadata" / "cosplay.json"
CACHE = DIST / "cf_reduction"
SOURCES = ROOT / "sources.json"
INVENTORY_SHA256 = "72bfcb91752660ad9573a97d2f897902ad543210c5671f72be54808e8f01d464"
REDUCTIONS = {
    "Seed": "7b07fc96970163ee2260ba370a1639ba5f44f792986d24666d440cfcae5cb95c",
    "DeepSeek": "8bce6ea2f40cd03ebf0435994c62fba88f3d5e57c7fc3e31e8c9adffde8c0465",
    "Qwen": "8e4dc30f48d8c194451e6da4e4dd2659dd8b6dea61673758387badf773522e5a",
    "ReasonFlux": "6f828616262cb8ab3aab0fec504470de007f1be6f84a7cb26ee8ccc2a17342a3",
    "AZR": "425f00b00e7651d1befc1cf53da16712c307abe0c99f641a5bf902662b645da4",
}


def inventory(public):
    if (public["id"] != "yomi017/CosPlay" or public["sha"] != src.cf.REV
            or public["private"] or public["gated"]):
        raise ValueError("unexpected public revision")
    files = {r["rfilename"]: r for r in public["siblings"]}
    if len(files) != len(public["siblings"]):
        raise ValueError("duplicate release path")
    selected = {}
    for model in MODELS:
        path = manifest(model)[0]["path"].replace("CodeContests", "CodeForces")
        pattern = path.replace("_CC_", "_CF_").replace("_chunk_0.json", "_chunk_{}.json")
        selected[model] = [files[pattern.format(i)] for i in range(10)]
    return src.encode(selected)


def sources(raw):
    if sha256(raw).hexdigest() != INVENTORY_SHA256:
        raise ValueError("source inventory differs from pinned run 0")
    selected = json.loads(raw)
    if set(selected) != set(MODELS):
        raise ValueError("wrong panel inventory")
    return selected


def verified_digest(data, meta):
    if len(data) != meta["size"]:
        raise ValueError("wrong byte count")
    digest = sha256(data).hexdigest()
    if "lfs" in meta:
        if meta["lfs"]["size"] != len(data) or meta["lfs"]["sha256"] != digest:
            raise ValueError("incorrect LFS object")
    else:
        h = sha1(f"blob {len(data)}\0".encode("ascii"))
        h.update(data)
        if h.hexdigest() != meta["blobId"]:
            raise ValueError("incorrect Git object")
    return digest


def project(record):
    task = src.project(record)
    task.pop("prefix", None)
    if "partitions" in task:
        pair = [record["test_input"], record["test_output"]]
        task["order"] = src.fingerprint(json.dumps(pair, separators=(",", ":")))
    return task


def anchor(shard):
    """Reconstruct the complete old Seed file, including all excluded records."""
    i, meta = shard["chunk"], shard["source"]
    extra = {"normalized", "test_hash", "widths", "order"}
    reduced = [{k: v for k, v in task.items() if k not in extra} for task in shard["tasks"]]
    old = dict(revision=shard["revision"], path=meta["rfilename"], blob=meta["blobId"],
               sha256=shard["sha256"], tasks=reduced)
    path = src.cf.ROOT / f"chunk_{i}.json"
    src.cf.checked(path, i)
    if src.encode(old) != path.read_bytes():
        raise ValueError(f"Seed reduction differs in chunk {i}")


class OnlyHTTPS(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise ValueError("unexpected redirect scheme")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(meta, context):
    opener = build_opener(OnlyHTTPS(), HTTPSHandler(context=context))
    request = Request(src.cf.BASE + meta["rfilename"], headers={"Accept-Encoding": "identity"})
    with opener.open(request, timeout=90) as response:
        if response.status != 200:
            raise ValueError("expected a full HTTPS response")
        return response.read(meta["size"] + 1)


def reduce_file(model, i, meta, context, attempts=10):
    for attempt in range(attempts):
        try:
            data = fetch(meta, context)
            digest = verified_digest(data, meta)
            break
        except (OSError, HTTPException, ValueError) as error:
            reason = getattr(error, "reason", error)
            print("Retry", model, i, attempt + 1, type(reason).__name__,
                  getattr(error, "code", ""), flush=True)
            if attempt + 1 == attempts:
                raise OSError("verified download failed") from None
            time.sleep(min(12, attempt + 1))
    tasks = [project(record) for record in src.array_items(io.BytesIO(data))]
    if not tasks:
        raise ValueError("empty source")
    return dict(revision=src.cf.REV, model=model, chunk=i, source=meta, sha256=digest, tasks=tasks)


def shard_path(model, i):
    return CACHE / model / f"chunk_{i}.json"


def validate_task(task):
    if (not fingerprint(task["task_hash"]) or not fingerprint(task["normalized"])
            or "test_hash" in task and not fingerprint(task["test_hash"])
            or type(task["m"]) is not int or task["m"] < 0
            or type(task["attempted"]) is not int or task["attempted"] < 0
            or "prefix" in task):
        raise ValueError("invalid question metadata")
    base = {"task_hash", "normalized", "test_hash", "m", "attempted", "widths"}
    if "partitions" in task:
        if (task.keys() != base | {"partitions", "order", "rejected"}
                or not fingerprint(task["order"]) or task["m"] < 3
                or task["widths"] != [task["m"]]):
            raise ValueError("incomplete ordered matrix")
        validate_matrix(task, task["m"])
    elif (task.get("excluded") not in {"schema", "duplicate_inputs", "fewer_than_three",
                                      "unequal_lengths"} or task.keys() - base - {"excluded"}):
        raise ValueError("invalid exclusion")


def validate_shard(shard, model, i, meta):
    if (shard["revision"] != src.cf.REV or shard["source"] != meta or shard["model"] != model
            or shard["chunk"] != i or not shard["tasks"] or not fingerprint(shard["sha256"])
            or "lfs" in meta and shard["sha256"] != meta["lfs"]["sha256"]):
        raise ValueError("source or reduction mismatch")
    for task in shard["tasks"]:
        validate_task(task)
    if model == "Seed":
        anchor(shard)


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".partial")
    tmp.write_bytes(data)
    tmp.replace(path)


def obtain(model, i, meta, context):
    dest = shard_path(model, i)
    if dest.exists():
        validate_shard(json.loads(dest.read_bytes()), model, i, meta)
        return
    shard = reduce_file(model, i, meta, context)
    validate_shard(shard, model, i, meta)
    save(dest, src.encode(shard))
    print("Verified", model, i, len(shard["tasks"]), flush=True)


def download(args):
    raw = inventory(json.loads(META.read_bytes())) if META.exists() else SOURCES.read_bytes()
    selected = sources(raw)
    if SOURCES.exists():
        sources(SOURCES.read_bytes())
    else:
        save(SOURCES, raw)
    context = ssl.create_default_context()
    if not context.cert_store_stats()["x509_ca"] and Path("/etc/ssl/cert.pem").is_file():
        context.load_verify_locations(cafile="/etc/ssl/cert.pem")
    failures = []
    with ThreadPoolExecutor(args.workers) as pool:
        jobs = {(m, i): pool.submit(obtain, m, i, selected[m][i], context)
                for i in dict.fromkeys(args.chunk) for m in dict.fromkeys(args.model)}
        for key, job in jobs.items():
            try:
                job.result()
            except (OSError, ValueError, TypeError, KeyError, HTTPException) as exc:
                print("Failed", *key, type(exc).__name__, flush=True)
                failures.append(key)
    if failures:
        raise SystemExit(f"Incomplete shards {failures}")


def assembled(model):
    return src.encode([json.loads(shard_path(model, i).read_bytes()) for i in range(10)])


def load(assemble=False):
    """Offline. Check all five reductions and independently reconstruct the Seed anchor."""
    selected = sources(SOURCES.read_bytes())
    if META.is_file() and inventory(json.loads(META.read_bytes())) != SOURCES.read_bytes():
        raise ValueError("public inventory differs from saved metadata")
    panels = {}
    for model in MODELS:
        path = ROOT / f"{model}.json"
        raw = assembled(model) if assemble else path.read_bytes()
        if sha256(raw).hexdigest() != REDUCTIONS[model]:
            raise ValueError(f"unrecognized {model} reduction")
        panels[model] = []
        for i, (shard, meta) in enumerate(zip(json.loads(raw), selected[model], strict=True)):
            validate_shard(shard, model, i, meta)
            panels[model].extend(shard["tasks"])
        if assemble and not path.exists():
            save(path, raw)
        elif assemble and path.read_bytes() != raw:
            raise ValueError(f"existing {model} panel differs")
    return panels


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--download", action="store_true", help="fetch missing public shards")
    mode.add_argument("--assemble", action="store_true", help="rebuild offline from cached shards")
    mode.add_argument("--check", action="store_true", help="verify the five saved panels offline")
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=3)
    parser.add_argument("--model", choices=MODELS, nargs="+", default=MODELS)
    parser.add_argument("--chunk", type=int, choices=range(10), nargs="+", default=range(10))
    args = parser.parse_args()
    if args.download:
        download(args)
    else:
        panels = load(args.assemble)
        print("Verified", {name: len(rows) for name, rows in panels.items()})


if __name__ == "__main__":
    main()
