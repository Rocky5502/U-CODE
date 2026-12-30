"""Bounded public facade for finite-domain verification evidence.

Planning is deliberately truth-free.  A :class:`CandidatePanel` contains
public candidate behavior rows, and ``choose_queries`` freezes a query from
those rows.  The returned plan can be evaluated later with
``query_baselines.evaluate_queries`` after the finite truth is available.

Release decisions consume only the three already-produced gate results.  The
facade does not execute candidates or create a second verifier or replay
implementation.  Contract proof and replay are supplied by
``contract_benchmark.verify`` and ``contract_benchmark.replay``.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Iterable

from .query_baselines import (
    BASELINE_ORDER,
    GUARDED_FRONTIER,
    CandidatePanel,
    QueryChoice,
    choose_queries,
)


@dataclass(frozen=True)
class FrameworkConfig:
    """Frozen policy settings for the bounded facade.

    The public query baselines in ``query_baselines`` each support at most one
    query.  Consequently this facade accepts a budget of zero or one.  The
    default selects the guarded-frontier arm and requires calibration before a
    release can be returned.
    """

    query_budget: int = 1
    baseline: str = GUARDED_FRONTIER
    seed: int = 0
    require_calibration: bool = True

    def __post_init__(self) -> None:
        if type(self.query_budget) is not int or self.query_budget not in (0, 1):
            raise ValueError("query_budget must be 0 or 1")
        if self.baseline not in BASELINE_ORDER:
            raise ValueError(f"baseline must be one of {BASELINE_ORDER!r}")
        if type(self.seed) is not int:
            raise ValueError("seed must be an integer")
        if type(self.require_calibration) is not bool:
            raise ValueError("require_calibration must be a boolean")


@dataclass(frozen=True)
class EvidencePlan:
    """A frozen, truth-free evidence query plan.

    ``query_choice`` is the exact immutable selection result returned by
    ``query_baselines.choose_queries``.  ``query_distribution`` exposes its
    frozen distribution directly, including the guarded-frontier floor when
    that baseline is selected.
    """

    action: str
    abstained: bool
    baseline: str
    query_budget: int
    query_spend: int
    selected_input: int | None
    query_distribution: tuple[tuple[int, Fraction], ...]
    proven_candidate_ids: tuple[str, ...]
    query_choice: QueryChoice | None
    reason_code: str
    reason: str

    def __post_init__(self) -> None:
        if self.action not in {"query", "abstain"}:
            raise ValueError("action must be query or abstain")
        if type(self.abstained) is not bool:
            raise ValueError("abstained must be a boolean")
        if self.abstained != (self.action == "abstain"):
            raise ValueError("abstained must agree with action")
        if self.baseline not in BASELINE_ORDER:
            raise ValueError("unknown baseline")
        if type(self.query_budget) is not int or self.query_budget not in (0, 1):
            raise ValueError("query_budget must be 0 or 1")
        if type(self.query_spend) is not int or not 0 <= self.query_spend <= self.query_budget:
            raise ValueError("query_spend must fit within query_budget")
        if self.action == "query" and self.query_spend != 1:
            raise ValueError("a query plan must spend one query")
        if self.action == "abstain" and self.query_spend != 0:
            raise ValueError("an abstention must spend zero queries")
        if self.selected_input is not None and type(self.selected_input) is not int:
            raise ValueError("selected_input must be an integer or None")
        if type(self.query_distribution) is not tuple:
            raise ValueError("query_distribution must be a tuple")
        for item in self.query_distribution:
            if (
                type(item) is not tuple
                or len(item) != 2
                or type(item[0]) is not int
                or not isinstance(item[1], Fraction)
            ):
                raise ValueError("query_distribution must contain input/Fraction pairs")
        if type(self.proven_candidate_ids) is not tuple or any(
            type(candidate_id) is not str or not candidate_id
            for candidate_id in self.proven_candidate_ids
        ):
            raise ValueError("proven_candidate_ids must be nonempty strings in a tuple")
        if self.query_choice is not None and not isinstance(self.query_choice, QueryChoice):
            raise TypeError("query_choice must be QueryChoice or None")
        if not isinstance(self.reason_code, str) or not self.reason_code:
            raise ValueError("reason_code must be nonempty")
        if not isinstance(self.reason, str) or not self.reason:
            raise ValueError("reason must be nonempty")

    @property
    def choice(self) -> QueryChoice | None:
        """Alias for the delegated immutable query choice."""

        return self.query_choice


@dataclass(frozen=True)
class ReleaseDecision:
    """A fail-closed release result with explicit abstention and reason."""

    action: str
    release: bool
    abstained: bool
    contract_proved: bool
    replay_passed: bool
    calibration_release_allowed: bool
    reason_code: str
    reason: str

    def __post_init__(self) -> None:
        if self.action not in {"release", "abstain"}:
            raise ValueError("action must be release or abstain")
        if type(self.release) is not bool or type(self.abstained) is not bool:
            raise ValueError("release and abstained must be booleans")
        if self.release == self.abstained or self.release != (self.action == "release"):
            raise ValueError("release and abstained must agree with action")
        for field in (
            "contract_proved",
            "replay_passed",
            "calibration_release_allowed",
        ):
            if type(getattr(self, field)) is not bool:
                raise ValueError(f"{field} must be a boolean")
        if not isinstance(self.reason_code, str) or not self.reason_code:
            raise ValueError("reason_code must be nonempty")
        if not isinstance(self.reason, str) or not self.reason:
            raise ValueError("reason must be nonempty")


def _normalise_proven_candidate_ids(
    panel: CandidatePanel, proven_candidate_ids: Iterable[str]
) -> tuple[str, ...]:
    if isinstance(proven_candidate_ids, (str, bytes)):
        raise TypeError("proven_candidate_ids must be an iterable of candidate IDs")
    try:
        requested = tuple(proven_candidate_ids)
    except TypeError as exc:
        raise TypeError("proven_candidate_ids must be iterable") from exc
    if any(type(candidate_id) is not str or not candidate_id for candidate_id in requested):
        raise ValueError("proven_candidate_ids must contain nonempty strings")
    if len(set(requested)) != len(requested):
        raise ValueError("proven_candidate_ids must be unique")
    panel_ids = {candidate.candidate_id for candidate in panel.candidates}
    unknown = set(requested) - panel_ids
    if unknown:
        raise ValueError(f"proven candidate IDs are absent from panel: {sorted(unknown)!r}")
    # Panel order is stable and avoids allowing a caller's set iteration order
    # to change the frozen public plan.
    return tuple(
        candidate.candidate_id
        for candidate in panel.candidates
        if candidate.candidate_id in set(requested)
    )


def _abstention_plan(
    config: FrameworkConfig,
    proven_candidate_ids: tuple[str, ...],
    reason_code: str,
    reason: str,
) -> EvidencePlan:
    return EvidencePlan(
        action="abstain",
        abstained=True,
        baseline=config.baseline,
        query_budget=config.query_budget,
        query_spend=0,
        selected_input=None,
        query_distribution=(),
        proven_candidate_ids=proven_candidate_ids,
        query_choice=None,
        reason_code=reason_code,
        reason=reason,
    )


def plan_evidence(
    panel: CandidatePanel,
    proven_candidate_ids: Iterable[str],
    config: FrameworkConfig,
) -> EvidencePlan:
    """Freeze one bounded public query plan without consulting hidden truth.

    The proved IDs are used only as a public release-evidence precondition.
    Query selection delegates to ``choose_queries`` and therefore depends on
    the candidate panel, the configured baseline, and the seed.  A later truth
    mapping can be passed to ``query_baselines.evaluate_queries`` using the
    frozen ``query_choice`` values without changing this plan.
    """
    if not isinstance(panel, CandidatePanel):
        raise TypeError("panel must be CandidatePanel")
    if not isinstance(config, FrameworkConfig):
        raise TypeError("config must be FrameworkConfig")
    proven = _normalise_proven_candidate_ids(panel, proven_candidate_ids)

    if not panel.inputs or not panel.candidates:
        return _abstention_plan(
            config,
            proven,
            "empty_panel",
            "no finite candidate/input panel is available for evidence planning",
        )
    if not proven:
        return _abstention_plan(
            config,
            proven,
            "no_proved_candidates",
            "no candidate has a public contract proof available for evidence planning",
        )
    if config.query_budget == 0:
        return _abstention_plan(
            config,
            proven,
            "query_budget_exhausted",
            "the configured query budget permits no evidence query",
        )

    proven_id_set = set(proven)
    proven_panel = CandidatePanel(
        panel.inputs,
        tuple(
            candidate
            for candidate in panel.candidates
            if candidate.candidate_id in proven_id_set
        ),
    )
    choices = choose_queries(proven_panel, seed=config.seed)
    choice = choices[config.baseline]
    if choice.query_spend == 0 or choice.selected_input is None:
        return _abstention_plan(
            config,
            proven,
            "no_query_available",
            "the configured baseline returned no query for the public panel",
        )
    if choice.query_spend > config.query_budget:
        return _abstention_plan(
            config,
            proven,
            "query_budget_exhausted",
            "the selected evidence query exceeds the configured query budget",
        )

    return EvidencePlan(
        action="query",
        abstained=False,
        baseline=config.baseline,
        query_budget=config.query_budget,
        query_spend=choice.query_spend,
        selected_input=choice.selected_input,
        query_distribution=choice.choice_distribution,
        proven_candidate_ids=proven,
        query_choice=choice,
        reason_code="query_planned",
        reason="one public evidence query was frozen from the configured baseline",
    )


def decide_release(
    contract_proved: bool,
    replay_passed: bool,
    calibration_release_allowed: bool,
    config: FrameworkConfig,
) -> ReleaseDecision:
    """Apply the bounded contract, replay, and calibration release gates.

    The booleans are expected to come from the existing finite-domain
    ``contract_benchmark.verify`` and ``contract_benchmark.replay`` workflow,
    plus its separately established calibration allowance.  The facade does
    not inspect candidate truth and does not recreate either verifier.
    """
    if not isinstance(config, FrameworkConfig):
        raise TypeError("config must be FrameworkConfig")
    for name, value in (
        ("contract_proved", contract_proved),
        ("replay_passed", replay_passed),
        ("calibration_release_allowed", calibration_release_allowed),
    ):
        if type(value) is not bool:
            raise TypeError(f"{name} must be a boolean")

    if not contract_proved:
        reason_code = "contract_not_proved"
        reason = "contract verification did not prove the candidate"
    elif not replay_passed:
        reason_code = "replay_failed"
        reason = "independent contract replay did not pass"
    elif config.require_calibration and not calibration_release_allowed:
        reason_code = "calibration_not_allowed"
        reason = "calibration has not allowed this candidate for release"
    else:
        return ReleaseDecision(
            action="release",
            release=True,
            abstained=False,
            contract_proved=contract_proved,
            replay_passed=replay_passed,
            calibration_release_allowed=calibration_release_allowed,
            reason_code="release_gates_passed",
            reason="contract proof, independent replay, and calibration gates passed",
        )

    return ReleaseDecision(
        action="abstain",
        release=False,
        abstained=True,
        contract_proved=contract_proved,
        replay_passed=replay_passed,
        calibration_release_allowed=calibration_release_allowed,
        reason_code=reason_code,
        reason=reason,
    )
