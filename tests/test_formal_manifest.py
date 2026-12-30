from pathlib import Path
import json
import shutil
import tempfile
import unittest

from ucode.formal_manifest import (
    load_benchmark_manifest,
    load_benchmark_manifest_with_bindings,
    validate_benchmark_manifest,
)


class FormalManifestTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(__file__).parents[1] / "data/formal_verification/benchmark_manifest.json"

    def test_bundled_formal_manifest_is_valid(self):
        records = load_benchmark_manifest(self.path)
        self.assertGreaterEqual(len(records), 4)
        self.assertTrue(any(record["status"] == "bundled_smoke" for record in records))
        self.assertTrue(all(record["license_review"] for record in records))

    def test_admitted_external_benchmark_requires_independent_receipt_digests(self):
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        candidate = next(row for row in payload["benchmarks"] if row["benchmark_id"] == "code2inv")
        candidate["status"] = "admitted"
        candidate["task_count"] = 10
        with self.assertRaisesRegex(ValueError, "lacks valid independent receipt digests"):
            validate_benchmark_manifest(payload)

    def test_contract_pairs_binding_survives_anonymous_package_rename(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            package = Path(temporary_directory) / "anonymous-package"
            copied_data = package / "data" / "formal_verification"
            shutil.copytree(self.path.parent, copied_data)

            records, bindings = load_benchmark_manifest_with_bindings(
                copied_data / "benchmark_manifest.json"
            )

        contract_pairs = next(
            row for row in records if row["benchmark_id"] == "contract_pairs_v1"
        )
        self.assertEqual(
            contract_pairs["source_sha256"],
            "94849b1d2b7de704ddf38771857c16ee3484ba30a476f7854ef34941984fb413",
        )
        self.assertEqual(contract_pairs["task_count"], 96)
        self.assertEqual(
            bindings,
            (
                {
                    "benchmark_id": "contract_pairs_v1",
                    "task_file": "contract_pairs/tasks.jsonl",
                    "source_sha256": "94849b1d2b7de704ddf38771857c16ee3484ba30a476f7854ef34941984fb413",
                    "task_count": 96,
                    "variant_counts": {"exact": 48, "sparse": 48},
                    "split_counts": {"train": 48, "calibration": 24, "test": 24},
                },
            ),
        )

    def test_contract_pairs_task_file_tamper_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            copied_data = Path(temporary_directory) / "data" / "formal_verification"
            shutil.copytree(self.path.parent, copied_data)
            task_file = copied_data / "contract_pairs" / "tasks.jsonl"
            task_file.write_bytes(task_file.read_bytes() + b"\n")

            with self.assertRaisesRegex(ValueError, "source_sha256 mismatch"):
                load_benchmark_manifest(copied_data / "benchmark_manifest.json")

    def test_contract_pairs_task_count_is_bound_to_actual_file(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            copied_data = Path(temporary_directory) / "data" / "formal_verification"
            shutil.copytree(self.path.parent, copied_data)
            manifest_path = copied_data / "benchmark_manifest.json"
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            contract_pairs = next(
                row for row in payload["benchmarks"] if row["benchmark_id"] == "contract_pairs_v1"
            )
            contract_pairs["task_count"] = 95
            manifest_path.write_text(json.dumps(payload), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "task_count mismatch"):
                load_benchmark_manifest(manifest_path)


if __name__ == "__main__":
    unittest.main()
