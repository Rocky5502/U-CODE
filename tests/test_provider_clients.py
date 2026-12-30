from __future__ import annotations

import unittest

from ucode.provider_clients import ProviderAPIError, ProviderClient
from ucode.provider_registry import DEFAULT_PROVIDER_SPECS


class ProviderClientTests(unittest.TestCase):
    def _client(self, provider_id, response):
        captured = {}

        def transport(url, headers, payload, timeout):
            captured.update(url=url, headers=headers, payload=payload, timeout=timeout)
            return response

        spec = next(spec for spec in DEFAULT_PROVIDER_SPECS if spec.provider_id == provider_id)
        return ProviderClient(spec, "test-model", "test-secret", transport=transport), captured

    def test_openai_responses_receipt(self):
        client, captured = self._client(
            "openai",
            {
                "id": "remote-1",
                "status": "completed",
                "output": [
                    {"type": "message", "content": [{"type": "output_text", "text": "candidate"}]}
                ],
                "usage": {"input_tokens": 12, "output_tokens": 5},
            },
        )
        receipt = client.complete("write code", request_id="local-1", max_output_tokens=200)
        self.assertEqual(receipt.response_text, "candidate")
        self.assertEqual(receipt.input_tokens, 12)
        self.assertIn("/v1/responses", captured["url"])
        self.assertNotIn("test-secret", str(receipt.to_json()))

    def test_anthropic_messages_receipt(self):
        client, captured = self._client(
            "anthropic",
            {
                "id": "remote-2",
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "candidate"}],
                "usage": {"input_tokens": 9, "output_tokens": 4},
            },
        )
        receipt = client.complete("write code", request_id="local-2")
        self.assertEqual(receipt.response_text, "candidate")
        self.assertIn("/v1/messages", captured["url"])
        self.assertEqual(captured["headers"]["x-api-key"], "test-secret")

    def test_google_generate_content_receipt(self):
        client, captured = self._client(
            "google",
            {
                "status": "completed",
                "steps": [
                    {"type": "model_output", "content": [{"type": "text", "text": "candidate"}]}
                ],
                "usage": {
                    "total_input_tokens": 8,
                    "total_output_tokens": 3,
                    "total_thought_tokens": 2,
                },
            },
        )
        receipt = client.complete("write code", request_id="local-3")
        self.assertEqual(receipt.response_text, "candidate")
        self.assertIn("/interactions", captured["url"])
        self.assertEqual(captured["headers"]["x-goog-api-key"], "test-secret")
        self.assertFalse(captured["payload"]["store"])
        self.assertEqual(receipt.output_tokens, 5)

    def test_openai_compatible_provider_receipt(self):
        client, captured = self._client(
            "deepseek",
            {
                "id": "remote-4",
                "choices": [{"message": {"content": "candidate"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 2},
            },
        )
        receipt = client.complete("write code", request_id="local-4")
        self.assertEqual(receipt.response_text, "candidate")
        self.assertIn("/chat/completions", captured["url"])
        self.assertEqual(captured["headers"]["Authorization"], "Bearer test-secret")

    def test_empty_provider_response_fails_closed(self):
        client, _ = self._client("openai", {"output": [], "status": "incomplete"})
        with self.assertRaises(ProviderAPIError):
            client.complete("write code", request_id="local-5")

    def test_missing_model_or_secret_is_rejected_before_transport(self):
        spec = next(spec for spec in DEFAULT_PROVIDER_SPECS if spec.provider_id == "openai")
        with self.assertRaises(ValueError):
            ProviderClient(spec, "", "secret")
        with self.assertRaises(ValueError):
            ProviderClient(spec, "model", "")

    def test_qwen_requires_explicit_region_endpoint_in_environment_factory(self):
        with self.assertRaisesRegex(ValueError, "regional endpoint"):
            ProviderClient.from_environment(
                "qwen",
                environ={"UCODE_QWEN_MODEL": "model", "DASHSCOPE_API_KEY": "secret"},
                transport=lambda *args: {},
            )


if __name__ == "__main__":
    unittest.main()
