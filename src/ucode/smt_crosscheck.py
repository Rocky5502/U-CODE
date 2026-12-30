"""Optional offline Z3 diagnostic for ContractPairs.

The benchmark supplies the bounded parser, tasks and replay baseline. The SMT
query uses only the parsed syntax and stated obligations. UNSAT concerns those
obligations alone. This cross-check issues no certificate or release evidence.
"""
from __future__ import annotations

from collections import Counter
import json
from typing import Iterable

from . import contract_benchmark as benchmark
from .provider_registry import ProviderResponseRecord, prompt_digest


DEFAULT_TIMEOUT_MS = 5000


def _encode(term, x):
    """Translate a validated DSL tree to a mathematical integer term."""
    import z3

    if term == "x":
        return x
    if type(term) is int:
        return z3.IntVal(term, ctx=x.ctx)
    op = term[0]
    a = _encode(term[1], x)
    if op == "abs":
        return z3.If(a < 0, -a, a)
    b = _encode(term[2], x)
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if op == "min":
        return z3.If(a <= b, a, b)
    if op == "max":
        return z3.If(a >= b, a, b)
    raise ValueError("unsupported DSL operator")


def _check_negation(expression, obligations, timeout_ms):
    """Find an obligated x where the symbolic integer expression is wrong."""
    import z3

    # Isolate model selection from earlier queries when several inputs fail.
    ctx = z3.Context()
    x = z3.Int("x", ctx=ctx)
    value = _encode(expression, x)
    solver = z3.Solver(ctx=ctx)
    solver.set(timeout=timeout_ms)
    # The equalities bound x to exactly the stated inputs, including for sparse tasks.
    solver.add(z3.Or([z3.And(x == i, value != y) for i, y in obligations]))
    result = solver.check()
    if result == z3.unknown:
        return {"smt_status": "unknown", "reason_unknown": solver.reason_unknown()}
    if result == z3.unsat:
        return {"smt_status": "unsat"}
    model = solver.model()
    point = model.eval(x).as_long()
    return {
        "smt_status": "sat",
        "counterexample": {
            "x": point,
            "expected": dict(obligations).get(point),
            "actual": model.eval(value).as_long(),
        },
    }


def _check_candidate(task, candidate_id, text, timeout_ms):
    row = {"candidate_id": candidate_id, "smt_status": "not_run", "agrees_with_replay": None}
    if text is None:
        return dict(row, status="provider_error")
    try:
        expression = benchmark.load_expression(text)
    except ValueError:
        return dict(row, status="parse_error")

    receipt = benchmark.verify(task, expression)
    if not benchmark.replay(task, expression, receipt):
        raise ValueError(f"ContractPairs replay mismatch for {task['task_id']}/{candidate_id}")
    row.update(status=receipt["status"], candidate_sha256=receipt["candidate_sha256"])
    row.update(_check_negation(expression, task["obligations"], timeout_ms))
    if row["smt_status"] == "unsat":
        row["agrees_with_replay"] = row["status"] == "proved"
    elif row["smt_status"] == "sat":
        # Replay retains the first failure. Z3 may choose any failing obligation.
        witness = row["counterexample"]
        actual = benchmark._scalar(expression, witness["x"])
        valid = (
            witness["expected"] is not None
            and actual == witness["actual"]
            and actual != witness["expected"]
        )
        row.update(
            scalar_actual=actual,
            counterexample_validated=valid,
            agrees_with_replay=valid and row["status"] == "counterexample",
        )
    return row


def _controls(tasks):
    """Use the three run_controls candidates without computing oracle labels."""
    bump = ["max", 0, ["-", 1, ["abs", ["-", "x", 1]]]]
    for task in tasks:
        program = benchmark.FAMILIES[task["group_id"]][1](task["parameter"])
        controls = {
            "reference": program,
            "single_point": ["+", program, bump],
            "offset": ["+", program, 1],
        }
        yield task, {
            f"{task['task_id']}-{name}": json.dumps(expr) for name, expr in controls.items()
        }


def _panel(tasks, receipts):
    """Bind cached requests to both variants using the witness analysis rules."""
    prompts = [(task, prompt_digest(benchmark.prompt_for(task))) for task in tasks]
    by_prompt = {prompt: {} for _, prompt in prompts}
    seen = set()
    models = {}
    for r in receipts:
        if r.request_id in seen or r.prompt_sha256 not in by_prompt:
            raise ValueError("duplicate request ID or unknown prompt digest")
        seen.add(r.request_id)
        if models.setdefault(r.provider_id, r.model_id) != r.model_id:
            raise ValueError("use a single model per provider for one panel")
        by_prompt[r.prompt_sha256][r.request_id] = (
            r.response_text if r.status == "completed" else None
        )
    if not seen:
        raise ValueError("no provider receipts supplied")
    for task, prompt in prompts:
        if by_prompt[prompt]:
            yield task, by_prompt[prompt]


def _summary(contracts):
    rows = [r for c in contracts for r in c["candidates"]]
    statuses = Counter(r["status"] for r in rows)
    smt = Counter(r["smt_status"] for r in rows)
    reasons = Counter(r["reason_unknown"] for r in rows if r["smt_status"] == "unknown")
    return {
        "tasks": len(contracts),
        "checks": len(rows),
        "status_counts": statuses,
        "replayed": statuses["proved"] + statuses["counterexample"],
        "smt_counts": {s: smt[s] for s in ("sat", "unsat", "unknown", "not_run")},
        "unknown_reasons": reasons,
        "timeouts": reasons["timeout"],
        "validated_counterexamples": sum(r.get("counterexample_validated") is True for r in rows),
        "invalid_counterexamples": sum(r.get("counterexample_validated") is False for r in rows),
        "agreements": sum(r["agrees_with_replay"] is True for r in rows),
        "disagreements": sum(r["agrees_with_replay"] is False for r in rows),
    }


def crosscheck(
    receipts: Iterable[ProviderResponseRecord] | None = None,
    *,
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
) -> dict:
    """Cross-check controls by default, or one cached panel. Return a JSON-ready report.

    Candidate status comes from the benchmark after vector replay, or describes
    a skipped request. Agreement is null for skips and solver unknowns. Timeouts
    are a subset of unknowns. An invalid SAT witness always counts as a disagreement.
    """
    try:
        import z3
    except ImportError as exc:
        raise ImportError("the optional ContractPairs SMT cross-check requires z3-solver") from exc

    if type(timeout_ms) is not int or not 1 <= timeout_ms <= 2**31 - 1:
        raise ValueError("timeout_ms must be an integer from 1 to 2147483647")
    tasks = benchmark.build_tasks()
    cases = _controls(tasks) if receipts is None else _panel(tasks, receipts)
    contracts = []
    for task, candidates in cases:
        benchmark._check_contract(task)
        contracts.append(
            {
                "task_id": task["task_id"],
                "variant": task["variant"],
                "split": task["split"],
                "specification_sha256": benchmark.digest(task),
                "candidates": [
                    _check_candidate(task, name, text, timeout_ms)
                    for name, text in sorted(candidates.items())
                ],
            }
        )
    return {
        "study_use": "engineering_diagnostic_only",
        "scope": "SMT cross-check of stated obligations only. No proof certificate is issued.",
        "benchmark": benchmark.BENCHMARK,
        "mode": "deterministic_controls" if receipts is None else "cached_panel",
        "z3_version": z3.get_version_string(),
        "timeout_ms": timeout_ms,
        "summary": _summary(contracts),
        "by_variant": {
            variant: _summary([c for c in contracts if c["variant"] == variant])
            for variant in ("exact", "sparse")
        },
        "contracts": contracts,
    }
