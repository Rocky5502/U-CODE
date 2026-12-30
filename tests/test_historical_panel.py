import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.audit_contract_panel import audit_panel
from scripts.run_contract_benchmark import main as run_benchmark
from ucode.contract_benchmark import build_tasks, prompt_for
from ucode.provider_registry import ProviderResponseRecord, prompt_digest, write_jsonl


class HistoricalPanelTests(unittest.TestCase):
    @staticmethod
    def receipts(model_id="historical-fixture", historical=True):
        exact_tasks = [task for task in build_tasks() if task["variant"] == "exact"]
        provider_ids = ["openai", "anthropic", "google", "deepseek", "moonshot_kimi"]
        provider_ids.append("glm" if historical else "qwen")
        return [
            ProviderResponseRecord(
                request_id=f"{task['task_id']}-{provider_id}",
                provider_id=provider_id,
                model_id=model_id,
                prompt_sha256=prompt_digest(prompt_for(task)),
                response_text='["*",2,"x"]',
                finish_reason="stop",
            )
            for task in exact_tasks
            for provider_id in provider_ids
        ]

    def test_historical_audit_accepts_six_provider_roster_with_glm(self):
        report = audit_panel(self.receipts(), historical_glm=True)

        self.assertEqual(set(report["models"]), {"openai", "anthropic", "google", "deepseek", "moonshot_kimi", "glm"})
        self.assertEqual(report["by_provider"]["glm"]["assigned"], 48)

    def test_historical_audit_requires_explicit_flag(self):
        with self.assertRaisesRegex(ValueError, "expected one attempt"):
            audit_panel(self.receipts(), historical_glm=False)

    def test_default_audit_keeps_active_gateway_roster(self):
        report = audit_panel(self.receipts(historical=False))

        self.assertEqual(
            set(report["models"]),
            {"openai", "anthropic", "google", "deepseek", "moonshot_kimi", "qwen"},
        )

    def test_historical_audit_rejects_model_changes_per_provider(self):
        receipts = self.receipts()
        receipts[-1] = ProviderResponseRecord(
            request_id=receipts[-1].request_id,
            provider_id=receipts[-1].provider_id,
            model_id="glm-changed",
            prompt_sha256=receipts[-1].prompt_sha256,
            response_text=receipts[-1].response_text,
            finish_reason=receipts[-1].finish_reason,
        )

        with self.assertRaisesRegex(ValueError, "single model per provider"):
            audit_panel(receipts, historical_glm=True)

    def test_audit_cli_historical_flag_selects_historical_roster(self):
        with TemporaryDirectory() as directory:
            receipt_path = Path(directory) / "receipts.jsonl"
            write_jsonl(self.receipts(), receipt_path)
            argv = [
                "audit_contract_panel",
                "--receipts",
                str(receipt_path),
                "--historical-glm",
            ]
            with patch("sys.argv", argv), redirect_stdout(StringIO()) as output:
                from scripts.audit_contract_panel import main as audit_main

                audit_main()

        report = json.loads(output.getvalue())
        self.assertEqual(set(report["models"]), {"openai", "anthropic", "google", "deepseek", "moonshot_kimi", "glm"})

    def test_runner_historical_flag_selects_historical_six_provider_roster(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            receipt_path = root / "receipt.jsonl"
            output_dir = root / "output"
            write_jsonl(self.receipts(), receipt_path)
            argv = [
                "run_contract_benchmark",
                "--receipts",
                str(receipt_path),
                "--output-dir",
                str(output_dir),
                "--historical-glm",
            ]
            with patch("sys.argv", argv), redirect_stdout(StringIO()):
                run_benchmark()

            summary = json.loads((output_dir / "panel.summary.json").read_text())
            self.assertEqual(summary["mode"], "cached_panel")
            self.assertEqual(
                summary["expected_provider_ids"],
                ["openai", "anthropic", "google", "deepseek", "moonshot_kimi", "glm"],
            )
            self.assertEqual(summary["expected_replicates"], 1)
            self.assertEqual(summary["requests"], 288)

    def test_runner_rejects_glm_without_historical_flag(self):
        receipt = self.receipts()[0]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            receipt_path = root / "receipt.jsonl"
            write_jsonl([receipt], receipt_path)
            argv = [
                "run_contract_benchmark",
                "--receipts",
                str(receipt_path),
                "--expected-providers",
                "glm",
            ]
            with patch("sys.argv", argv), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit):
                    run_benchmark()

    def test_runner_rejects_model_changes_per_provider(self):
        receipts = self.receipts()
        receipts[-1] = ProviderResponseRecord(
            request_id=receipts[-1].request_id,
            provider_id=receipts[-1].provider_id,
            model_id="glm-changed",
            prompt_sha256=receipts[-1].prompt_sha256,
            response_text=receipts[-1].response_text,
            finish_reason=receipts[-1].finish_reason,
        )
        with TemporaryDirectory() as directory:
            root = Path(directory)
            receipt_path = root / "receipts.jsonl"
            write_jsonl(receipts, receipt_path)
            argv = [
                "run_contract_benchmark",
                "--receipts",
                str(receipt_path),
                "--output-dir",
                str(root / "output"),
                "--historical-glm",
            ]
            with patch("sys.argv", argv), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit):
                    run_benchmark()


if __name__ == "__main__":
    unittest.main()
