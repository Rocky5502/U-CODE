#!/usr/bin/env python3
"""Build an offline HumanEval input frame without evaluating any source code.

Visible prompt examples are parsed as inert literals. Additional inputs are
authored from public prompt interfaces and deterministic strata. Reference
implementations, hidden tests, model responses and held-out answers have no
role in choosing inputs. This is an exploratory finite input frame.
"""

from __future__ import annotations

import argparse
import ast
from collections import deque
import doctest
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import prepare_humaneval_panel as preparation


POOL_SEED = 20271227
MAX_QUERY_INPUTS = 128
MAX_LITERAL_DEPTH = 12
MAX_LITERAL_NODES = 4096
MAX_LITERAL_STRING_BYTES = 4096
RULE_ID = "prompt_interface_strata_v1"
RESTRICTIONS = {
    5: "Integer lists and integer delimiters, with empty and repeated-value lists included.",
    6: "One or more nonempty balanced parenthesis groups, separated by exactly one ASCII space.",
    7: "Lists of ASCII strings and nonempty ASCII substrings. Ordering and repeated strings are retained.",
    8: "Integer lists, including the explicitly specified empty sum and product case.",
    12: "Lists of ASCII strings, including empty lists and equal-length ties.",
    14: "Additional inputs are nonempty ASCII strings. The empty-string convention is outside this frame.",
    15: "Nonnegative integers no greater than 127.",
    18: "ASCII haystacks and nonempty ASCII needles. Empty haystacks and overlapping matches are included.",
    26: "Integer lists with unique, repeated and interleaved repeated values. All occurrences of a repeated value must be removed.",
    29: "Lists of ASCII strings and nonempty ASCII prefixes. Ordering and repeated strings are retained.",
    33: "Integer lists of several lengths, including lengths beyond the second divisible-by-three position.",
    37: "Integer lists of several lengths, including lengths beyond the second even position.",
    40: "Integer lists. The prompt example with two equal ones disambiguates distinct positions from distinct values.",
    43: "Additional query lists have pairwise distinct integer values. Original visible examples remain unchanged.",
    48: "Literal ASCII strings, including the explicitly illustrated empty string. No case or punctuation normalization is assumed.",
    56: "Additional inputs are nonempty strings containing only angle brackets.",
    58: "Pairs of integer lists, including empty lists, duplicates, negative values and reversed orderings.",
    62: "At least two integer coefficients with a nonzero final coefficient. Empty, constant and trailing-zero representations are excluded.",
}


def canonical_bytes(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def encode_literal(value: object) -> dict:
    """Preserve declared Python value types in bounded JSON-compatible data."""
    remaining = MAX_LITERAL_NODES

    def encode(item, depth):
        nonlocal remaining
        remaining -= 1
        if remaining < 0 or depth > MAX_LITERAL_DEPTH:
            raise ValueError("literal exceeds structural limits")
        kind = type(item)
        if item is None:
            return {"type": "none"}
        if kind is bool:
            return {"type": "bool", "value": item}
        if kind is int:
            if not -(1 << 63) <= item < (1 << 63):
                raise ValueError("integer exceeds signed 64-bit frame")
            return {"type": "int", "value": item}
        if kind is str:
            try:
                raw = item.encode("utf-8")
            except UnicodeError as exc:
                raise ValueError("literal contains invalid Unicode") from exc
            if len(raw) > MAX_LITERAL_STRING_BYTES:
                raise ValueError("string exceeds byte limit")
            return {"type": "str", "value": item}
        if kind in (list, tuple):
            if len(item) > MAX_LITERAL_NODES:
                raise ValueError("container exceeds item limit")
            return {"type": "list" if kind is list else "tuple",
                    "items": [encode(child, depth + 1) for child in item]}
        raise ValueError("unsupported literal value type")

    return encode(value, 0)


def extract_visible_examples(prompt: str, entry_point: str, task_id: str) -> list[dict]:
    """Read doctest syntax and literals without compiling or executing it."""
    if type(prompt) is not str or len(prompt.encode("utf-8")) > preparation.MAX_FIELD_BYTES:
        raise ValueError("prompt must be bounded text")
    try:
        tree = ast.parse(prompt, mode="exec")
        functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
        if len(functions) != 1 or functions[0].name != entry_point:
            raise ValueError("prompt must contain the selected entry point")
        docstring = ast.get_docstring(functions[0])
        if not docstring:
            raise ValueError("prompt function must have a docstring")
        examples = doctest.DocTestParser().get_examples(docstring)
        if not 1 <= len(examples) <= 20:
            raise ValueError("prompt example count is outside limits")
        result = []
        seen = set()
        for example in examples:
            call = ast.parse(example.source, mode="eval").body
            if (not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name)
                    or call.func.id != entry_point or call.keywords
                    or any(isinstance(arg, ast.Starred) for arg in call.args)):
                raise ValueError("example must call the selected function with positional literals")
            args = [ast.literal_eval(arg) for arg in call.args]
            encode_literal(args)
            wanted = example.want.strip()
            if not wanted:
                if task_id != "HumanEval/12" or entry_point != "longest" or args != [[]]:
                    raise ValueError("unexplained blank example output")
                expected = None
            else:
                expected = ast.literal_eval(wanted)
            encoded = encode_literal(expected)
            key = canonical_bytes(args)
            if key in seen:
                raise ValueError("duplicate visible example input")
            seen.add(key)
            result.append({"args": args, "expected": encoded})
        return result
    except (SyntaxError, TypeError, RecursionError) as exc:
        raise ValueError("prompt examples must contain bounded literal syntax") from exc


def stratified_inputs(task_number: int, strata: dict[str, list[list]], *, limit=MAX_QUERY_INPUTS) -> list[list]:
    """Round-robin input strata after deterministic, answer-free hash ordering."""
    if type(limit) is not int or not 1 <= limit <= MAX_QUERY_INPUTS:
        raise ValueError("input limit is outside the fixed bound")
    queues = []
    for name in sorted(strata):
        unique = {canonical_bytes(args): args for args in strata[name]}
        ranked = sorted(unique, key=lambda key: (
            sha256(canonical_bytes([POOL_SEED, task_number, name]) + key).digest(), key))
        queues.append(deque(unique[key] for key in ranked))
    result = []
    seen = set()
    while len(result) < limit and any(queues):
        for queue in queues:
            while queue:
                args = queue.popleft()
                key = canonical_bytes(args)
                if key not in seen:
                    encode_literal(args)
                    seen.add(key)
                    result.append(args)
                    break
            if len(result) == limit:
                break
    return sorted(result, key=canonical_bytes)


def _lists(alphabet, sizes):
    for size in sizes:
        for values in product(alphabet, repeat=size):
            yield list(values)


def _strings(alphabet, sizes):
    for size in sizes:
        for values in product(alphabet, repeat=size):
            yield "".join(values)


def generated_inputs(task_number: int) -> list[list]:
    """Generate the authored finite frame using input shapes only."""
    if type(task_number) is not int or task_number not in RESTRICTIONS:
        raise ValueError("task is outside the screened panel")
    strata: dict[str, list[list]] = {}

    def add(name, args):
        strata.setdefault(str(name), []).append(args)

    if task_number == 5:
        for values in _lists((-1, 0, 1), range(5)):
            for delimiter in (-2, 0, 2):
                add(len(values), [values, delimiter])
    elif task_number == 6:
        groups = ("()", "(())", "()()", "(()())", "((()))", "(())()")
        for size in range(1, 4):
            for parts in product(groups, repeat=size):
                add(size, [" ".join(parts)])
    elif task_number in (7, 29):
        for values in _lists(("", "a", "ab", "ba", "bb"), range(4)):
            for text in ("a", "b", "ab", "ba"):
                add(len(values), [values, text])
    elif task_number in (8, 26, 33, 37, 40):
        for values in _lists((-1, 0, 1), range(5)):
            add(len(values), [values])
        for values in ([3, 2, 1, 0, -1, -2, -3], [2, -1, 0, 2, -1, 1, 0],
                       [4, 4, 4, -2, -2, -2], [1, 2, 3, 4, 5, 6, 7]):
            add("boundary", [values])
    elif task_number == 12:
        for values in _lists(("", "a", "b", "ab", "ba", "abc"), range(4)):
            add(len(values), [values])
    elif task_number in (14, 48, 56):
        alphabet = "<>" if task_number == 56 else "ab"
        sizes = range(1, 8) if task_number == 56 else range(1 if task_number == 14 else 0, 7)
        for text in _strings(alphabet, sizes):
            add(len(text), [text])
        if task_number in (14, 48):
            for text in ("Aba", "A A", "a b", "a!a", "ab!ba", "a  a"):
                add("literal_ascii", [text])
    elif task_number == 15:
        for value in range(128):
            add(value // 16, [value])
    elif task_number == 18:
        for text in _strings("ab", range(6)):
            for needle in _strings("ab", range(1, 4)):
                add(f"{len(text)}-{len(needle)}", [text, needle])
    elif task_number == 43:
        for values in _lists((-3, -2, -1, 0, 1, 2, 3), range(4)):
            if len(values) == len(set(values)):
                add(len(values), [values])
    elif task_number == 58:
        values = list(_lists((-1, 0, 1), range(3)))
        for left in values:
            for right in values:
                add(f"{len(left)}-{len(right)}", [left, right])
    elif task_number == 62:
        for values in _lists((-1, 0, 1), range(2, 6)):
            if values[-1] != 0:
                add(len(values), [values])
    return stratified_inputs(task_number, strata)


def build_pool(records: dict, *, source_manifest_sha256: str) -> dict:
    if (type(source_manifest_sha256) is not str or len(source_manifest_sha256) != 64
            or any(char not in "0123456789abcdef" for char in source_manifest_sha256)):
        raise ValueError("source manifest digest must be lowercase SHA-256")
    tasks = []
    for number, entry in preparation.SELECTED_TASKS:
        task_id = f"HumanEval/{number}"
        record = records.get(task_id)
        if not isinstance(record, dict) or record.get("task_id") != task_id or record.get("entry_point") != entry:
            raise ValueError("selected source identity does not match the fixed panel")
        visible = extract_visible_examples(record["prompt"], entry, task_id)
        observed = {canonical_bytes(row["args"]) for row in visible}
        inputs = [args for args in generated_inputs(number) if canonical_bytes(args) not in observed]
        tasks.append({
            "task_id": task_id,
            "entry_point": entry,
            "prompt_sha256": sha256(record["prompt"].encode("utf-8")).hexdigest(),
            "additional_query_restrictions": RESTRICTIONS[number],
            "visible_examples": visible,
            "query_inputs": [{"input_id": index, "args": args} for index, args in enumerate(inputs)],
            "query_input_count": len(inputs),
            "input_sha256": sha256(canonical_bytes(inputs)).hexdigest(),
        })
    return {
        "schema_version": 1,
        "scope": "exploratory_functional_query_frame",
        "source_repository": preparation.SOURCE_REPOSITORY,
        "source_commit": preparation.SOURCE_COMMIT,
        "source_manifest_sha256": source_manifest_sha256,
        "selection_rule": RULE_ID,
        "selection_seed": POOL_SEED,
        "maximum_additional_inputs_per_task": MAX_QUERY_INPUTS,
        "oracle_status": "held_out_answers_absent",
        "output_comparison": "type_preserving_bounded_literals",
        "blank_example_rule": "HumanEval/12 longest([]) has expected None as explicitly stated in its prose",
        "guarantee_scope": "Any uniform inspection floor concerns only each declared finite input frame.",
        "independent_oracle_adjudication": False,
        "formal_proof": False,
        "tasks": tasks,
    }


def serialize_pool(result: dict) -> bytes:
    return (json.dumps(result, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")


def load_pinned_records():
    cache = ROOT / "runs/humaneval" / preparation.SOURCE_COMMIT
    compressed = preparation.read_bounded(cache / "HumanEval.jsonl.gz", preparation.MAX_COMPRESSED_BYTES)
    license_bytes = preparation.read_bounded(cache / "LICENSE", preparation.MAX_LICENSE_BYTES)
    manifest = preparation.build_manifest(compressed, license_bytes)
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    existing = ROOT / "data/external_control/humaneval_panel_manifest.json"
    if existing.read_bytes() != manifest_bytes:
        raise ValueError("source panel manifest does not match the validated pinned files")
    records, _ = preparation.parse_records(compressed)
    return records, sha256(manifest_bytes).hexdigest()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "data/external_control/humaneval_query_pool.json")
    args = parser.parse_args(argv)
    try:
        records, manifest_digest = load_pinned_records()
        result = build_pool(records, source_manifest_sha256=manifest_digest)
        target = preparation.checked_path(args.output)
        if target.suffix != ".json":
            raise ValueError("input-pool destination requires a .json suffix")
        preparation.publish_bytes(target, serialize_pool(result))
    except (ValueError, OSError) as exc:
        print(f"HumanEval input-pool construction failed. {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"tasks": len(result["tasks"]),
                      "visible_examples": sum(len(row["visible_examples"]) for row in result["tasks"]),
                      "query_inputs": sum(row["query_input_count"] for row in result["tasks"]),
                      "output_sha256": sha256(serialize_pool(result)).hexdigest()}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
