"""Exact group-risk bounds and prospective sample-size calculations."""
from __future__ import annotations

from math import ceil, exp, fsum, log, log1p


def binomial_tail(groups: int, errors: int, risk: float) -> float:
    """Probability of at most `errors` bad groups under Binomial(groups, risk)."""
    if type(groups) is not int or groups < 0 or type(errors) is not int or errors < 0:
        raise ValueError("counts must be nonnegative integers")
    if not 0 < risk < 1:
        raise ValueError("risk must lie strictly between zero and one")
    if errors >= groups:
        return 1.0
    # Start at zero failures. The ratio of adjacent probability masses
    # avoids factorials. Rescaling in log space keeps rare tails usable.
    log_q = log1p(-risk)
    logs = [groups * log_q]
    for k in range(1, errors + 1):
        logs.append(logs[-1] + log(groups - k + 1) - log(k) + log(risk) - log_q)
    peak = max(logs)
    return min(1.0, exp(peak) * fsum(exp(value - peak) for value in logs))


def minimum_groups(errors: int, risk: float, delta: float) -> int:
    """First fixed sample size whose exact lower-tail probability is at most delta."""
    if not 0 < delta < 1:
        raise ValueError("delta must lie strictly between zero and one")
    binomial_tail(0, errors, risk)
    low, high = errors, errors + 1
    while binomial_tail(high, errors, risk) > delta:
        if high > 10**12:
            raise ValueError("required sample exceeds the supported planning range")
        high *= 2
    while high - low > 1:
        mid = (low + high) // 2
        if binomial_tail(mid, errors, risk) <= delta:
            high = mid
        else:
            low = mid
    return high


def exact_upper_bound(groups: int, errors: int, delta: float) -> float:
    """One-sided exact binomial upper bound at tail probability ``delta``."""
    if type(groups) is not int or groups < 1 or type(errors) is not int or not 0 <= errors <= groups:
        raise ValueError("groups and errors must satisfy 1 <= groups and 0 <= errors <= groups")
    if not 0 < delta < 1:
        raise ValueError("delta must lie strictly between zero and one")
    if errors == groups:
        return 1.0
    low, high = 0.0, 1.0
    for _ in range(80):
        middle = (low + high) / 2.0
        if middle == high or middle == low:
            break
        if binomial_tail(groups, errors, middle) <= delta:
            high = middle
        else:
            low = middle
    return high


def power_plan(true_risk: float, target: float, delta: float, power: float = 0.8) -> dict:
    """First accepted count attaining power for one fixed rule, conditional on n.

    Exact-test power is not monotone in n. At a fixed allowed error count e,
    power decreases with n. Only the first feasible n for each e can be optimal.
    """
    if not 0 < true_risk < target < 1 or not 0 < power < 1:
        raise ValueError("require 0 < true_risk < target < 1 and 0 < power < 1")
    for e in range(256):
        n = minimum_groups(e, target, delta)
        achieved = binomial_tail(n, e, true_risk)
        if achieved >= power:
            return dict(true_group_risk=true_risk, accepted_groups=n,
                        maximum_errors=e, achieved_power=achieved)
    return dict(true_group_risk=true_risk, accepted_groups=None,
                status="outside search through 255 allowed errors")


def planning_table(protocol: dict) -> dict:
    settings = protocol["calibration_and_thresholding"]
    risk = settings["default_target_group_risk"]
    grid_size = len(settings["threshold_grid"])
    family = len(protocol["policy_arms"]) * grid_size
    delta = (1 - settings["confidence"]) / family
    return {
        "authorizes_release": False,
        "purpose": "fixed-sample planning only, before observing any outcomes",
        "target_group_risk": risk,
        "confidence": settings["confidence"],
        "hypotheses": family,
        "hoeffding_sensitivity_zero_error_groups": ceil(log(1 / delta) / (2 * risk**2)),
        "power_80_percent_fixed_rule_conditional_on_accepted_count": [
            power_plan(risk * fraction, risk, delta) for fraction in (0.1, 0.2, 0.3, 0.5)
        ],
        "primary_exact_binomial": [
            {"bad_groups": e, "accepted_groups": minimum_groups(e, risk, delta)}
            for e in (0, 1, 2, 5, 10)
        ],
    }
