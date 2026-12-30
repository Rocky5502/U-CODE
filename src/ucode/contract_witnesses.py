"""Offline, finite-sample specification witnesses for ContractPairs.

For one visible contract let U be its unconstrained inputs and V the set of
distinct full-domain behaviors with replayed proofs. For each replayed c,
P_c = V minus {c}. Counterexamples can be compared to V but never enter V.
We report both Pr_{p in P_c}[p|U != c|U] and the more informative mean of
d_c(x) = Pr_{p in P_c}[p(x) != c(x)] over U. Among proved candidates the
first quantity is always one if a distinct peer exists. Both draws are
uniform. These scores describe disagreement and cannot establish correctness.

Point selection uses all of V, once per contract. If the true behavior were
uniform on V and answers noiseless, an answer y at x would retain n_y of
N = |V| behaviors with probability n_y/N. Thus the expected eliminated
fraction is 1 - sum_y (n_y/N)^2, the disagreement of two independent draws
with replacement. Neither representativeness nor truth in V is guaranteed.
Only one_point_audit consults the benchmark's evaluator functions.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
import json
from typing import Iterable, Mapping

from . import contract_benchmark as benchmark
from .provider_registry import ProviderResponseRecord, prompt_digest


Behavior = tuple[int, ...]


@dataclass(frozen=True)
class ContractWitnesses:
    """The point and the behaviors used for the later audit are immutable."""

    task_id: str
    group_id: str
    parameter: int
    variant: str
    split: str
    free_inputs: tuple[int, ...]
    versions: frozenset[Behavior]
    candidates: tuple[dict, ...]
    partition_disagreement: dict[int, float | None]
    maximizers: tuple[int, ...]
    selected_x: int | None
    fixed_x: int | None


def _value(behavior: Behavior, x: int) -> int:
    return behavior[x - benchmark.DOMAIN[0]]


def _select_point(columns, n):
    """Use only output counts at free inputs. Rank integer numerators exactly."""
    if not n:
        return dict.fromkeys(columns), (), None
    pairs = {
        x: n * n - sum(size * size for size in counts.values()) for x, counts in columns.items()
    }
    scores = {x: count / (n * n) for x, count in pairs.items()}
    best = max(pairs.values(), default=0)
    ties = tuple(sorted(x for x in pairs if pairs[x] == best))
    # A singleton has zero gain everywhere. Do not spend a query on it.
    return scores, ties, ties[0] if best else None


def _disagreements(behavior, versions, columns, projections):
    """Removing c changes the denominators only, since c agrees with itself."""
    peers = len(versions) - int(behavior in versions)
    # Full coverage has structurally zero off-contract ambiguity, even if
    # no peers exist. With free inputs and no peers the estimate is missing.
    empty_score = None if columns else 0.0
    differences = {x: len(versions) - counts[_value(behavior, x)] for x, counts in columns.items()}
    off_contract = tuple(_value(behavior, x) for x in columns)
    disagreeing = len(versions) - projections[off_contract]
    mismatches = sum(differences.values())
    denominator = peers * len(columns)
    return {
        "peer_count": peers,
        "disagreeing_peers": disagreeing,
        "any_disagreement": disagreeing / peers if peers else empty_score,
        "local_disagreement": {
            x: count / peers if peers else None for x, count in differences.items()
        },
        "disagreeing_pairs": mismatches,
        "peer_input_pairs": denominator,
        "mean_disagreement": mismatches / denominator if denominator else empty_score,
    }


def analyze_contract(task: dict, candidates: Mapping[str, str | None]) -> ContractWitnesses:
    """Check raw JSON expressions for one task. None denotes a failed request.

    Recompute each receipt and require vector replay even for counterexamples.
    Failed and malformed attempts retain their IDs and have no score.
    """
    benchmark._check_contract(task)
    constrained = {x for x, _ in task["obligations"]}
    free = tuple(x for x in benchmark.DOMAIN if x not in constrained)
    rows = []
    checked = []
    for candidate_id, text in sorted(candidates.items()):
        row = {"candidate_id": candidate_id}
        rows.append(row)
        if text is None:
            row["status"] = "provider_error"
            continue
        try:
            expression = benchmark.load_expression(text)
        except ValueError:
            row["status"] = "parse_error"
            continue
        receipt = benchmark.verify(task, expression)
        if not benchmark.replay(task, expression, receipt):
            raise ValueError("ContractPairs replay mismatch")
        behavior = tuple(receipt["outputs"])
        row.update(status=receipt["status"], behavior_sha256=benchmark.digest(behavior))
        checked.append((row, behavior))

    versions = frozenset(v for row, v in checked if row["status"] == "proved")
    columns = {x: Counter(_value(v, x) for v in versions) for x in free}
    projections = Counter(tuple(_value(v, x) for x in free) for v in versions)
    for row, behavior in checked:
        row.update(_disagreements(behavior, versions, columns, projections))
    scores, ties, selected = _select_point(columns, len(versions))
    return ContractWitnesses(
        task_id=task["task_id"],
        group_id=task["group_id"],
        parameter=task["parameter"],
        variant=task["variant"],
        split=task["split"],
        free_inputs=free,
        versions=versions,
        candidates=tuple(rows),
        partition_disagreement=scores,
        maximizers=ties,
        selected_x=selected,
        fixed_x=free[0] if free else None,
    )


def analyze_controls() -> tuple[ContractWitnesses, ...]:
    """Reproduce run_controls' three inputs without running its outcome pass."""
    bump = ["max", 0, ["-", 1, ["abs", ["-", "x", 1]]]]
    cases = []
    for task in benchmark.build_tasks():
        program = benchmark.FAMILIES[task["group_id"]][1](task["parameter"])
        controls = {
            "reference": program,
            "single_point": ["+", program, bump],
            "offset": ["+", program, 1],
        }
        candidates = {
            f"{task['task_id']}-{name}": json.dumps(expr) for name, expr in controls.items()
        }
        cases.append(analyze_contract(task, candidates))
    return tuple(cases)


def analyze_panel(receipts: Iterable[ProviderResponseRecord]) -> tuple[ContractWitnesses, ...]:
    """Bind saved requests by prompt, then independently check both variants."""
    tasks = [(t, prompt_digest(benchmark.prompt_for(t))) for t in benchmark.build_tasks()]
    by_prompt = {prompt: {} for _, prompt in tasks}
    seen = set()
    models = {}
    for r in receipts:
        if r.request_id in seen or r.prompt_sha256 not in by_prompt:
            raise ValueError("duplicate request ID or unknown prompt digest")
        seen.add(r.request_id)
        if models.setdefault(r.provider_id, r.model_id) != r.model_id:
            raise ValueError("use a single model per provider for one panel")
        text = r.response_text if r.status == "completed" else None
        by_prompt[r.prompt_sha256][r.request_id] = text
    if not seen:
        raise ValueError("no provider receipts supplied")
    return tuple(
        analyze_contract(task, by_prompt[prompt]) for task, prompt in tasks if by_prompt[prompt]
    )


def one_point_audit(cases: Iterable[ContractWitnesses]) -> dict:
    """Hypothetically add one correct obligation per eligible visible contract.

    Count each distinct proved behavior once per task. All arms use only
    contracts with a positive split. Uniform selection is integrated exactly
    over *all* free inputs, including those with unanimous predictions.
    """
    cases = tuple(cases)  # Finish all selection before looking up any labels.
    if len({c.task_id for c in cases}) != len(cases):
        raise ValueError("duplicate task in audit")
    wrong_total = audited_wrong = audited_tasks = selected = fixed = 0
    uniform = Fraction()
    for case in cases:
        if not case.versions:
            continue
        evaluator = benchmark.FAMILIES[case.group_id][2]
        truth = tuple(evaluator(x, case.parameter) for x in benchmark.DOMAIN)
        wrong = case.versions - {truth}
        wrong_total += len(wrong)
        if case.selected_x is None:
            continue
        audited_tasks += 1
        audited_wrong += len(wrong)
        rejected = {
            x: sum(_value(v, x) != _value(truth, x) for v in wrong) for x in case.free_inputs
        }
        selected += rejected[case.selected_x]
        fixed += rejected[case.fixed_x]
        uniform += Fraction(sum(rejected.values()), len(rejected))
    return {
        "wrong_proofs": wrong_total,
        "audited_tasks": audited_tasks,
        "audited_wrong_proofs": audited_wrong,
        "selected_rejections": selected if audited_tasks else None,
        "fixed_rejections": fixed if audited_tasks else None,
        "uniform_expected_rejections": float(uniform) if audited_tasks else None,
        "additional_vs_fixed": selected - fixed if audited_tasks else None,
        "additional_vs_uniform": float(selected - uniform) if audited_tasks else None,
    }


def guarded_query(case: ContractWitnesses, exploration: float = 0.5) -> dict[int, float]:
    """Optimal one-query distribution subject to a marginal detection floor.

    Give every free input at least exploration / |U| probability. Assign all
    residual probability to the partition maximizers, splitting ties uniformly.
    If the panel has no counterfactual information, use uniform sampling.
    This function never inspects the truth, an exact sibling or any outcomes.
    """
    if type(exploration) not in (int, float) or not 0 <= exploration <= 1:
        raise ValueError("exploration must be a probability")
    if not case.free_inputs:
        return {}
    best = set(case.maximizers if case.selected_x is not None else case.free_inputs)
    return {
        x: exploration / len(case.free_inputs) + ((1 - exploration) / len(best) if x in best else 0)
        for x in case.free_inputs
    }
