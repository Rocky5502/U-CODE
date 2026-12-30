"""Check pinned Code2Inv metadata and optionally compare local files, without executing them."""
from __future__ import annotations

import argparse
from hashlib import sha1, sha256
import json
from pathlib import Path
import re

INDEX = Path("data/formal_verification/code2inv_index.json")
TREE = "336a7063ae0d6313a6993dfb897766d01d5ba41a"


def paths(number):
    return [f"benchmarks/C_instances/c/{number}.c", f"benchmarks/C_instances/c_smt2/{number}.c.smt"]


def build_index(tree):
    if tree["sha"] != TREE or tree["truncated"] is not False:
        raise ValueError("wrong or incomplete Git tree")
    files = {r["path"]: r for r in tree["tree"] if r["type"] == "blob"}
    return {
        "source": "https://github.com/PL-ML/code2inv",
        "git_tree": TREE,
        "status": "catalog_only",
        "pairs": [
            {
                "task_id": f"code2inv-{i}",
                "files": [
                    {"path": name, "size": files[name]["size"], "git_blob": files[name]["sha"]}
                    for name in paths(i)
                ],
            }
            for i in range(1, 134)
        ],
    }


def check_index(index, checkout=None):
    if index["git_tree"] != TREE or index["status"] != "catalog_only" or len(index["pairs"]) != 133:
        raise ValueError("expected 133 catalog pairs from pinned tree")
    hashes = {}
    for i, row in enumerate(index["pairs"], start=1):
        if row["task_id"] != f"code2inv-{i}" or [f["path"] for f in row["files"]] != paths(i):
            raise ValueError(f"bad pairing or file path at task {i}")
        for item in row["files"]:
            if (
                not re.fullmatch("[a-f0-9]{40}", item["git_blob"])
                or not 0 < item["size"] <= 1_000_000
            ):
                raise ValueError("invalid Git object metadata")
            if checkout is None:
                continue
            path = (checkout / item["path"]).resolve(strict=True)
            if (
                not path.is_relative_to(checkout.resolve())
                or not path.is_file()
                or path.stat().st_size != item["size"]
            ):
                raise ValueError(f'unexpected local file for {item["path"]}')
            data = path.read_bytes()
            # Git blob identifiers match the upstream object format, not signatures.
            blob = sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()
            if blob != item["git_blob"]:
                raise ValueError(f'file differs from pinned Git object: {item["path"]}')
            hashes[item["path"]] = sha256(data).hexdigest()
    return hashes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, help="existing upstream working directory")
    parser.add_argument(
        "--tree-json", type=Path, help="compare with a saved recursive GitHub tree response"
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    index = json.loads(INDEX.read_text(encoding="utf-8"))
    if (
        args.tree_json
        and build_index(json.loads(args.tree_json.read_text(encoding="utf-8"))) != index
    ):
        parser.error("metadata differs from the saved upstream tree")
    hashes = check_index(index, args.checkout)
    summary = {
        "pairs": len(index["pairs"]),
        "matched_local_files": len(hashes),
        "qualified_tasks": 0,
        "compared_tree_metadata": bool(args.tree_json),
        "git_tree": TREE,
    }
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(dict(summary, files_sha256=hashes), indent=2) + "\n", encoding="utf-8"
        )
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
