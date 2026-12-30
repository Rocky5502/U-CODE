"""Small numeric committees in the full two-draw replay format."""
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import count_replay, draw_stability, tie_bounds, vote_baselines
from scripts import replay_query_behavior_snapshot as replay
from scripts.derive_column_counts import derive
from scripts.export_query_behavior_snapshot import _freeze_upstream
from test_query_behavior_snapshot import reseal


# Each letter is one passing slot. T is exact. A and C miss only the first
# query (with different outputs), B misses only the second. Other slots fail.
EXAMPLES = {
    "t01": ("AABTT", "ACC"),
    "t02": ("TTTTT", "TTTTT"),
    "t03": ("", "BB"),
    "t05": ("BBB", "AT"),
    "t07": ("T", "AA"),
    "t09": ("A", "CC"),
}
OFFSETS = {"T": (0, 0), "A": (1, 0), "B": (0, 1), "C": (2, 0)}


def numeric_snapshot():
    selection = {
        "domain_inputs": list(replay.DOMAIN), "anchor_inputs": list(replay.ANCHORS),
        "query_inputs": list(replay.QUERY_INPUTS), "replicates": [1, 2],
        "task_ids": list(replay.TASK_IDS), "conditions": list(replay.CONDITIONS),
        "assigned_slots_per_committee": 5, "baseline_order": list(replay.BASELINES),
        "selection_seed": 0, "slots": [], "vectors": [],
    }
    references = {
        "domain_inputs": list(replay.DOMAIN), "slot_outcomes": [],
        "tasks": [{"task_id": task, "outputs": [i + x for x in replay.DOMAIN]}
                  for i, task in enumerate(replay.TASK_IDS)],
    }
    for draw in (1, 2):
        for i, task in enumerate(replay.TASK_IDS):
            examples = EXAMPLES.get(task, ("", ""))[draw - 1]
            # Every prose committee has an error, even on empty examples tasks.
            for condition, rows in (("prose", "C"), ("examples", examples)):
                for slot, letter in enumerate(rows.ljust(5), 1):
                    candidate = f"r{draw:02d}-{task}-{condition}-s{slot:02d}"
                    passing = letter != " "
                    selection["slots"].append({
                        "candidate_id": candidate, "task_id": task, "replicate": draw,
                        "task_condition_id": f"{task}-{condition}", "condition": condition,
                        "slot": slot, "status": "sparse_passing" if passing else "service_failure",
                    })
                    if passing:
                        outputs = [i + x for x in replay.QUERY_INPUTS]
                        for j, delta in enumerate(OFFSETS[letter]):
                            outputs[j] += delta
                        selection["vectors"].append({"candidate_id": candidate, "outputs": outputs})
                        references["slot_outcomes"].append({
                            "candidate_id": candidate,
                            "outcome": "exact" if letter == "T" else "sparse_only",
                        })

    return reseal({
        "schema": replay.SCHEMA,
        "provenance": {
            "retrospective": True, "shared_oracles": True,
            "source_sha256": {k: replay.digest(k) for k in replay.SOURCE_KEYS},
            "plan_sha256_by_replicate": {k: replay.digest("plan" + k) for k in ("1", "2")},
            "receipts_sha256_by_replicate": {k: replay.digest("synthetic" + k) for k in ("1", "2")},
        },
        "selection": selection, "frozen_choices": _freeze_upstream(selection),
        "reference_labels": references, "accounting": replay.derive_accounting(selection, references),
    })


class SnapshotCase(unittest.TestCase):
    """Keep real file loading, digest checks and independent selection validation."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.stack = ExitStack()
        cls.addClassCleanup(cls.stack.close)
        cls.root = Path(cls.stack.enter_context(TemporaryDirectory()))
        cls.path = cls.root / "synthetic.json"
        payload = replay.serialize(numeric_snapshot()).encode("utf-8")
        cls.path.write_bytes(payload)
        for module in (draw_stability, vote_baselines):
            cls.stack.enter_context(patch.object(module, "SNAPSHOT", cls.path))
            cls.stack.enter_context(patch.object(module, "FILE_SHA256", sha256(payload).hexdigest()))


class ColumnCase(SnapshotCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.counts = derive()
        path = cls.root / "columns.json"
        path.write_text(json.dumps(cls.counts), encoding="utf-8")
        cls.stack.enter_context(patch.object(count_replay, "DATA", path))
        cls.stack.enter_context(patch.object(tie_bounds, "ROOT", cls.root))
        cls.stack.enter_context(patch.object(tie_bounds, "DATA", path))
