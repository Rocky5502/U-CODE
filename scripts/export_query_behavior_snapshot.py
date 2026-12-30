#!/usr/bin/env python3
"""Export a retrospective sanitized numeric snapshot of draws 01 and 02.

Receipt access is exclusively through the existing strict panel analyzer.
No response text, expression, identity, telemetry, or local path is serialized.
The independently executable companion validates and scores the exported data.
This exporter does not modify or integrate with the artifact exporter.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import sys


_ROOT = Path(__file__).resolve().parents[1]
for _path in (_ROOT, _ROOT / "src"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from scripts import analyze_composed_panel as strict_analyzer
from scripts import analyze_composed_replicates as replicate_analyzer
from scripts import composed_panel
from scripts import replay_composed_queries as original_replay
from scripts import replay_query_behavior_snapshot as offline
from scripts import run_composed_replication as replicate_plan
from ucode import composed_contracts, contract_benchmark, provider_registry, query_baselines


DEFAULT_ORIGINAL = _ROOT / "runs/composed-paired-v1"
DEFAULT_REPLICATIONS = _ROOT / "runs/composed-replications"
DEFAULT_OUTPUT = _ROOT / "runs/query-behavior-snapshots/composed-rep01-rep02-v1.json"


def _source_hashes():
    sources = {
        "strict_analyzer": strict_analyzer.__file__,
        "replicate_analyzer": replicate_analyzer.__file__,
        "original_replay": original_replay.__file__,
        "selector": query_baselines.__file__,
        "task_builder": composed_contracts.__file__,
        "finite_verifier": contract_benchmark.__file__,
        "receipt_schema": provider_registry.__file__,
        "original_plan": composed_panel.__file__,
        "replicate_plan": replicate_plan.__file__,
        "exporter": __file__,
        "offline_replay": offline.__file__,
    }
    return {name: sha256(Path(path).read_bytes()).hexdigest() for name, path in sources.items()}


def _replication_jobs(root):
    with (root / "replication-manifest.json").open("rb") as handle:
        payload = handle.read(65_537)
    if len(payload) > 65_536:
        raise ValueError("replication manifest exceeds bounds")
    metadata = json.loads(payload.decode("utf-8"), object_pairs_hook=offline._unique_object)
    if (type(metadata) is not dict or type(metadata.get("seed")) is not int
            or not -(1 << 31) <= metadata["seed"] < (1 << 31)
            or metadata.get("model_aliases_match_original_panel") is not True):
        raise ValueError("replication manifest failed validation")
    jobs = replicate_analyzer._jobs_for(2, seed=metadata["seed"])
    if metadata.get("plan_sha256") != contract_benchmark.digest(jobs):
        raise ValueError("replication manifest plan mismatch")
    return jobs


def _derive_draw(root, replicate, jobs, sparse_tasks, anonymous_tasks, models):
    """Read only with the existing strict reader and recheck every assignment."""
    expected = {request_id + ".jsonl" for request_id, _, _ in jobs}
    if (not root.is_dir() or len(jobs) != 240 or len(expected) != 240
            or {path.name for path in root.glob("*.jsonl")} != expected):
        raise ValueError("complete assigned receipt grid is required")
    positions = tuple(contract_benchmark.DOMAIN.index(x) for x in offline.QUERY_INPUTS)
    local_slots = defaultdict(int)
    slots, vectors, source_payloads = [], [], []
    for request_id, route, prompt in jobs:
        condition, upstream_task = replicate_analyzer._assignment_parts(request_id, route, replicate)
        if condition not in offline.CONDITIONS or upstream_task not in anonymous_tasks:
            raise ValueError("unexpected planned task or condition")
        local_slots[upstream_task, condition] += 1
        slot = local_slots[upstream_task, condition]
        if slot > 5:
            raise ValueError("assigned committee exceeds five slots")
        task_id = anonymous_tasks[upstream_task]
        candidate_id = f"r{replicate:02d}-{task_id}-{condition}-s{slot:02d}"
        pair = strict_analyzer._read_receipt(root / (request_id + ".jsonl"))
        if pair is None:
            raise ValueError("complete nonempty receipts are required")
        record, payload = pair
        if ((record.request_id, record.provider_id, record.prompt_sha256)
                != (request_id, route, provider_registry.prompt_digest(prompt))
                or models.setdefault(route, record.model_id) != record.model_id):
            raise ValueError("receipt identity, prompt, or repeated model alias mismatch")
        source_payloads.append((request_id, payload))
        row = {
            "candidate_id": candidate_id, "task_id": task_id,
            "task_condition_id": f"{task_id}-{condition}", "condition": condition,
            "replicate": replicate, "slot": slot, "status": "service_failure",
        }
        slots.append(row)
        if record.status == "failed":
            continue
        try:
            expression = contract_benchmark.load_expression(record.response_text)
        except (ValueError, RecursionError):
            row["status"] = "syntax_failure"
            continue
        try:
            evidence = contract_benchmark.verify(sparse_tasks[upstream_task], expression)
            if not contract_benchmark.replay(sparse_tasks[upstream_task], expression, evidence):
                raise ValueError("sparse verification replay failed")
            outputs = [evidence["outputs"][i] for i in positions]
        except (ValueError, TypeError, RecursionError):
            row["status"] = "evaluation_failure"
            continue
        if evidence["status"] != "proved":
            row["status"] = "sparse_rejected"
            continue
        row["status"] = "sparse_passing"
        vectors.append({"candidate_id": candidate_id, "outputs": outputs})
    return slots, vectors, contract_benchmark.digest(source_payloads)


def _freeze_upstream(selection):
    """Run the upstream selector with only sparse-passing numeric behaviors."""
    frozen = []
    for group, task_id, condition, slots, rows in offline.committee_rows(selection):
        eligible_ids = [row["candidate_id"] for row in slots if row["status"] == "sparse_passing"]
        panel = query_baselines.CandidatePanel(
            tuple(selection["query_inputs"]), tuple(
                query_baselines.Candidate(candidate_id, outputs)
                for candidate_id, outputs in zip(eligible_ids, rows)))
        choices = query_baselines.choose_queries(panel, seed=selection["selection_seed"])
        frozen.append({
            "group_id": group, "task_condition_id": f"{task_id}-{condition}",
            "choices": [
                {"baseline": choice.baseline, "selected_input": choice.selected_input,
                 "query_spend": choice.query_spend, "tied_inputs": list(choice.tied_inputs),
                 "choice_distribution": [
                     {"input": x, "probability": offline._fraction_json(probability)}
                     for x, probability in choice.choice_distribution]}
                for choice in (choices[arm] for arm in offline.BASELINES)
            ],
        })
    return frozen


def _attach_references(tasks, anonymous_tasks, selection):
    exact = {task["task_id"]: task for task in tasks if task["variant"] == "exact"}
    labels = []
    for upstream, task_id in anonymous_tasks.items():
        obligations = exact[upstream.removesuffix("-sparse") + "-exact"]["obligations"]
        if tuple(x for x, _ in obligations) != offline.DOMAIN:
            raise ValueError("exact references must cover the ordered finite domain")
        labels.append({"task_id": task_id, "outputs": [value for _, value in obligations]})
    truth = {row["task_id"]: tuple(row["outputs"][offline.DOMAIN.index(x)]
                                  for x in offline.QUERY_INPUTS) for row in labels}
    vectors = {row["candidate_id"]: tuple(row["outputs"]) for row in selection["vectors"]}
    outcomes = []
    for slot in selection["slots"]:
        if slot["status"] not in ("sparse_passing", "sparse_rejected"):
            continue
        outcome = "neither" if slot["status"] == "sparse_rejected" else (
            "exact" if vectors[slot["candidate_id"]] == truth[slot["task_id"]] else "sparse_only")
        outcomes.append({"candidate_id": slot["candidate_id"], "outcome": outcome})
    return {"domain_inputs": list(offline.DOMAIN), "tasks": labels, "slot_outcomes": outcomes}


def build_snapshot(*, original_root=DEFAULT_ORIGINAL, replication_root=DEFAULT_REPLICATIONS):
    """Create a fixed 480-slot, two-draw snapshot without modifying any input.

    Strict original auditing already consults the shared exact oracle. Its
    outcomes are used only for a final accounting check, never for selection.
    """
    original_root, replication_root = Path(original_root), Path(replication_root)
    source_hashes = _source_hashes()
    validation = strict_analyzer.analyze(original_root, partial=False)
    tasks = composed_contracts.build_composed_tasks()
    sparse_tasks = {task["task_id"]: task for task in tasks if task["variant"] == "sparse"}
    if (len(sparse_tasks) != 24 or tuple(contract_benchmark.DOMAIN) != offline.DOMAIN
            or tuple(contract_benchmark.ANCHORS) != offline.ANCHORS
            or tuple(query_baselines.BASELINE_ORDER) != offline.BASELINES):
        raise ValueError("unexpected bounded panel or selector plan")
    anonymous_tasks = dict(zip(sorted(sparse_tasks), offline.TASK_IDS))
    jobs_by_replicate = {
        1: strict_analyzer._planned_jobs(),
        2: _replication_jobs(replication_root / "rep02"),
    }
    plan_hashes = {str(rep): contract_benchmark.digest(jobs)
                   for rep, jobs in jobs_by_replicate.items()}
    if plan_hashes["1"] != validation["plan_sha256"]:
        raise ValueError("strict original plan changed")
    slots, vectors, receipt_hashes, models = [], [], {}, {}
    for rep, root in ((1, original_root), (2, replication_root / "rep02")):
        draw_slots, draw_vectors, receipt_hash = _derive_draw(
            root, rep, jobs_by_replicate[rep], sparse_tasks, anonymous_tasks, models)
        slots.extend(draw_slots)
        vectors.extend(draw_vectors)
        receipt_hashes[str(rep)] = receipt_hash
    condition_order = {condition: i for i, condition in enumerate(offline.CONDITIONS)}
    slots.sort(key=lambda row: (row["replicate"], row["task_id"],
                               condition_order[row["condition"]], row["slot"]))
    slot_order = {row["candidate_id"]: i for i, row in enumerate(slots)}
    vectors.sort(key=lambda row: slot_order[row["candidate_id"]])
    selection = {
        "domain_inputs": list(offline.DOMAIN), "anchor_inputs": list(offline.ANCHORS),
        "query_inputs": list(offline.QUERY_INPUTS), "replicates": [1, 2],
        "task_ids": list(offline.TASK_IDS), "conditions": list(offline.CONDITIONS),
        "assigned_slots_per_committee": 5, "baseline_order": list(offline.BASELINES),
        "selection_seed": 0, "slots": slots, "vectors": vectors,
    }
    offline._validate_selection(selection)
    frozen = _freeze_upstream(selection)
    if frozen != offline.freeze_choices(selection):
        raise ValueError("independent selector does not reproduce upstream frozen choices")
    # Attach exact labels only after all 72 committee policy choices are frozen.
    references = _attach_references(tasks, anonymous_tasks, selection)
    accounting = offline.derive_accounting(selection, references)
    for condition in offline.CONDITIONS:
        reconstructed = offline._receipt_counts(accounting["by_replicate_condition"]["1"][condition])
        expected = {key: validation["by_condition"][condition][key] for key in offline.RECEIPT_KEYS}
        if reconstructed != expected:
            raise ValueError("numeric slot accounting does not match strict audit")
    if source_hashes != _source_hashes():
        raise ValueError("upstream source changed during snapshot export")
    snapshot = {
        "schema": offline.SCHEMA,
        "provenance": {
            "retrospective": True, "shared_oracles": True, "source_sha256": source_hashes,
            "plan_sha256_by_replicate": plan_hashes,
            "receipts_sha256_by_replicate": receipt_hashes,
        },
        "selection": selection, "frozen_choices": frozen,
        "reference_labels": references, "accounting": accounting,
    }
    for section in offline.HASHED_SECTIONS:
        snapshot[section + "_sha256"] = offline.digest(snapshot[section])
    snapshot["snapshot_sha256"] = offline.digest(snapshot)
    offline.validate_snapshot(snapshot)
    return snapshot


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--original", type=Path, default=DEFAULT_ORIGINAL)
    parser.add_argument("--replications", type=Path, default=DEFAULT_REPLICATIONS)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT,
                        help="new snapshot file, with existing files always preserved")
    args = parser.parse_args(argv)
    try:
        serialized = offline.serialize(build_snapshot(
            original_root=args.original, replication_root=args.replications))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as destination:
            destination.write(serialized)
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, IndexError,
            RecursionError, OverflowError):
        parser.error("numeric snapshot export failed validation or could not create a new output")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
