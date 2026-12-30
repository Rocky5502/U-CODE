"""Offline composed contracts for the finite integer-expression benchmark."""
from __future__ import annotations

import json

from .contract_benchmark import ANCHORS, DOMAIN, load_expression


PARAMETER_CHOICES = (2, 3)


def _deadzone_cap_expression(k):
    return ["min", k, ["max", 0, ["-", ["abs", "x"], 1]]]


def _deadzone_cap_reference(x, k):
    distance = abs(x)
    return 0 if distance <= 1 else min(k, distance - 1)


def _signed_deadzone_cap_expression(k):
    positive = ["min", k, ["max", 0, ["-", "x", 1]]]
    negative = [
        "min",
        k,
        ["max", 0, ["-", ["-", 0, "x"], 1]],
    ]
    return ["-", positive, negative]


def _signed_deadzone_cap_reference(x, k):
    if x > 1:
        return min(k, x - 1)
    if x < -1:
        return -min(k, -x - 1)
    return 0


def _shifted_tent_expression(k):
    return ["max", 0, ["-", k, ["abs", ["-", "x", 1]]]]


def _shifted_tent_reference(x, k):
    distance = abs(x - 1)
    return k - distance if distance < k else 0


def _reflected_clamp_expression(k):
    return ["min", k, ["max", -k, ["-", 2, "x"]]]


def _reflected_clamp_reference(x, k):
    reflected = 2 - x
    if reflected < -k:
        return -k
    if reflected > k:
        return k
    return reflected


def _interval_ramp_expression(k):
    left_distance = ["-", -k, "x"]
    right_distance = ["-", "x", 1]
    return ["max", 0, ["max", left_distance, right_distance]]


def _interval_ramp_reference(x, k):
    if x < -k:
        return -k - x
    if x > 1:
        return x - 1
    return 0


def _abs_product_expression(k):
    magnitude = ["abs", "x"]
    excess = ["max", 0, ["-", ["abs", "x"], k]]
    return ["*", magnitude, excess]


def _abs_product_reference(x, k):
    magnitude = abs(x)
    return magnitude * max(0, magnitude - k)


def _clipped_quadratic_expression(k):
    square = ["*", "x", "x"]
    return ["min", k, ["max", 0, ["-", square, 1]]]


def _clipped_quadratic_reference(x, k):
    return min(k, max(0, x * x - 1))


def _signed_square_ramp_expression(k):
    positive_part = ["max", 0, ["-", "x", k]]
    negative_part = ["max", 0, ["-", ["-", 0, "x"], k]]
    return [
        "-",
        ["*", positive_part, positive_part],
        ["*", negative_part, negative_part],
    ]


def _signed_square_ramp_reference(x, k):
    if x > k:
        return (x - k) ** 2
    if x < -k:
        return -(-x - k) ** 2
    return 0


def _offset_distance_cap_expression(k):
    return ["min", k, ["abs", ["-", "x", 1]]]


def _offset_distance_cap_reference(x, k):
    return min(k, abs(x - 1))


def _folded_peak_expression(k):
    distance_from_peak = ["abs", ["-", ["abs", "x"], 1]]
    return ["max", 0, ["-", k, distance_from_peak]]


def _folded_peak_reference(x, k):
    return max(0, k - abs(abs(x) - 1))


def _lower_bounded_distance_expression(k):
    distance = ["abs", ["-", "x", 2]]
    return ["max", 1, ["min", k, distance]]


def _lower_bounded_distance_reference(x, k):
    return max(1, min(k, abs(x - 2)))


def _nearest_endpoint_distance_expression(k):
    left = ["abs", ["-", "x", 1]]
    right = ["abs", ["+", "x", 1]]
    return ["min", k, ["min", left, right]]


def _nearest_endpoint_distance_reference(x, k):
    return min(k, min(abs(x - 1), abs(x + 1)))


COMPOSED_FAMILIES = {
    "composed_deadzone_cap": (
        "Return 0 for -1 <= x <= 1. Outside that interval, return min({k}, abs(x) - 1). "
        "At x=-1 and x=1 the result is exactly 0, and x=-2 and x=2 produce 1.",
        _deadzone_cap_expression,
        _deadzone_cap_reference,
    ),
    "composed_signed_deadzone_cap": (
        "Return 0 for -1 <= x <= 1. For x > 1 return min({k}, x - 1), and for x < -1 "
        "return -min({k}, -x - 1). The negative and positive sides keep their signs, "
        "so x=-1 and x=1 produce 0 while x=-2 and x=2 produce -1 and 1.",
        _signed_deadzone_cap_expression,
        _signed_deadzone_cap_reference,
    ),
    "composed_shifted_tent": (
        "Return {k} minus abs(x - 1) when abs(x - 1) is less than {k}, and return 0 "
        "otherwise. The peak is {k} at x=1, x=0 and x=2 are one unit below the peak, "
        "and the value is 0 at the exact boundaries x=1-{k} and x=1+{k}.",
        _shifted_tent_expression,
        _shifted_tent_reference,
    ),
    "composed_reflected_clamp": (
        "Reflect x about 1 by forming 2 - x, then clamp that value to the closed "
        "interval [-{k}, {k}]. Thus x=2 gives 0, x=1 gives 1, x=3 gives -1, and "
        "values beyond either clamp boundary keep the corresponding sign.",
        _reflected_clamp_expression,
        _reflected_clamp_reference,
    ),
    "composed_interval_ramp": (
        "Return 0 on the closed interval [-{k}, 1]. For x < -{k} return -{k} - x, and "
        "for x > 1 return x - 1. The exact endpoints x=-{k} and x=1 are 0, and "
        "the left and right ramps are both nonnegative distances from the interval.",
        _interval_ramp_expression,
        _interval_ramp_reference,
    ),
    "composed_abs_product": (
        "Multiply abs(x) by max(0, abs(x) - {k}). The result is 0 through the exact "
        "thresholds x=-{k} and x={k}, remains nonnegative on both sign sides, and at "
        "x=-({k}+1) or x={k}+1 it equals {k}+1.",
        _abs_product_expression,
        _abs_product_reference,
    ),
    "composed_clipped_quadratic": (
        "Return min({k}, max(0, x*x - 1)). The exact sign boundaries x=-1 and x=1 "
        "return 0, x=0 also returns 0, and equal-magnitude positive and negative "
        "inputs have equal outputs before the cap is reached.",
        _clipped_quadratic_expression,
        _clipped_quadratic_reference,
    ),
    "composed_signed_square_ramp": (
        "Return (x-{k}) squared when x > {k}, return the negative of (-x-{k}) squared "
        "when x < -{k}, and return 0 for -{k} <= x <= {k}. The exact boundaries x=-{k} "
        "and x={k} are zero, while the negative and positive ramps have opposite signs.",
        _signed_square_ramp_expression,
        _signed_square_ramp_reference,
    ),
    "composed_offset_distance_cap": (
        "Return min({k}, abs(x - 1)). The exact center x=1 is 0, x=0 and x=2 are 1, "
        "and the result saturates at {k} once the distance from 1 reaches {k}. Inputs "
        "on the negative side use the same distance rule without a sign change.",
        _offset_distance_cap_expression,
        _offset_distance_cap_reference,
    ),
    "composed_folded_peak": (
        "Return max(0, {k} - abs(abs(x) - 1)). There are equal peaks of {k} at x=-1 "
        "and x=1, x=0 and x=-2 are each one unit below a peak, and values farther "
        "from both peaks decrease to the exact floor 0.",
        _folded_peak_expression,
        _folded_peak_reference,
    ),
    "composed_lower_bounded_distance": (
        "Return max(1, min({k}, abs(x - 2))). The value is exactly 1 at x=1, x=2, "
        "and x=3, grows with distance outside that central region, and is capped "
        "at {k}. Negative x follows the same nonnegative distance rule.",
        _lower_bounded_distance_expression,
        _lower_bounded_distance_reference,
    ),
    "composed_nearest_endpoint_distance": (
        "Return min({k}, min(abs(x - 1), abs(x + 1))). The exact sign boundaries x=-1 "
        "and x=1 return 0, x=0 and x=-2 and x=2 return 1, and distances farther "
        "from both endpoints saturate at {k}.",
        _nearest_endpoint_distance_expression,
        _nearest_endpoint_distance_reference,
    ),
}


def _evaluate_expression(term, x):
    """Evaluate a validated tree with a small independent interpreter."""
    if term == "x":
        return x
    if type(term) is int:
        return term
    if term[0] == "abs":
        return abs(_evaluate_expression(term[1], x))
    left = _evaluate_expression(term[1], x)
    right = _evaluate_expression(term[2], x)
    if term[0] == "+":
        return left + right
    if term[0] == "-":
        return left - right
    if term[0] == "*":
        return left * right
    if term[0] == "min":
        return min(left, right)
    if term[0] == "max":
        return max(left, right)
    raise ValueError("invalid composed expression")


def _validated_outputs(expression_builder, reference_builder, parameter):
    expression = expression_builder(parameter)
    load_expression(json.dumps(expression))
    actual = [_evaluate_expression(expression, x) for x in DOMAIN]
    expected = [reference_builder(x, parameter) for x in DOMAIN]
    if actual != expected:
        raise ValueError("composed expression and reference builder disagree")
    if any(type(value) is not int for value in actual):
        raise ValueError("composed reference must return integers")
    return expected


def build_composed_tasks():
    """Build exact and sparse finite contracts for the composed families."""
    tasks = []
    for index, (group_id, (template, expression_builder, reference_builder)) in enumerate(
        COMPOSED_FAMILIES.items()
    ):
        split = "train" if index < 6 else "calibration" if index < 9 else "test"
        for parameter in PARAMETER_CHOICES:
            expected = _validated_outputs(expression_builder, reference_builder, parameter)
            for variant, inputs in (("exact", DOMAIN), ("sparse", ANCHORS)):
                tasks.append(
                    {
                        "task_id": f"{group_id}-{parameter}-{variant}",
                        "group_id": group_id,
                        "split": split,
                        "parameter": parameter,
                        "variant": variant,
                        "intent": template.format(k=parameter),
                        "domain": list(DOMAIN),
                        "obligations": [[x, expected[x - DOMAIN[0]]] for x in inputs],
                    }
                )
    return tasks


def prompt_for(task):
    """Render a model prompt without exposing contract variants or labels."""
    return (
        f"For integer x from -8 through 8 inclusive, {task['intent']}\n"
        "Apply every inequality at its exact boundary. In particular, handle the "
        "sign edge cases x=-1 and x=1 from the stated rules rather than copying a "
        "nearby value. Check negative and positive sides separately at the rare "
        "interior points x=-3, x=-2, x=2, and x=3 "
        "as well as the endpoints and x=0.\n"
        'Return one JSON expression only. Use "x", integer constants from -32 to 32, '
        '["abs",expr] or [op,expr,expr] with op in "+", "-", "*", "min", "max". '
        "Maximum depth 12 and 63 nodes. No markdown.\n"
    )
