"""Safe facade for selecting and auditing one added finite-domain obligation.

Selection is frozen from candidates that prove a visible contract. The paired
full contract is accepted only by the separate audit step.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from types import MappingProxyType
from typing import Mapping, Sequence

from .contract_benchmark import DOMAIN, _check_contract, digest, replay, verify
from .query_baselines import BASELINE_ORDER, Candidate, CandidatePanel, choose_queries


def _paired_contract(sparse: dict, full: dict) -> None:
    if not isinstance(full, dict):
        raise ValueError("full contract must be an object")
    shared = ("group_id", "parameter", "intent", "domain")
    if (sparse.get("variant") != "sparse" or full.get("variant") != "exact"
            or any(sparse.get(key) != full.get(key) for key in shared)
            or full.get("domain") != list(DOMAIN)):
        raise ValueError("contracts are not a matching sparse/exact pair")


@dataclass(frozen=True)
class Selection:
    sparse_sha256: str
    candidate_expressions: tuple[str, ...]
    candidate_outputs: tuple[tuple[int, ...], ...]
    inputs: tuple[int, ...]
    laws: Mapping[str, tuple[tuple[int, Fraction], ...]]
    selected: Mapping[str, int | None]
    query_spend: Mapping[str, int]
    rejected: int
    unanimous: bool


def select(sparse_task: dict, expressions: Sequence[object], *, seed: int = 0) -> Selection:
    """Verify candidates against sparse evidence and freeze all query laws."""
    if sparse_task.get("variant") != "sparse":
        raise ValueError("selection requires a sparse contract")
    _check_contract(sparse_task)
    if type(seed) is not int:
        raise TypeError("seed must be an integer")
    if not isinstance(expressions, (list, tuple)):
        raise TypeError("expressions must be a list or tuple")
    approved = []
    rejected = 0
    serializations = []
    for expression in expressions:
        try:
            receipt = verify(sparse_task, expression)
        except (TypeError, ValueError):
            rejected += 1
            continue
        if receipt["status"] != "proved":
            rejected += 1
            continue
        if not replay(sparse_task, expression, receipt):
            raise ValueError("candidate verification replay failed")
        outputs = tuple(receipt["outputs"])
        approved.append((expression, outputs))
        serializations.append(digest(expression))
    free = tuple(x for x in DOMAIN if x not in {x for x, _ in sparse_task["obligations"]})
    panel = CandidatePanel(
        free,
        tuple(Candidate(f"candidate-{index}", tuple(outputs[x + 8] for x in free))
              for index, (_expression, outputs) in enumerate(approved)),
    )
    choices = choose_queries(panel, seed=seed)
    laws = {name: tuple(choices[name].choice_distribution) for name in BASELINE_ORDER}
    selected = {name: choices[name].selected_input for name in BASELINE_ORDER}
    spends = {name: choices[name].query_spend for name in BASELINE_ORDER}
    behavior_count = len({outputs for _, outputs in approved})
    return Selection(
        sparse_sha256=digest(sparse_task),
        candidate_expressions=tuple(serializations),
        candidate_outputs=tuple(outputs for _, outputs in approved),
        inputs=free,
        laws=MappingProxyType(laws),
        selected=MappingProxyType(selected),
        query_spend=MappingProxyType(spends),
        rejected=rejected,
        unanimous=behavior_count == 1,
    )


def audit(selection: Selection, full_task: dict) -> dict:
    """Compare a frozen selection with the paired full-domain reference."""
    if not isinstance(selection, Selection):
        raise TypeError("selection must come from framework.select")
    if full_task.get("variant") != "exact" or full_task.get("domain") != list(DOMAIN):
        raise ValueError("audit requires a full-domain contract")
    _check_contract(full_task)
    sparse_obligations = [
        [x, y] for x, y in full_task["obligations"] if x in {-8, 0, 8}
    ]
    paired = dict(
        full_task,
        task_id=full_task["task_id"].removesuffix("-exact") + "-sparse",
        variant="sparse",
        obligations=sparse_obligations,
    )
    if digest(paired) != selection.sparse_sha256:
        raise ValueError("audit contract does not match the frozen selection")
    truth = tuple(y for _x, y in full_task["obligations"])
    wrong = tuple(outputs != truth for outputs in selection.candidate_outputs)
    expected = {}
    for name, law in selection.laws.items():
        hits = Fraction()
        for x, probability in law:
            position = x + 8
            hits += probability * sum(
                is_wrong and outputs[position] != truth[position]
                for is_wrong, outputs in zip(wrong, selection.candidate_outputs)
            )
        expected[name] = hits
    return {
        "proved_candidates": len(selection.candidate_outputs),
        "rejected_candidates": selection.rejected,
        "wrong": sum(wrong),
        "unanimous": selection.unanimous,
        "query_spend": dict(selection.query_spend),
        "expected_hits": MappingProxyType(expected),
    }
