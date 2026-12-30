"""ContractPairs, a deterministic finite-domain diagnostic for U-CODE.

Candidates are bounded JSON expressions. Never evaluate Python, C or shell text.
The two interpreters and reference functions live in the same trust domain.
"""
from __future__ import annotations

from hashlib import sha256
import json
import operator

from .formal_verification import (
    CandidateSignals,
    VerificationEvidence,
    VerifierStatus,
    estimate_uncertainty,
)
from .selective_evaluation import OutcomeRecord, PredictionRecord

DOMAIN = tuple(range(-8, 9))
ANCHORS = (-8, 0, 8)
BINARY = {"+": operator.add, "-": operator.sub, "*": operator.mul, "min": min, "max": max}
BENCHMARK = "contract_pairs_v1"
POLICIES = ("verify_all", "ucode_calibrated_selective_verification")
# Text, reference expression, and a separately written evaluator specification.
FAMILIES = {
    "affine": ("Double x and add {k}.", lambda k: ["+", ["*", 2, "x"], k], lambda x, k: x + x + k),
    "clamp": (
        "Clamp x to [-{k}, {k}].",
        lambda k: ["min", k, ["max", -k, "x"]],
        lambda x, k: sorted((-k, x, k))[1],
    ),
    "distance": (
        "Return the distance from x to {k}.",
        lambda k: ["abs", ["-", "x", k]],
        lambda x, k: x - k if x >= k else k - x,
    ),
    "square": (
        "Square x and add {k}.",
        lambda k: ["+", ["*", "x", "x"], k],
        lambda x, k: x**2 + k,
    ),
    "hinge": (
        "Return the excess of x above {k}, or zero if none.",
        lambda k: ["max", 0, ["-", "x", k]],
        lambda x, k: x - k if x > k else 0,
    ),
    "reflect": (
        "Reflect x about {k} on the number line.",
        lambda k: ["-", 2 * k, "x"],
        lambda x, k: k + (k - x),
    ),
    "tent": (
        "Subtract the magnitude of x from {k}, with a floor of zero.",
        lambda k: ["max", 0, ["-", k, ["abs", "x"]]],
        lambda x, k: k - abs(x) if -k < x < k else 0,
    ),
    "ceiling": ("Cap x at {k}.", lambda k: ["min", "x", k], lambda x, k: x if x < k else k),
    "cubic": (
        "Cube x and subtract {k}.",
        lambda k: ["-", ["*", "x", ["*", "x", "x"]], k],
        lambda x, k: x**3 - k,
    ),
    "outside": (
        "Return the distance from x to the interval [-{k}, {k}].",
        lambda k: ["max", 0, ["-", ["abs", "x"], k]],
        lambda x, k: min(abs(x - i) for i in range(-k, k + 1)),
    ),
    "floor": (
        "Raise x to at least -{k}.",
        lambda k: ["max", "x", -k],
        lambda x, k: -k if x < -k else x,
    ),
    "product": (
        "Multiply the sum of x and {k} by their difference x minus {k}.",
        lambda k: ["*", ["+", "x", k], ["-", "x", k]],
        lambda x, k: x**2 - k**2,
    ),
}


def digest(value):
    return sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def load_expression(text):
    if not isinstance(text, str) or len(text) > 4096:
        raise ValueError("expected at most 4096 characters")
    try:
        tree = json.loads(text)
    except RecursionError as exc:
        raise ValueError("excessive nesting") from exc

    def validate(term, depth):
        if depth > 12:
            raise ValueError("expression depth exceeds 12")
        if term == "x" or (type(term) is int and -32 <= term <= 32):
            return 1
        if not isinstance(term, list) or not term or not isinstance(term[0], str):
            raise ValueError("expected integer, x, or operator array")
        if not ((term[0] == "abs" and len(term) == 2) or (term[0] in BINARY and len(term) == 3)):
            raise ValueError("unknown operator or wrong arity")
        return 1 + sum(validate(child, depth + 1) for child in term[1:])

    if validate(tree, 1) > 63:
        raise ValueError("expression exceeds 63 nodes")
    return tree


def _scalar(term, x):
    if term == "x":
        return x
    if type(term) is int:
        return term
    if term[0] == "abs":
        return abs(_scalar(term[1], x))
    return BINARY[term[0]](_scalar(term[1], x), _scalar(term[2], x))


def _vector(term):
    """Second implementation for replay over the entire ordered domain."""
    if term == "x":
        return list(DOMAIN)
    if type(term) is int:
        return [term] * len(DOMAIN)
    left = _vector(term[1])
    if term[0] == "abs":
        return [v if v >= 0 else -v for v in left]
    pairs = zip(left, _vector(term[2]))
    if term[0] == "+":
        return [a + b for a, b in pairs]
    if term[0] == "-":
        return [a - b for a, b in pairs]
    if term[0] == "*":
        return [a * b for a, b in pairs]
    if term[0] == "min":
        return [a if a < b else b for a, b in pairs]
    if term[0] == "max":
        return [a if a > b else b for a, b in pairs]
    raise ValueError("invalid operator")


def build_tasks():
    tasks = []
    for index, (family, (text, expression, _)) in enumerate(FAMILIES.items()):
        split = "train" if index < 6 else "calibration" if index < 9 else "test"
        for k in range(1, 5):
            for variant, inputs in [("exact", DOMAIN), ("sparse", ANCHORS)]:
                tasks.append(
                    {
                        "task_id": f"{family}-{k}-{variant}",
                        "group_id": family,
                        "split": split,
                        "parameter": k,
                        "variant": variant,
                        "intent": text.format(k=k),
                        "domain": list(DOMAIN),
                        "obligations": [[x, _scalar(expression(k), x)] for x in inputs],
                    }
                )
    return tasks


def prompt_for(task):
    # No contract variant, split, test points, reference program or labels in prompts.
    return (
        f"For integer x from -8 through 8 inclusive, {task['intent']}\n"
        'Return one JSON expression only. Use "x", integer constants from -32 to 32, '
        '["abs",expr] or [op,expr,expr] with op in "+", "-", "*", "min", "max". '
        "Maximum depth 12 and 63 nodes. No markdown.\n"
    )


def _check_contract(task):
    inputs = {"exact": DOMAIN, "sparse": ANCHORS}.get(task.get("variant"))
    obligations = task.get("obligations")
    if (
        inputs is None
        or task.get("domain") != list(DOMAIN)
        or not isinstance(obligations, list)
        or not all(
            isinstance(p, list) and len(p) == 2 and all(type(v) is int for v in p)
            for p in obligations
        )
        or tuple(p[0] for p in obligations) != inputs
    ):
        raise ValueError("malformed finite contract")


def verify(task, candidate):
    """Exhaust every stated obligation and retain the first failing witness."""
    _check_contract(task)
    candidate = load_expression(json.dumps(candidate))
    values = [_scalar(candidate, x) for x in DOMAIN]
    table = dict(zip(DOMAIN, values))
    witness = next(
        (
            {"x": x, "expected": y, "actual": table[x]}
            for x, y in task["obligations"]
            if table[x] != y
        ),
        None,
    )
    return {
        "candidate_sha256": digest(candidate),
        "specification_sha256": digest(task),
        "outputs": values,
        "counterexample": witness,
        "status": "counterexample" if witness else "proved",
    }


def replay(task, candidate, receipt):
    _check_contract(task)
    outputs = _vector(load_expression(json.dumps(candidate)))
    error = None
    for x, expected in task["obligations"]:
        actual = outputs[x - DOMAIN[0]]
        if actual != expected:
            error = {"x": x, "expected": expected, "actual": actual}
            break
    reference = {
        "candidate_sha256": digest(candidate),
        "specification_sha256": digest(task),
        "outputs": outputs,
        "counterexample": error,
        "status": "counterexample" if error else "proved",
    }
    return digest(receipt) == digest(reference)


def oracle(task, outputs):
    expected = [FAMILIES[task["group_id"]][2](x, task["parameter"]) for x in DOMAIN]
    return outputs == expected


def _paired_predictions(
    task,
    pair_id,
    receipt,
    replay_log,
    *,
    provider,
    model,
    revision,
    cost,
    disagreement=0,
    request_id=None,
    prompt_hash=None,
):
    proved = receipt["status"] == "proved"
    checked = receipt["status"] in {"proved", "counterexample"}
    if checked:
        evidence = VerificationEvidence(
            status=VerifierStatus(receipt["status"]),
            verifier="scalar",
            verifier_version="1",
            property_id=task["task_id"],
            candidate_sha256=receipt["candidate_sha256"],
            specification_sha256=digest(task),
            bound_complete=True,
            assumptions_verified=True,
            certificate_sha256=digest(receipt) if proved else None,
            certificate_replay_passed=True if proved else None,
            certificate_replay_verifier="vector-v1" if proved else None,
            certificate_replay_receipt_sha256=digest(replay_log) if proved else None,
            counterexample_sha256=None if proved else digest(receipt["counterexample"]),
            counterexample_replay_passed=None if proved else True,
        )
    else:
        evidence = None
    signals = CandidateSignals(
        disagreement, 1 - len(task["obligations"]) / len(DOMAIN), prior_failure_risk=0
    )
    estimate = estimate_uncertainty(signals, evidence) if checked else None
    raw = estimate.overall if estimate is not None else 1.0
    predictions = []
    for policy in POLICIES:
        keys = dict(
            assignment_id=f"{pair_id}-{policy}",
            pair_id=pair_id,
            task_id=task["task_id"],
            group_id=task["group_id"],
            split=task["split"],
        )
        predictions.append(
            PredictionRecord(
                **keys,
                policy_id=policy,
                provider_id=provider,
                provider_request_id=request_id,
                prompt_sha256=prompt_hash,
                model_id=model,
                model_revision=revision,
                benchmark_id=BENCHMARK,
                raw_risk=raw,
                uncertainty_generation=estimate.generation if estimate else None,
                uncertainty_specification=estimate.specification if estimate else None,
                uncertainty_verification=estimate.verification if estimate else None,
                terminal_status=receipt["status"],
                cost=cost,
                proof_obligations_complete=proved,
                assumptions_verified=checked,
                verifier_id=evidence.verifier if checked else None,
                certificate_sha256=evidence.certificate_sha256 if checked else None,
                candidate_sha256=evidence.candidate_sha256 if checked else None,
                specification_sha256=evidence.specification_sha256 if checked else None,
                verification_receipt_sha256=digest(receipt) if checked else None,
                certificate_replay_passed=evidence.certificate_replay_passed if checked else None,
                certificate_replay_verifier=evidence.certificate_replay_verifier
                if checked
                else None,
                certificate_replay_receipt_sha256=evidence.certificate_replay_receipt_sha256
                if checked
                else None,
            )
        )
    return predictions


def _outcome(prediction, correct):
    return OutcomeRecord(
        assignment_id=prediction.assignment_id,
        pair_id=prediction.pair_id,
        task_id=prediction.task_id,
        group_id=prediction.group_id,
        split=prediction.split,
        is_correct=correct,
        adjudication_status="execution_failure" if prediction.terminal_status in {"provider_error", "parse_error"} else "adjudicated",
        oracle_source="first_party_finite_reference_v1",
    )


def run_controls(tasks):
    predictions, outcomes, evidence_log = [], [], []
    bump = ["max", 0, ["-", 1, ["abs", ["-", "x", 1]]]]
    for task in tasks:
        program = FAMILIES[task["group_id"]][1](task["parameter"])
        controls = {
            "reference": program,
            "single_point": ["+", program, bump],
            "offset": ["+", program, 1],
        }
        for variant, candidate in controls.items():
            pair_id = f"{task['task_id']}-{variant}"
            receipt = verify(task, candidate)
            if not replay(task, candidate, receipt):
                raise ValueError(f"replay failed for {pair_id}")
            replay_log = {"checker": "vector-v1", "receipt": digest(receipt), "replayed": True}
            evidence_log.append(
                {
                    "pair_id": pair_id,
                    "candidate": candidate,
                    "receipt": receipt,
                    "replay": replay_log,
                }
            )
            rows = _paired_predictions(
                task,
                pair_id,
                receipt,
                replay_log,
                provider="local_control",
                model="deterministic-controls",
                revision="v1",
                cost={"api_calls": 0, "verifier_calls": 1},
            )
            predictions.extend(rows)
            correct = oracle(task, receipt["outputs"])
            outcomes.extend(_outcome(row, correct) for row in rows)
    return predictions, outcomes, evidence_log


def score_panel(tasks, receipts):
    """Offline diagnostic with two contract checks for each request.

    Self-consistency uses one model's modal behavior, and panel voting uses
    one modal behavior per provider. Ties use the smallest request ID. The
    evaluative labels are calculated separately after votes are fixed.
    """
    from collections import Counter, defaultdict
    from .provider_registry import prompt_digest

    by_prompt = defaultdict(list)
    for task in tasks:
        by_prompt[prompt_digest(prompt_for(task))].append(task)
    assigned = set()
    models = {}
    by_model = defaultdict(list)
    checks, pending = [], []
    if not receipts:
        raise ValueError("no provider receipts supplied")
    for r in receipts:
        if r.request_id in assigned or r.prompt_sha256 not in by_prompt:
            raise ValueError("duplicate request ID or unknown prompt digest")
        assigned.add(r.request_id)
        if models.setdefault(r.provider_id, r.model_id) != r.model_id:
            raise ValueError("use a single model per provider for one panel")
        try:
            candidate = load_expression(r.response_text) if r.status == "completed" else None
        except ValueError:
            candidate = None
        behavior = tuple(_vector(candidate)) if candidate is not None else None
        by_model[r.prompt_sha256, r.provider_id].append((r.request_id, behavior))
        for task in by_prompt[r.prompt_sha256]:
            key = {"request_id": r.request_id, "task_id": task["task_id"]}
            row = dict(
                key,
                split=task["split"],
                provider_id=r.provider_id,
                model_id=r.model_id,
                prompt_sha256=r.prompt_sha256,
                status="provider_error" if r.status != "completed" else "parse_error",
            )
            if candidate is not None:
                proof = verify(task, candidate)
                if not replay(task, candidate, proof):
                    raise ValueError("replay mismatch")
                row.update(status=proof["status"], receipt=proof, replay_passed=True)
            checks.append(row)
            pending.append((key, task, behavior))

    def modal(items):
        counts = Counter(b for _, b in items if b is not None)
        if not counts:
            return None, None
        return min(
            (rid, b) for rid, b in items if b is not None and counts[b] == max(counts.values())
        )

    votes = []
    by_panel = defaultdict(list)
    for (prompt, provider), items in sorted(by_model.items()):
        winner, behavior = modal(items)
        votes.append(
            dict(
                policy="self_consistency",
                prompt_sha256=prompt,
                provider_id=provider,
                attempts=len(items),
                selected_request=winner,
            )
        )
        by_panel[prompt].append((winner, behavior))
    for prompt, items in sorted(by_panel.items()):
        winner, _ = modal(items)
        votes.append(
            dict(
                policy="cross_provider_vote",
                prompt_sha256=prompt,
                providers=len(items),
                selected_request=winner,
            )
        )
    labels = [
        dict(key, is_correct=behavior is not None and oracle(task, list(behavior)))
        for key, task, behavior in pending
    ]
    return checks, labels, votes


def validate_panel_grid(
    tasks,
    receipts,
    *,
    expected_provider_ids=None,
    expected_replicates=1,
):
    """Require one saved receipt for every expected prompt/provider/replicate slot.

    Replicate slots are represented by distinct request IDs within each
    prompt/provider pair. Receipts, including failed attempts, count as slots.
    """
    from collections import Counter
    from .provider_registry import GATEWAY_PROVIDER_SPECS, prompt_digest

    if type(expected_replicates) is not int or expected_replicates < 1:
        raise ValueError("expected_replicates must be a positive integer")
    providers = tuple(
        expected_provider_ids
        if expected_provider_ids is not None
        else (spec.provider_id for spec in GATEWAY_PROVIDER_SPECS)
    )
    if not providers or any(not isinstance(provider, str) or not provider for provider in providers):
        raise ValueError("expected_provider_ids must contain nonempty provider IDs")
    if len(set(providers)) != len(providers):
        raise ValueError("expected_provider_ids must be unique")

    prompts = {
        prompt_digest(prompt_for(task))
        for task in tasks
        if task.get("variant") == "exact"
    }
    if not prompts:
        raise ValueError("panel tasks must include exact-contract prompts")
    expected = {(provider, prompt) for provider in providers for prompt in prompts}
    observed = Counter((receipt.provider_id, receipt.prompt_sha256) for receipt in receipts)
    missing = sum(max(0, expected_replicates - observed[pair]) for pair in expected)
    extra = sum(max(0, observed[pair] - expected_replicates) for pair in expected)
    unexpected = sum(count for pair, count in observed.items() if pair not in expected)
    if missing or extra or unexpected:
        raise ValueError(
            "incomplete prompt-provider replicate grid: "
            f"{missing} missing receipt slots, {extra} extra receipts, "
            f"and {unexpected} receipts for unexpected provider/prompt pairs; "
            f"expected {expected_replicates} receipt(s) for each of "
            f"{len(prompts)} prompts and {len(providers)} providers"
        )


def panel_records(
    tasks,
    receipts,
    *,
    expected_provider_ids=None,
    expected_replicates=1,
    allow_partial=False,
):
    """Convert offline diagnostic checks into the common two-policy evaluation format."""
    from collections import Counter, defaultdict
    from .provider_registry import REGISTERED_PROVIDER_IDS

    if not isinstance(allow_partial, bool):
        raise ValueError("allow_partial must be bool")
    if not allow_partial:
        validate_panel_grid(
            tasks,
            receipts,
            expected_provider_ids=expected_provider_ids,
            expected_replicates=expected_replicates,
        )
    checks, labels, votes = score_panel(tasks, receipts)
    providers = REGISTERED_PROVIDER_IDS
    by_id = {r.request_id: r for r in receipts}
    by_task = {t["task_id"]: t for t in tasks}
    frequencies = defaultdict(Counter)
    for row in checks:
        if row["provider_id"] not in providers:
            raise ValueError("unregistered provider")
        if row.get("receipt") and by_task[row["task_id"]]["variant"] == "exact":
            frequencies[row["prompt_sha256"]][tuple(row["receipt"]["outputs"])] += 1
    predictions, outcomes = [], []
    for row, label in zip(checks, labels, strict=True):
        task = by_task[row["task_id"]]
        r = by_id[row["request_id"]]
        proof = row.get("receipt", {"status": row["status"]})
        # The same candidate is checked twice. Allocate half the generation
        # usage to each contract, without counting one request twice.
        cost = {
            "api_calls": 0.5,
            "verifier_calls": int("receipt" in row),
            "provider_seconds": r.elapsed_seconds / 2,
        }
        for field in ("input_tokens", "output_tokens"):
            value = getattr(r, field)
            if value is not None:
                cost[field] = value / 2
        counts = frequencies[r.prompt_sha256]
        disagreement = 1 - max(counts.values()) / sum(counts.values()) if counts else 1
        replay_log = (
            {"checker": "vector-v1", "receipt": digest(proof), "replayed": True}
            if "receipt" in row
            else None
        )
        row["replay"] = replay_log
        records = _paired_predictions(
            task,
            f"{r.request_id}/{task['task_id']}",
            proof,
            replay_log,
            provider=r.provider_id,
            model=r.model_id,
            revision="unverified-diagnostic",
            cost=cost,
            disagreement=disagreement,
            request_id=r.request_id,
            prompt_hash=r.prompt_sha256,
        )
        predictions.extend(records)
        outcomes.extend(_outcome(p, label["is_correct"]) for p in records)
    return predictions, outcomes, checks, labels, votes


def omission_effect(predictions, outcomes):
    """Compute the within-candidate change in wrong proof-based releases."""
    from .selective_evaluation import validate_evaluation_records

    validate_evaluation_records(predictions, outcomes)
    labels = {row.assignment_id: row.is_correct for row in outcomes}
    pairs = {}
    for p in predictions:
        if p.policy_id != "verify_all":
            continue
        intent, variant = p.task_id.rsplit("-", 1)
        # A control is identified by its named mutant. Hosted outputs instead
        # use the request ID, shared by the two checks for that candidate.
        sample = p.provider_request_id or p.pair_id.removeprefix(p.task_id + "-")
        bucket = pairs.setdefault((intent, sample), {})
        if variant in bucket:
            raise ValueError("duplicate contract for the same candidate")
        bucket[variant] = (p.candidate_sha256, labels[p.assignment_id], p.release_eligible)
    additional = 0
    if not pairs:
        raise ValueError("no verify-all pairs")
    for variants in pairs.values():
        if set(variants) != {"exact", "sparse"} or variants["exact"][:2] != variants["sparse"][:2]:
            raise ValueError("both contracts must cover the same candidate and oracle label")
        _, correct, full = variants["exact"]
        if correct is None:
            raise ValueError("paired omission requires complete oracle labels")
        additional += (int(variants["sparse"][2]) - int(full)) * int(not correct)
    return {
        "paired_candidates": len(pairs),
        "additional_wrong_proofs": additional,
        "mean_paired_difference": additional / len(pairs),
    }


def vote_metrics(checks, labels, votes):
    """Score frozen choices once per intent, independently of the proof gates."""
    from collections import defaultdict

    validity = {}
    correct = {}
    cohorts = defaultdict(set)
    for row in checks:
        rid = row["request_id"]
        cohorts[row["prompt_sha256"], row["provider_id"]].add(rid)
        validity[rid] = row["status"] in ("proved", "counterexample")
    for row in labels:
        rid = row["request_id"]
        if correct.setdefault(rid, row["is_correct"]) != row["is_correct"]:
            raise ValueError("each request must have the same oracle label under both contracts")
    assignments = defaultdict(list)
    for requests in cohorts.values():
        first = min(requests)
        assignments["single_model_unverified"].append(first if validity[first] else None)
    for vote in votes:
        assignments[vote["policy"]].append(vote["selected_request"])
    result = {}
    for policy, requests in assignments.items():
        selected = [rid for rid in requests if rid is not None]
        successes = sum(correct[rid] is True for rid in selected)
        unknown = sum(correct[rid] is None for rid in selected)
        result[policy] = {
            "unit": "prompt" if policy == "cross_provider_vote" else "prompt_provider",
            "assigned": len(requests),
            "selected_correct": successes,
            "selected_unknown": unknown,
            "abstentions": len(requests) - len(selected),
            "correct_per_assigned": successes / len(requests) if not unknown else None,
            "error_among_selected": (len(selected) - successes) / len(selected)
            if selected and not unknown
            else None,
        }
    return result


def vote_metrics_by_split(checks, labels, votes):
    """Join frozen choices to their prompt split, including all-invalid panels."""
    prompt_splits = {}
    request_splits = {}
    for row in checks:
        split = row["split"]
        if (
            prompt_splits.setdefault(row["prompt_sha256"], split) != split
            or request_splits.setdefault(row["request_id"], split) != split
        ):
            raise ValueError("a prompt or request appears in multiple splits")
    return {
        split: vote_metrics(
            [row for row in checks if row["split"] == split],
            [row for row in labels if request_splits[row["request_id"]] == split],
            [row for row in votes if prompt_splits[row["prompt_sha256"]] == split],
        )
        for split in ("train", "calibration", "test")
    }


def uncertainty_only_rows(tasks, predictions, receipts=None):
    """Project the same assignments onto information available before checking.

    The controls have no panel, so generation disagreement is zero there.
    Cached candidates use behavior vectors without consulting contract outputs.
    """
    from collections import Counter, defaultdict

    by_task = {t["task_id"]: t for t in tasks}
    parsed = {}
    behavior_counts = defaultdict(Counter)
    for r in receipts or ():
        parsed[r.request_id] = False
        if r.status != "completed":
            continue
        try:
            candidate = load_expression(r.response_text)
        except ValueError:
            continue
        parsed[r.request_id] = True
        behavior_counts[r.prompt_sha256][tuple(_vector(candidate))] += 1
    rows = []
    for p in predictions:
        if p.policy_id != "verify_all":
            continue
        task = by_task[p.task_id]
        valid = True
        generation = 0.0
        if p.provider_request_id is not None:
            valid = parsed[p.provider_request_id]
            counts = behavior_counts[p.prompt_sha256]
            generation = 1 - max(counts.values()) / sum(counts.values()) if counts else 1
        specification = 1 - len(task["obligations"]) / len(DOMAIN)
        score = (0.4 * generation + 0.35 * specification) / 0.75 if valid else 1.0
        rows.append(
            dict(
                source_assignment=p.assignment_id,
                split=p.split,
                group_id=p.group_id,
                parseable=valid,
                risk=score,
            )
        )
    return rows


def uncertainty_only_report(rows, outcomes, protocol):
    """Counterfactual selection for comparison only. No proof receipt is issued."""
    from .selective_evaluation import fit_isotonic_risk, select_risk_threshold

    correct = {o.assignment_id: o.is_correct for o in outcomes}
    train = [r for r in rows if r["split"] == "train"]
    calibration = [r for r in rows if r["split"] == "calibration"]
    test = [r for r in rows if r["split"] == "test"]
    if not train or not calibration or not test:
        raise ValueError("uncertainty-only comparison requires all three splits")
    model = fit_isotonic_risk([(r["risk"], correct[r["source_assignment"]]) for r in train])
    config = protocol["calibration_and_thresholding"]
    result = select_risk_threshold(
        [model.predict(r["risk"]) for r in calibration],
        [r["parseable"] for r in calibration],
        [correct[r["source_assignment"]] for r in calibration],
        [r["group_id"] for r in calibration],
        target_group_risk=config["default_target_group_risk"],
        confidence=1 - (1 - config["confidence"]) / len(protocol["policy_arms"]),
        threshold_grid=config["threshold_grid"],
    )
    selected = [
        r
        for r in test
        if r["parseable"]
        and result.threshold is not None
        and model.predict(r["risk"]) <= result.threshold
    ]
    successes = sum(correct[r["source_assignment"]] is True for r in selected)
    unknown = sum(correct[r["source_assignment"]] is None for r in selected)
    return {
        "policy_id": "uncertainty_selective_without_formal_evidence",
        "diagnostic_only": True,
        "policy_verifier_calls": 0,
        "threshold": result.threshold,
        "calibrator": model.to_json(),
        "test": {
            "assigned": len(test),
            "selected": len(selected),
            "selected_correct": successes,
            "selected_unknown": unknown,
            "coverage": len(selected) / len(test),
            "correct_per_assigned": successes / len(test) if not unknown else None,
            "error_among_selected": (len(selected) - successes) / len(selected)
            if selected and not unknown
            else None,
        },
    }


def specification_ablation_predictions(predictions):
    """Clone policy rows after removing the specification component.

    The proof gate, candidate, outcome and cost remain unchanged. Only the
    pre-outcome score is changed, so this is a matched signal ablation.
    """
    from dataclasses import replace

    rows = []
    for prediction in predictions:
        if prediction.policy_id != "verify_all":
            continue
        if prediction.terminal_status in {"parse_error", "provider_error"}:
            score = 1.0
        elif (
            prediction.uncertainty_generation is None
            or prediction.uncertainty_verification is None
        ):
            raise ValueError("specification ablation requires component scores")
        else:
            score = (
                0.40 * prediction.uncertainty_generation
                + 0.25 * prediction.uncertainty_verification
            ) / 0.65
        rows.append(
            replace(
                prediction,
                assignment_id=prediction.assignment_id + "-without-specification",
                policy_id="ucode_without_specification_signal",
                uncertainty_specification=None,
                raw_risk=score,
            )
        )
    return rows
