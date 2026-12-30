#!/usr/bin/env python3
"""Build a response-blind, finite HumanEval input frame version 2.1.

The builder reads the existing pinned source through its validated local
loader. It parses only prompt call inputs and never consumes expected outputs,
reference implementations, upstream tests, candidates, or model responses.
Dataset code is treated as inert text and is never compiled or executed.
"""

from __future__ import annotations

import argparse
import ast
from hashlib import sha256
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import build_humaneval_query_pool as v1
from scripts import prepare_humaneval_panel as preparation


SOURCE_MANIFEST_SHA256 = "f01f3b326a55cb0b5c0e192a1fcba70f381718c2fae241d79c0b068d946da383"
POOL_SEED = 20271227
MAX_QUERY_INPUTS = 128
RULE_ID = "prompt_interface_shape_plus_requirement_cases_v2_1"
DEFAULT_OUTPUT = ROOT / "data/external_control/humaneval_query_pool_v2_1.json"

# Each list element is one positional-argument vector. These cases are
# requirements-derived inputs, not labeled examples or expected outputs.
MANDATORY_CASES = {
    7: ([['zabcx'], 'abc'],),
    12: ([['aa', 'b', 'cc']],),
    18: (['aaaaa', 'aaa'],),
    29: ([['prefix', 'xprefix', 'prelude'], 'pre'],),
    33: ([[7, -3, 5, -1, 2, 6, -1]],),
    37: ([[7, -3, 2, 5, 2, -1, 6]],),
    40: ([[0, 0, 1]], [[0, 0, 0]]),
    43: ([[1, -1, 3]], [[1, 2, 3]]),
    56: (['><'], ['<<<>>>'], ['<><><>']),
    62: ([[0, -1, 1, -1, 1]],),
}

RESTRICTIONS = {
    5: "Two positional arguments. Exact integer list length 0-4 with values -1 through 1, and delimiter in {-2, 0, 2}.",
    6: "One nonempty ASCII string of one to three balanced parenthesis groups, separated by one ASCII space; each group is at most six characters.",
    7: "A list of zero to three ASCII strings of at most five characters and a nonempty ASCII substring of one to three characters; includes a strict interior match.",
    8: "One exact-integer list of length 0-7 with values from -7 through 7, including the empty reduction case.",
    12: "One list of zero to four ASCII strings, each at most three characters; the first longest tie is mandatory.",
    14: "One nonempty ASCII string of at most six characters; empty input remains outside this frame.",
    15: "One exact integer in the inclusive range 0-127.",
    18: "An ASCII haystack of length 0-5 and a nonempty ASCII needle of length 1-3; an overlapping-match case is mandatory.",
    26: "One exact-integer list of length 0-7 with values from -4 through 7.",
    29: "A list of zero to three ASCII strings of at most seven characters and a nonempty ASCII prefix of at most three characters; longer matching and nonmatching strings are mandatory.",
    33: "One exact-integer list of length 0-7 with values from -7 through 7; divisible-by-three positions and fixed interleaved positions are represented.",
    37: "One exact-integer list of length 0-7 with values from -7 through 7; even indices and fixed interleaved odd indices are represented.",
    40: "One exact-integer list of length 0-7 with values from -7 through 7; equal values at distinct positions are retained.",
    43: "One exact-integer list of length 0-3 with values from -3 through 3 and pairwise-distinct values; original visible examples remain separate.",
    48: "One literal ASCII string of length 0-6; no case or punctuation normalization is assumed.",
    56: "One nonempty string of one to seven angle brackets; valid nested balance and a premature-closing prefix are mandatory cases.",
    58: "Two exact-integer lists, each length 0-2, with values from -1 through 1.",
    62: "One exact-integer coefficient list of length 2-5, values from -1 through 1, and a nonzero final coefficient; positive and negative coefficients at multiple degrees are mandatory.",
}


def canonical_bytes(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def _ascii_string(value: object, *, minimum: int, maximum: int) -> bool:
    return type(value) is str and value.isascii() and minimum <= len(value) <= maximum


def _integer(value: object, *, minimum: int, maximum: int) -> bool:
    return type(value) is int and minimum <= value <= maximum


def _integer_list(value: object, *, minimum_length: int, maximum_length: int,
                  minimum_value: int, maximum_value: int) -> bool:
    return (type(value) is list and minimum_length <= len(value) <= maximum_length
            and all(_integer(item, minimum=minimum_value, maximum=maximum_value)
                    for item in value))


def _balanced_parenthesis_group(group: str) -> bool:
    depth = 0
    for character in group:
        depth += 1 if character == "(" else -1
        if depth < 0:
            return False
    return depth == 0


def validate_input_domain(task_number: int, args: object) -> None:
    """Reject malformed or out-of-frame inputs without evaluating behavior."""
    if type(task_number) is not int or task_number not in RESTRICTIONS:
        raise ValueError("task is outside the fixed panel")
    if type(args) is not list:
        raise ValueError("arguments must be a literal positional-argument list")
    try:
        v1.encode_literal(args)
    except ValueError as exc:
        raise ValueError("arguments exceed finite literal bounds") from exc

    valid = False
    if task_number == 5:
        valid = (len(args) == 2 and _integer_list(args[0], minimum_length=0, maximum_length=4,
                                                    minimum_value=-1, maximum_value=1)
                 and type(args[1]) is int and args[1] in {-2, 0, 2})
    elif task_number == 6:
        if len(args) == 1 and _ascii_string(args[0], minimum=1, maximum=20):
            groups = args[0].split(" ")
            valid = (1 <= len(groups) <= 3 and all(
                1 <= len(group) <= 6 and set(group) <= {"(", ")"}
                and _balanced_parenthesis_group(group) for group in groups
            ))
    elif task_number == 7:
        valid = (len(args) == 2 and type(args[0]) is list and len(args[0]) <= 3
                 and all(_ascii_string(item, minimum=0, maximum=5) for item in args[0])
                 and _ascii_string(args[1], minimum=1, maximum=3))
    elif task_number == 8:
        valid = len(args) == 1 and _integer_list(args[0], minimum_length=0, maximum_length=7,
                                                  minimum_value=-7, maximum_value=7)
    elif task_number == 12:
        valid = (len(args) == 1 and type(args[0]) is list and len(args[0]) <= 4
                 and all(_ascii_string(item, minimum=0, maximum=3) for item in args[0]))
    elif task_number == 14:
        valid = len(args) == 1 and _ascii_string(args[0], minimum=1, maximum=6)
    elif task_number == 15:
        valid = len(args) == 1 and _integer(args[0], minimum=0, maximum=127)
    elif task_number == 18:
        valid = (len(args) == 2 and _ascii_string(args[0], minimum=0, maximum=5)
                 and _ascii_string(args[1], minimum=1, maximum=3))
    elif task_number == 26:
        valid = len(args) == 1 and _integer_list(args[0], minimum_length=0, maximum_length=7,
                                                  minimum_value=-4, maximum_value=7)
    elif task_number == 29:
        valid = (len(args) == 2 and type(args[0]) is list and len(args[0]) <= 3
                 and all(_ascii_string(item, minimum=0, maximum=7) for item in args[0])
                 and _ascii_string(args[1], minimum=1, maximum=3))
    elif task_number in (33, 37, 40):
        valid = len(args) == 1 and _integer_list(args[0], minimum_length=0, maximum_length=7,
                                                  minimum_value=-7, maximum_value=7)
    elif task_number == 43:
        valid = (len(args) == 1 and _integer_list(args[0], minimum_length=0, maximum_length=3,
                                                  minimum_value=-3, maximum_value=3)
                 and len(args[0]) == len(set(args[0])))
    elif task_number == 48:
        valid = len(args) == 1 and _ascii_string(args[0], minimum=0, maximum=6)
    elif task_number == 56:
        valid = (len(args) == 1 and _ascii_string(args[0], minimum=1, maximum=7)
                 and set(args[0]) <= {"<", ">"})
    elif task_number == 58:
        valid = (len(args) == 2 and all(
            _integer_list(item, minimum_length=0, maximum_length=2,
                          minimum_value=-1, maximum_value=1) for item in args
        ))
    elif task_number == 62:
        valid = (len(args) == 1 and _integer_list(args[0], minimum_length=2, maximum_length=5,
                                                  minimum_value=-1, maximum_value=1)
                 and args[0][-1] != 0)
    if not valid:
        raise ValueError(f"input is outside the finite primary domain for HumanEval/{task_number}")


def extract_prompt_call_inputs(prompt: str, entry_point: str) -> list[list]:
    """Parse only positional call literals from prompt doctests.

    Only ``>>>`` call-source lines and their immediate ``...`` continuations
    are inspected. Expected-output lines are not passed to a doctest parser or
    otherwise used. This function never evaluates a function or dataset source.
    """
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
        source_blocks = []
        lines = docstring.splitlines()
        index = 0
        while index < len(lines):
            stripped = lines[index].lstrip()
            if not stripped.startswith(">>>"):
                index += 1
                continue
            if not stripped.startswith(">>> "):
                raise ValueError("prompt call line must use a spaced doctest prompt")
            source = [stripped[4:]]
            index += 1
            while index < len(lines):
                continuation = lines[index].lstrip()
                if not continuation.startswith("... "):
                    break
                source.append(continuation[4:])
                index += 1
            source_blocks.append("\n".join(source))
        if not 1 <= len(source_blocks) <= 20:
            raise ValueError("prompt example count is outside limits")
        inputs = []
        seen = set()
        for source in source_blocks:
            expression = ast.parse(source, mode="eval").body
            if (not isinstance(expression, ast.Call)
                    or not isinstance(expression.func, ast.Name)
                    or expression.func.id != entry_point or expression.keywords
                    or any(isinstance(arg, ast.Starred) for arg in expression.args)):
                raise ValueError("prompt example must call the selected entry point with positional literals")
            args = [ast.literal_eval(argument) for argument in expression.args]
            v1.encode_literal(args)
            key = canonical_bytes(args)
            if key in seen:
                raise ValueError("prompt contains duplicate visible call inputs")
            seen.add(key)
            inputs.append(args)
        return inputs
    except (SyntaxError, TypeError, RecursionError) as exc:
        raise ValueError("prompt examples must contain bounded literal call syntax") from exc


def _selected_inputs(task_number: int, prompt_inputs: list[list]) -> tuple[list[list], list[int]]:
    visible = {canonical_bytes(args) for args in prompt_inputs}
    selected: list[list] = []
    seen = set()
    mandatory_ids = []

    for args in MANDATORY_CASES.get(task_number, ()):
        validate_input_domain(task_number, args)
        key = canonical_bytes(args)
        if key in visible:
            raise ValueError("mandatory input duplicates a visible prompt call")
        if key in seen:
            raise ValueError("duplicate mandatory input case")
        seen.add(key)
        mandatory_ids.append(len(selected))
        selected.append(args)

    for args in v1.generated_inputs(task_number):
        key = canonical_bytes(args)
        if key in visible or key in seen:
            continue
        validate_input_domain(task_number, args)
        if len(selected) == MAX_QUERY_INPUTS:
            break
        seen.add(key)
        selected.append(args)
    if not selected:
        raise ValueError("finite input frame unexpectedly empty")
    if len(selected) > MAX_QUERY_INPUTS:
        raise ValueError("mandatory cases exceed the per-task input cap")
    return selected, mandatory_ids


def build_pool(records: dict, *, source_manifest_sha256: str) -> dict:
    if source_manifest_sha256 != SOURCE_MANIFEST_SHA256:
        raise ValueError("source manifest digest differs from the exact pinned panel")
    tasks = []
    for number, entry in preparation.SELECTED_TASKS:
        task_id = f"HumanEval/{number}"
        record = records.get(task_id)
        if (not isinstance(record, dict) or record.get("task_id") != task_id
                or record.get("entry_point") != entry or type(record.get("prompt")) is not str):
            raise ValueError("selected source identity does not match the fixed panel")
        prompt_inputs = extract_prompt_call_inputs(record["prompt"], entry)
        query_inputs, mandatory_ids = _selected_inputs(number, prompt_inputs)
        tasks.append({
            "task_id": task_id,
            "entry_point": entry,
            "prompt_sha256": sha256(record["prompt"].encode("utf-8")).hexdigest(),
            "additional_query_restrictions": RESTRICTIONS[number],
            "mandatory_input_ids": mandatory_ids,
            "query_inputs": [
                {"input_id": index, "args": args}
                for index, args in enumerate(query_inputs)
            ],
            "query_input_count": len(query_inputs),
            "input_sha256": sha256(canonical_bytes(query_inputs)).hexdigest(),
        })
    return {
        "schema_version": 2,
        "frame_version": "2.1",
        "scope": "response_blind_finite_functional_input_frame",
        "source_repository": preparation.SOURCE_REPOSITORY,
        "source_commit": preparation.SOURCE_COMMIT,
        "source_manifest_sha256": source_manifest_sha256,
        "selection_rule": RULE_ID,
        "selection_seed": POOL_SEED,
        "maximum_additional_inputs_per_task": MAX_QUERY_INPUTS,
        "tasks": tasks,
    }


def serialize_pool(result: dict) -> bytes:
    return (json.dumps(result, indent=2, sort_keys=True, ensure_ascii=True,
                       allow_nan=False) + "\n").encode("ascii")


def load_pinned_records():
    """Reuse v1's validated local source loader without using its answer parser."""
    records, digest = v1.load_pinned_records()
    if digest != SOURCE_MANIFEST_SHA256:
        raise ValueError("validated source manifest digest changed")
    return records, digest


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)
    try:
        records, manifest_digest = load_pinned_records()
        result = build_pool(records, source_manifest_sha256=manifest_digest)
        target = preparation.checked_path(args.output)
        if target.suffix != ".json":
            raise ValueError("input-pool destination requires a .json suffix")
        preparation.publish_bytes(target, serialize_pool(result))
    except (ValueError, OSError) as exc:
        print(f"HumanEval v2 input-pool construction failed. {exc}", file=sys.stderr)
        return 2
    payload = serialize_pool(result)
    print(json.dumps({
        "tasks": len(result["tasks"]),
        "query_inputs": sum(row["query_input_count"] for row in result["tasks"]),
        "mandatory_inputs": sum(len(row["mandatory_input_ids"]) for row in result["tasks"]),
        "output_sha256": sha256(payload).hexdigest(),
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
