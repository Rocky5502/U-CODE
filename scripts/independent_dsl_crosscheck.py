"""Independent ContractPairs DSL evaluator and cross-check data.

This module deliberately reads the frozen task JSON and does not import
``ucode.contract_benchmark``.  Its evaluator uses a separate recursive
interpreter and its reference functions are written independently of the
benchmark generator.  The test module compares its results with the current
implementation.
"""

from __future__ import annotations

from hashlib import sha256
import argparse
import json
from pathlib import Path
from typing import Any, Iterable


DOMAIN = tuple(range(-8, 9))
ANCHORS = (-8, 0, 8)
OPERATORS = frozenset({"+", "-", "*", "min", "max"})
FROZEN_TASKS = Path("data/formal_verification/contract_pairs/tasks.jsonl")


def digest(value: Any) -> str:
    """Return the canonical digest used by the frozen receipts."""

    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(payload.encode("utf-8")).hexdigest()


def load_tasks(path: Path | str = FROZEN_TASKS) -> list[dict[str, Any]]:
    """Load only the frozen task records, preserving their file order."""

    source = Path(path)
    return [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines() if line]


def _validate_expression(term: Any, depth: int = 1) -> int:
    """Validate a bounded expression and return its node count."""

    if depth > 12:
        raise ValueError("expression depth exceeds 12")
    if term == "x" or (type(term) is int and -32 <= term <= 32):
        return 1
    if not isinstance(term, list) or not term or not isinstance(term[0], str):
        raise ValueError("expected integer, x, or operator array")
    operator = term[0]
    valid_arity = (operator == "abs" and len(term) == 2) or (
        operator in OPERATORS and len(term) == 3
    )
    if not valid_arity:
        raise ValueError("unknown operator or wrong arity")
    nodes = 1
    for child in term[1:]:
        nodes += _validate_expression(child, depth + 1)
    if nodes > 63:
        raise ValueError("expression exceeds 63 nodes")
    return nodes


def parse_expression(candidate: Any) -> Any:
    """Validate and return a candidate without using the production parser."""

    text = json.dumps(candidate)
    if len(text) > 4096:
        raise ValueError("expected at most 4096 characters")
    parsed = json.loads(text)
    _validate_expression(parsed)
    return parsed


def evaluate_expression(term: Any, x: int) -> int:
    """Evaluate one validated expression at one integer input."""

    if term == "x":
        return x
    if type(term) is int:
        return term
    operator = term[0]
    if operator == "abs":
        value = evaluate_expression(term[1], x)
        return value if value >= 0 else -value
    left = evaluate_expression(term[1], x)
    right = evaluate_expression(term[2], x)
    if operator == "+":
        return left + right
    if operator == "-":
        return left - right
    if operator == "*":
        return left * right
    if operator == "min":
        return left if left < right else right
    if operator == "max":
        return left if left > right else right
    raise ValueError("unknown operator")


def expression_outputs(candidate: Any, inputs: Iterable[int] = DOMAIN) -> list[int]:
    """Evaluate a candidate over the requested ordered inputs."""

    parsed = parse_expression(candidate)
    return [evaluate_expression(parsed, x) for x in inputs]


def _check_task_shape(task: dict[str, Any]) -> tuple[int, ...]:
    variant = task.get("variant")
    inputs = DOMAIN if variant == "exact" else ANCHORS if variant == "sparse" else None
    obligations = task.get("obligations")
    if (
        inputs is None
        or task.get("domain") != list(DOMAIN)
        or not isinstance(obligations, list)
        or not all(
            isinstance(pair, list)
            and len(pair) == 2
            and all(type(value) is int for value in pair)
            for pair in obligations
        )
        or tuple(pair[0] for pair in obligations) != inputs
    ):
        raise ValueError("malformed finite contract")
    return inputs


def _reference_value(group: str, x: int, k: int) -> int:
    """Evaluate the independently written mathematical reference functions."""

    if group == "affine":
        return 2 * x + k
    if group == "clamp":
        return min(k, max(-k, x))
    if group == "distance":
        return abs(x - k)
    if group == "square":
        return x * x + k
    if group == "hinge":
        return max(0, x - k)
    if group == "reflect":
        return 2 * k - x
    if group == "tent":
        return max(0, k - abs(x))
    if group == "ceiling":
        return min(x, k)
    if group == "cubic":
        return x * x * x - k
    if group == "outside":
        return max(0, abs(x) - k)
    if group == "floor":
        return max(x, -k)
    if group == "product":
        return (x + k) * (x - k)
    raise ValueError(f"unknown family {group!r}")


def reference_outputs(task: dict[str, Any]) -> list[int]:
    """Return the independent full-domain reference output vector."""

    _check_task_shape(task)
    return [_reference_value(task["group_id"], x, task["parameter"]) for x in DOMAIN]


def reference_expression(task: dict[str, Any]) -> list[Any]:
    """Construct the reference expression independently from task metadata."""

    group = task["group_id"]
    k = task["parameter"]
    if group == "affine":
        return ["+", ["*", 2, "x"], k]
    if group == "clamp":
        return ["min", k, ["max", -k, "x"]]
    if group == "distance":
        return ["abs", ["-", "x", k]]
    if group == "square":
        return ["+", ["*", "x", "x"], k]
    if group == "hinge":
        return ["max", 0, ["-", "x", k]]
    if group == "reflect":
        return ["-", 2 * k, "x"]
    if group == "tent":
        return ["max", 0, ["-", k, ["abs", "x"]]]
    if group == "ceiling":
        return ["min", "x", k]
    if group == "cubic":
        return ["-", ["*", "x", ["*", "x", "x"]], k]
    if group == "outside":
        return ["max", 0, ["-", ["abs", "x"], k]]
    if group == "floor":
        return ["max", "x", -k]
    if group == "product":
        return ["*", ["+", "x", k], ["-", "x", k]]
    raise ValueError(f"unknown family {group!r}")


def control_expressions(task: dict[str, Any]) -> dict[str, list[Any]]:
    """Construct the reference and the two fixed mutant candidates."""

    reference = reference_expression(task)
    bump = ["max", 0, ["-", 1, ["abs", ["-", "x", 1]]]]
    return {
        "reference": reference,
        "single_point": ["+", reference, bump],
        "offset": ["+", reference, 1],
    }


def verify_task(task: dict[str, Any], candidate: Any) -> dict[str, Any]:
    """Produce a receipt with the same schema as the production verifier."""

    _check_task_shape(task)
    parsed = parse_expression(candidate)
    outputs = expression_outputs(parsed)
    values = dict(zip(DOMAIN, outputs))
    witness = next(
        (
            {"x": x, "expected": expected, "actual": values[x]}
            for x, expected in task["obligations"]
            if values[x] != expected
        ),
        None,
    )
    return {
        "candidate_sha256": digest(parsed),
        "specification_sha256": digest(task),
        "outputs": outputs,
        "counterexample": witness,
        "status": "counterexample" if witness else "proved",
    }


def oracle(task: dict[str, Any], outputs: list[int]) -> bool:
    """Apply the independent first-party finite reference oracle."""

    return outputs == reference_outputs(task)


def control_rows(tasks: Iterable[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Return independent receipts and verdicts for all 288 controls."""

    rows: list[dict[str, Any]] = []
    for task in load_tasks() if tasks is None else tasks:
        for name, candidate in control_expressions(task).items():
            pair_id = f"{task['task_id']}-{name}"
            receipt = verify_task(task, candidate)
            replay = {
                "checker": "vector-v1",
                "receipt": digest(receipt),
                "replayed": True,
            }
            rows.append(
                {
                    "task_id": task["task_id"],
                    "pair_id": pair_id,
                    "control": name,
                    "candidate": candidate,
                    "receipt": receipt,
                    "replay": replay,
                    "is_correct": oracle(task, receipt["outputs"]),
                }
            )
    return rows


def metamorphic_report(tasks: Iterable[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Run deterministic algebraic and boundary checks on the independent evaluator."""

    records: list[dict[str, Any]] = []

    def check(name: str, passed: bool, count: int) -> None:
        records.append({"name": name, "passed": bool(passed), "checks": count})

    task_list = load_tasks() if tasks is None else list(tasks)
    exact_tasks = {
        (task["group_id"], task["parameter"]): task
        for task in task_list
        if task["variant"] == "exact"
    }

    affine_checks = 0
    affine_passed = True
    for (group, k), task in exact_tasks.items():
        if group != "affine":
            continue
        values = expression_outputs(reference_expression(task))
        affine_checks += len(DOMAIN) - 1
        affine_passed &= all(values[i + 1] - values[i] == 2 for i in range(len(values) - 1))
    check("affine_unit_step_difference", affine_passed, affine_checks)

    reflection_checks = 0
    reflection_passed = True
    for (group, k), task in exact_tasks.items():
        if group != "reflect":
            continue
        values = dict(zip(DOMAIN, expression_outputs(reference_expression(task))))
        for x in DOMAIN:
            mate = 2 * k - x
            if mate in values:
                reflection_checks += 1
                reflection_passed &= values[x] + values[mate] == 2 * k
        reflection_checks += 1
        reflection_passed &= values[k] == k
    check("reflection_symmetry", reflection_passed, reflection_checks)

    clamp_checks = 0
    clamp_passed = True
    for (group, k), task in exact_tasks.items():
        if group != "clamp":
            continue
        values = expression_outputs(reference_expression(task))
        clamp_checks += len(DOMAIN) * 2 + len(DOMAIN) - 1
        clamp_passed &= all(-k <= value <= k for value in values)
        clamp_passed &= all(
            values[i] <= values[i + 1] for i in range(len(values) - 1)
        )
        clamp_passed &= all(
            min(k, max(-k, value)) == value for value in values
        )
    check("clamp_bounds_monotonicity_idempotence", clamp_passed, clamp_checks)

    minmax_checks = 0
    minmax_passed = True
    for a in (-8, -3, 0, 4, 8):
        for b in (-8, -1, 2, 7):
            minmax_checks += 4
            minmax_passed &= evaluate_expression(["min", a, b], 0) == evaluate_expression(
                ["min", b, a], 0
            )
            minmax_passed &= evaluate_expression(["max", a, b], 0) == evaluate_expression(
                ["max", b, a], 0
            )
            minmax_passed &= evaluate_expression(["min", a, a], 0) == a
            minmax_passed &= evaluate_expression(["max", b, b], 0) == b
    check("min_max_commutativity_idempotence", minmax_passed, minmax_checks)

    abs_checks = 0
    abs_passed = True
    for x in DOMAIN:
        abs_checks += 3
        abs_passed &= evaluate_expression(["abs", ["abs", "x"]], x) == abs(x)
        abs_passed &= evaluate_expression(["abs", ["-", 0, "x"]], x) == abs(x)
        abs_passed &= evaluate_expression(["abs", "x"], x) >= 0
    check("absolute_value_even_nonnegative", abs_passed, abs_checks)

    boundary_checks = 0
    boundary_passed = True
    for task in exact_tasks.values():
        expression = reference_expression(task)
        for x in ANCHORS:
            boundary_checks += 1
            boundary_passed &= evaluate_expression(expression, x) == _reference_value(
                task["group_id"], x, task["parameter"]
            )
    check("boundary_inputs_match_reference", boundary_passed, boundary_checks)

    return {
        "passed": all(record["passed"] for record in records),
        "checks": records,
        "total_checks": sum(record["checks"] for record in records),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks", type=Path, default=FROZEN_TASKS)
    args = parser.parse_args()
    tasks = load_tasks(args.tasks)
    report = {
        "tasks": len(tasks),
        "controls": len(control_rows(tasks)),
        "metamorphic": metamorphic_report(tasks),
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["metamorphic"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
