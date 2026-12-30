"""Post-hoc syntax sensitivity only. No changes to receipts or primary scoring."""
import argparse
from collections import Counter
import json
from pathlib import Path

from ucode.contract_benchmark import build_tasks, load_expression, oracle, prompt_for, replay, verify
from ucode.provider_registry import prompt_digest, read_jsonl


def _unique(fields):
    if len(dict(fields)) != len(fields):
        raise ValueError("duplicate key")
    return dict(fields)


def normalize(text):
    """Recognize two wrapper names and two explicit operator representations."""
    if len(text) > 4096:
        raise ValueError("oversized")
    def convert(node, depth):
        if depth > 12:
            raise ValueError("too deep")
        if type(node) is dict:
            if set(node) == {"args", "op"} and type(node["args"]) is list:
                node = [node["op"], *node["args"]]
            elif set(node) == {"left", "op", "right"}:
                node = [node["op"], node["left"], node["right"]]
            else:
                raise ValueError("unsupported object")
        if type(node) is list and node:
            return [node[0], *(convert(v, depth + 1) for v in node[1:])]
        return node
    try:
        obj = json.loads(text, object_pairs_hook=_unique)
        if type(obj) is dict and len(obj) == 1 and set(obj) <= {"expr", "expression"}:
            obj = next(iter(obj.values()))
        return load_expression(json.dumps(convert(obj, 1)))
    except RecursionError as error:
        raise ValueError("too deep") from error


def audit(records):
    tasks = {prompt_digest(prompt_for(t)): t for t in build_tasks() if t["variant"] == "sparse"}
    stats = Counter()
    for r in records:
        if r.status == "failed":
            continue
        try:
            load_expression(r.response_text)
            continue
        except ValueError:
            stats["original_parse_failures"] += 1
        try:
            program = normalize(r.response_text)
        except ValueError:
            stats["still_invalid"] += 1
            continue
        task = tasks[r.prompt_sha256]
        receipt = verify(task, program)
        if not replay(task, program, receipt):
            raise ValueError("replay mismatch")
        stats["recovered"] += 1
        correct = oracle(task, receipt["outputs"])
        stats["recovered_correct"] += int(correct)
        stats["recovered_wrong_sparse_proofs"] += int(not correct and receipt["status"] == "proved")
    return dict(stats)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipts", type=Path, nargs="+", required=True)
    args = parser.parse_args()
    print(json.dumps(audit(r for path in args.receipts for r in read_jsonl(path)), sort_keys=True))
