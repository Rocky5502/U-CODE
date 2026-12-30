from pathlib import Path
import tempfile
import unittest

from ucode.provider_registry import (
    DEFAULT_PROVIDER_SPECS,
    GATEWAY_PROVIDER_SPECS,
    REGISTERED_PROVIDER_IDS,
    ProviderResponseRecord,
    prompt_digest,
    read_jsonl,
    write_jsonl,
)


class ProviderRegistryTests(unittest.TestCase):
    def test_registry_has_six_provider_slots(self):
        self.assertEqual(len(DEFAULT_PROVIDER_SPECS), 6)
        self.assertTrue(
            {spec.provider_id for spec in DEFAULT_PROVIDER_SPECS}
            >= {
                "openai",
                "anthropic",
                "google",
                "deepseek",
                "moonshot_kimi",
            }
        )

    def test_qwen_is_active_gateway_slot_and_glm_remains_replayable(self):
        active_gateway_ids = {spec.provider_id for spec in GATEWAY_PROVIDER_SPECS}
        self.assertEqual(len(active_gateway_ids), 6)
        self.assertIn("qwen", active_gateway_ids)
        self.assertNotIn("glm", active_gateway_ids)
        self.assertIn("glm", REGISTERED_PROVIDER_IDS)

    def test_response_receipts_round_trip(self):
        record = ProviderResponseRecord(
            request_id="r1",
            provider_id="openai",
            model_id="model-1",
            prompt_sha256=prompt_digest("prompt"),
            response_text="candidate",
            finish_reason="stop",
            input_tokens=3,
            output_tokens=2,
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "receipts.jsonl"
            write_jsonl([record], path)
            loaded = read_jsonl(path)
        self.assertEqual(loaded, (record,))
        self.assertEqual(loaded[0].response_sha256, record.response_sha256)

    def test_failed_provider_receipt_retains_no_response_body(self):
        record = ProviderResponseRecord(
            request_id="r-failed",
            provider_id="openai",
            model_id="model-1",
            prompt_sha256=prompt_digest("prompt"),
            response_text="",
            finish_reason="error",
            status="failed",
            error_category="provider returned HTTP 429",
        )
        self.assertEqual(record.to_json()["response_text"], "")
        self.assertIsNone(record.to_json()["response_sha256"])

    def test_failed_receipt_requires_safe_error_category(self):
        with self.assertRaises(ValueError):
            ProviderResponseRecord(
                request_id="r-failed",
                provider_id="openai",
                model_id="model-1",
                prompt_sha256=prompt_digest("prompt"),
                response_text="",
                finish_reason="error",
                status="failed",
            )


if __name__ == "__main__":
    unittest.main()
