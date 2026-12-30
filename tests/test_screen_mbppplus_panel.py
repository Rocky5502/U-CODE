"""Adversarial offline tests for the inert MBPP+ metadata screen."""

from __future__ import annotations

import gzip
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/screen_mbppplus_panel.py"
SPEC = importlib.util.spec_from_file_location("screen_mbppplus_panel_under_test", SCRIPT)
screen = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(screen)


def _record(task_id: str, plus_input=None) -> dict:
    return {
        "task_id": task_id,
        "prompt": f"PROMPT_SENTINEL_{task_id} Write a small function.",
        "entry_point": "sample_function",
        "canonical_solution": f"CANONICAL_SENTINEL_{task_id}\nreturn value\n",
        "base_input": [[1], [2, "x"]],
        "plus_input": [[3], [4, "y"]] if plus_input is None else plus_input,
        "contract": f"CONTRACT_SENTINEL_{task_id}\nassert sample_function(1) == 1\n",
        "assertion": f"ASSERTION_SENTINEL_{task_id}\nassert sample_function(1) == 1\n",
        "atol": 1e-6,
    }


def _source_bytes(rows: list[dict]) -> tuple[bytes, bytes]:
    raw = ("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n").encode("utf-8")
    return gzip.compress(raw, mtime=0), raw


class MbppPlusScreenTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="mbppplus-screen-tests-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.rows = [
            _record("Mbpp/2"),
            _record("Mbpp/19"),
            _record("Mbpp/104"),
            _record("Mbpp/793", {}),
        ]
        self.compressed, self.raw = _source_bytes(self.rows)
        self.license = b"Synthetic Apache license fixture for tests only.\n"
        self._patch_constants()

    def _patch_constants(self, rows=None):
        rows = self.rows if rows is None else rows
        compressed, raw = _source_bytes(rows)
        values = {
            "EXPECTED_GZIP_SHA256": screen.sha256(compressed),
            "EXPECTED_JSONL_SHA256": screen.sha256(raw),
            "EXPECTED_LICENSE_SHA256": screen.sha256(self.license),
            "EXPECTED_GZIP_BYTES": len(compressed),
            "EXPECTED_JSONL_BYTES": len(raw),
            "EXPECTED_LICENSE_BYTES": len(self.license),
            "EXPECTED_RECORDS": len(rows),
            "SOURCE_DATA_GIT_BLOB_SHA1": screen.git_blob_sha1(compressed),
            "SOURCE_LICENSE_GIT_BLOB_SHA1": screen.git_blob_sha1(self.license),
        }
        patcher = mock.patch.multiple(screen, **values)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.compressed, self.raw = compressed, raw

    def _manifest(self, rows=None, panel_size=3):
        rows = self.rows if rows is None else rows
        compressed, raw = _source_bytes(rows)
        with mock.patch.multiple(
            screen,
            EXPECTED_GZIP_SHA256=screen.sha256(compressed),
            EXPECTED_JSONL_SHA256=screen.sha256(raw),
            EXPECTED_LICENSE_SHA256=screen.sha256(self.license),
            EXPECTED_GZIP_BYTES=len(compressed),
            EXPECTED_JSONL_BYTES=len(raw),
            EXPECTED_LICENSE_BYTES=len(self.license),
            EXPECTED_RECORDS=len(rows),
            SOURCE_DATA_GIT_BLOB_SHA1=screen.git_blob_sha1(compressed),
            SOURCE_LICENSE_GIT_BLOB_SHA1=screen.git_blob_sha1(self.license),
        ):
            return screen.build_manifest(compressed, self.license, seed=20261228, panel_size=panel_size)

    def test_manifest_has_per_task_hashes_and_lengths_without_source_text(self):
        manifest = self._manifest()
        serialized = json.dumps(manifest, ensure_ascii=False, sort_keys=True)
        for sentinel in ("PROMPT_SENTINEL", "CANONICAL_SENTINEL", "CONTRACT_SENTINEL", "ASSERTION_SENTINEL"):
            self.assertNotIn(sentinel, serialized)
        self.assertEqual(manifest["selection"]["panel_count"], 3)
        self.assertFalse(manifest["validation"]["dataset_code_executed"])
        self.assertFalse(manifest["validation"]["dataset_code_imported"])
        self.assertEqual(manifest["validation"]["model_api_requests"], 0)
        for task in manifest["tasks"]:
            source = next(row for row in self.rows if row["task_id"] == task["task_id"])
            self.assertEqual(task["prompt"]["sha256"], screen.sha256(source["prompt"].encode()))
            self.assertEqual(task["canonical_solution"]["utf8_bytes"], len(source["canonical_solution"].encode()))
            self.assertEqual(task["assertion"]["sha256"], screen.sha256(source["assertion"].encode()))
            self.assertEqual(task["contract"]["sha256"], screen.sha256(source["contract"].encode()))
            self.assertEqual(task["inputs"]["base_input"]["case_count"], len(source["base_input"]))
            self.assertEqual(task["inputs"]["plus_input"]["case_count"], len(source["plus_input"]))
            self.assertNotIn("text", task["prompt"])
            self.assertNotIn("text", task["assertion"])

    def test_selection_depends_only_on_seed_and_task_ids(self):
        first = self._manifest(panel_size=3)
        reordered = list(reversed(self.rows))
        second = self._manifest(rows=reordered, panel_size=3)
        changed = [dict(row, prompt="changed", canonical_solution="changed", assertion="changed") for row in self.rows]
        third = self._manifest(rows=changed, panel_size=3)
        first_ids = [row["task_id"] for row in first["tasks"]]
        self.assertEqual(first_ids, [row["task_id"] for row in second["tasks"]])
        self.assertEqual(first_ids, [row["task_id"] for row in third["tasks"]])
        expected = screen.select_task_ids([row["task_id"] for row in self.rows], 20261228, 3)
        self.assertEqual(first_ids, expected)

    def test_selected_tasks_are_sorted_by_numeric_id_after_hash_sampling(self):
        selected = screen.select_task_ids([row["task_id"] for row in self.rows], 20261228, 4)
        numbers = [int(value.split("/")[1]) for value in selected]
        self.assertEqual(numbers, sorted(numbers))

    def test_empty_plus_input_mapping_is_only_accepted_for_pinned_exception(self):
        self.assertEqual(screen.validate_record(_record("Mbpp/793", {}))["task_id"], "Mbpp/793")
        with self.assertRaises(screen.ScreenError):
            screen.validate_record(_record("Mbpp/793", {"unexpected": []}))
        with self.assertRaises(screen.ScreenError):
            screen.validate_record(_record("Mbpp/2", {}))

    def test_only_the_exact_pinned_nonfinite_paths_are_accepted_as_tagged_input(self):
        record = _record("Mbpp/404")
        plus_input = [[0, 0] for _ in range(94)]
        for location, token in screen.EXPECTED_NONFINITE_INPUTS:
            match = re.fullmatch(r"plus_input\[(\d+)\]\[(\d+)\]", location)
            plus_input[int(match.group(1))][int(match.group(2))] = screen.SourceNonFinite(token)
        record["plus_input"] = plus_input
        self.assertEqual(
            screen.validate_record(record, allow_pinned_source_exception=True)["task_id"],
            "Mbpp/404",
        )
        record["plus_input"][0][0] = screen.SourceNonFinite("Infinity")
        with self.assertRaises(screen.ScreenError):
            screen.validate_record(record, allow_pinned_source_exception=True)
        with self.assertRaises(screen.ScreenError):
            screen.validate_record(record, allow_pinned_source_exception=False)

    def test_rejects_non_vector_inputs_and_invalid_tolerance(self):
        bad_base = _record("Mbpp/2")
        bad_base["base_input"] = [1, 2]
        with self.assertRaises(screen.ScreenError):
            screen.validate_record(bad_base)
        bad_plus = _record("Mbpp/2")
        bad_plus["plus_input"] = [[object()]]
        with self.assertRaises(screen.ScreenError):
            screen.validate_record(bad_plus)
        bad_tolerance = _record("Mbpp/2")
        bad_tolerance["atol"] = True
        with self.assertRaises(screen.ScreenError):
            screen.validate_record(bad_tolerance)

    def test_rejects_duplicate_json_keys_and_duplicate_task_ids(self):
        duplicate_key = b'{"task_id":"Mbpp/2","task_id":"Mbpp/3"}\n'
        with self.assertRaises(screen.ScreenError):
            screen.parse_jsonl(duplicate_key, expected_records=1)
        rows = [_record("Mbpp/2"), _record("Mbpp/2")]
        compressed, raw = _source_bytes(rows)
        with mock.patch.multiple(
            screen,
            EXPECTED_GZIP_SHA256=screen.sha256(compressed),
            EXPECTED_JSONL_SHA256=screen.sha256(raw),
            EXPECTED_GZIP_BYTES=len(compressed),
            EXPECTED_JSONL_BYTES=len(raw),
            EXPECTED_RECORDS=2,
            SOURCE_DATA_GIT_BLOB_SHA1=screen.git_blob_sha1(compressed),
        ):
            with self.assertRaises(screen.ScreenError):
                screen.parse_records(compressed)

    def test_rejects_unknown_fields_wrong_types_and_nonfinite_json(self):
        extra = _record("Mbpp/2")
        extra["surprise"] = "value"
        with self.assertRaises(screen.ScreenError):
            screen.validate_record(extra)
        wrong_text = _record("Mbpp/2")
        wrong_text["prompt"] = ["not", "text"]
        with self.assertRaises(screen.ScreenError):
            screen.validate_record(wrong_text)
        with self.assertRaises(screen.ScreenError):
            screen.parse_jsonl(b'{"x":NaN}\n', expected_records=1)

    def test_rejects_truncated_trailing_and_concatenated_gzip(self):
        data = self.compressed
        for malformed in (data[:-1], data + b"trailing", data + data):
            with self.assertRaises(screen.ScreenError):
                screen.decompress_jsonl(malformed)

    def test_build_manifest_checks_source_hashes_and_license_identity(self):
        with mock.patch.object(screen, "EXPECTED_GZIP_SHA256", "0" * 64):
            with self.assertRaises(screen.ScreenError):
                screen.build_manifest(self.compressed, self.license, seed=1, panel_size=1)
        with mock.patch.object(screen, "EXPECTED_LICENSE_SHA256", "0" * 64):
            with self.assertRaises(screen.ScreenError):
                screen.build_manifest(self.compressed, self.license, seed=1, panel_size=1)

    def test_exact_manifest_bytes_are_deterministic(self):
        first = self._manifest(panel_size=3)
        second = self._manifest(panel_size=3)
        self.assertEqual(screen.manifest_bytes(first), screen.manifest_bytes(second))
        self.assertNotIn(b"timestamp", screen.manifest_bytes(first))

    def test_path_validation_requires_only_pinned_local_paths(self):
        source_dir = self.root / "runs/mbppplus_source" / screen.SOURCE_COMMIT
        source_dir.mkdir(parents=True)
        gzip_path = source_dir / "MbppPlus.jsonl.gz"
        license_path = source_dir / "LICENSE"
        gzip_path.write_bytes(self.compressed)
        license_path.write_bytes(self.license)
        (self.root / "data/external_control").mkdir(parents=True)
        output_path = self.root / "data/external_control/mbppplus_screen_manifest.json"
        screen.validate_paths(self.root, gzip_path, license_path, output_path)
        with self.assertRaises(screen.ScreenError):
            screen.validate_paths(self.root, gzip_path, license_path, self.root / "outside.json")
        with self.assertRaises(screen.ScreenError):
            screen.validate_paths(self.root, gzip_path, source_dir / "missing-license", output_path)

    def test_checked_in_manifest_uses_pinned_source_and_no_payload_text(self):
        path = SCRIPT.parents[1] / "data/external_control/mbppplus_screen_manifest.json"
        if not path.exists():
            self.skipTest("the verified pinned-source manifest has not been prepared")
        manifest = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["source"]["revision"], screen.SOURCE_COMMIT)
        self.assertEqual(manifest["source"]["record_count"], 378)
        self.assertEqual(
            manifest["source"]["data_git_blob_sha1"],
            screen.git_blob_sha1(
                (path.parents[2] / "runs/mbppplus_source" / screen.SOURCE_COMMIT / "MbppPlus.jsonl.gz").read_bytes()
            ),
        )
        self.assertEqual(
            manifest["license"]["git_blob_sha1"],
            screen.git_blob_sha1(
                (path.parents[2] / "runs/mbppplus_source" / screen.SOURCE_COMMIT / "LICENSE").read_bytes()
            ),
        )
        self.assertEqual(manifest["selection"]["panel_count"], 60)
        self.assertEqual(len(manifest["tasks"]), 60)
        anomalies = manifest["source_audit"]["sampling_frame_anomalies"]
        self.assertEqual(anomalies["records_retained_in_full_census"], ["Mbpp/404", "Mbpp/793"])
        self.assertEqual(anomalies["nonfinite_infinity_token_count_at_Mbpp_404"], 15)
        self.assertEqual(anomalies["selected_panel_anomaly_ids"], [])
        self.assertEqual(anomalies["retained_but_unselected_ids"], ["Mbpp/404", "Mbpp/793"])
        for task in manifest["tasks"]:
            for field in ("prompt", "canonical_solution", "contract", "assertion"):
                self.assertEqual(
                    set(task[field]),
                    {"sha256", "utf8_bytes", "characters", "line_count"},
                )
            for field in ("base_input", "plus_input"):
                self.assertEqual(
                    set(task["inputs"][field]),
                    {
                        "shape",
                        "case_count",
                        "argument_arity_counts",
                        "sha256",
                        "canonical_json_utf8_bytes",
                    },
                )


if __name__ == "__main__":
    unittest.main()
