from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ucode import provider_registry
from ucode.cloudrouter import (
    CloudRouterConfigurationError,
    build_cloudrouter_gateway,
    normalize_cloudrouter_base_url,
)
from ucode.provider_clients import ProviderClient, ProviderAPIError


GATEWAY_SPECS = provider_registry.GATEWAY_PROVIDER_SPECS


class CloudRouterTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.private_dir = Path(self.temp_dir.name)
        (self.private_dir / "CloudRouter.txt").write_text(
            "\n".join(
                [
                    "CLOUDROUTER_API_KEY=",
                    r"CLOUDROUTER_BASE_URL=https\://console.cloudrouter.online/v1/",
                    "UCODE_OPENAI_MODEL=fake-openai-key",
                    "CLOUDROUTER_ANTHROPIC_API_KEY=fake-anthropic-key",
                    "CLOUDROUTER_KIMI_API_KEY=fake-kimi-key",
                    "UCODE_GML_MODEL=fake-retired-glm-key",
                    "UCODE_QWEN_MODEL=fake-qwen-key",
                ]
            ),
            encoding="utf-8",
        )
        (self.private_dir / "Models.txt").write_text(
            "UCODE_OPENAI_MODEL=mock/gateway-model\nUCODE_ANTHROPIC_MODEL=mock/anthropic-model\n",
            encoding="utf-8",
        )
        with (self.private_dir / "Models.txt").open("a", encoding="utf-8") as handle:
            handle.write(
                "UCODE_KIMI_MODEL=mock/kimi-model\n"
                "UCODE_GLM_MODEL=mock/retired-glm-model\n"
                "UCODE_QWEN_MODEL=mock/qwen-model\n"
            )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_normalizes_only_approved_origin(self):
        self.assertEqual(
            normalize_cloudrouter_base_url(r" https\://console.cloudrouter.online/v1/ "),
            "https://console.cloudrouter.online/v1",
        )
        with self.assertRaises(CloudRouterConfigurationError):
            normalize_cloudrouter_base_url("https://example.invalid/v1")
        with self.assertRaises(CloudRouterConfigurationError):
            normalize_cloudrouter_base_url("https://console.cloudrouter.online/v1/chat/completions")

    def test_prepares_bearer_only_clients_and_preserves_gateway_ids(self):
        captured = {}

        def transport(url, headers, payload, timeout):
            captured.update(url=url, headers=headers, payload=payload, timeout=timeout)
            return {
                "choices": [{"message": {"content": "candidate"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 3},
            }

        gateway = build_cloudrouter_gateway(
            ("openai", "moonshot_kimi", "qwen"),
            private_api_dir=self.private_dir,
            transport=transport,
            live_api=True,
        )
        receipt = gateway.complete("openai", "write code", request_id="run-openai")
        self.assertEqual(receipt.provider_id, "openai")
        self.assertEqual(receipt.model_id, "mock/gateway-model")
        self.assertEqual(captured["url"], "https://console.cloudrouter.online/v1/chat/completions")
        self.assertEqual(captured["headers"]["Authorization"], "Bearer fake-openai-key")
        self.assertNotIn("fake-openai-key", repr(gateway))
        self.assertNotIn("fake-openai-key", repr(ProviderClient(GATEWAY_SPECS[0], "model", "fake-openai-key")))
        qwen_receipt = gateway.complete("qwen", "write code", request_id="run-qwen")
        self.assertEqual(qwen_receipt.provider_id, "qwen")
        self.assertEqual(qwen_receipt.model_id, "mock/qwen-model")

    def test_gateway_panel_replaces_glm_with_qwen(self):
        provider_ids = {spec.provider_id for spec in GATEWAY_SPECS}
        self.assertIn("qwen", provider_ids)
        self.assertNotIn("glm", provider_ids)

    def test_model_file_values_are_not_taken_from_legacy_secret_fields(self):
        (self.private_dir / "Models.txt").write_text(
            "UCODE_OPENAI_MODEL=fake-openai-key\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(CloudRouterConfigurationError, "model ID") as context:
            build_cloudrouter_gateway(
                ("openai",),
                private_api_dir=self.private_dir,
                transport=lambda *args: {},
                live_api=True,
            )
        self.assertNotIn("fake-openai-key", str(context.exception))

    def test_no_credential_echo_or_failure_metadata_leaks(self):
        for response in [
            {"choices": [{"message": {"content": "fake-anthropic-key"}}]},
            {"choices": [], "usage": {"unsafe": "fake-openai-key"}},
        ]:
            gateway = build_cloudrouter_gateway(
                ("openai",), private_api_dir=self.private_dir,
                transport=lambda *args: response, live_api=True,
            )
            with self.assertRaises(ProviderAPIError) as caught:
                gateway.complete("openai", "calculate", request_id="check")
            self.assertNotIn("fake-", str(caught.exception))
            self.assertIsNone(caught.exception.usage_metadata)

    def test_global_key_must_remain_empty_and_live_mode_explicit(self):
        with self.assertRaisesRegex(CloudRouterConfigurationError, "live-api"):
            build_cloudrouter_gateway(("openai",), private_api_dir=self.private_dir)
        p = self.private_dir / "CloudRouter.txt"
        p.write_text(p.read_text().replace("CLOUDROUTER_API_KEY=", "CLOUDROUTER_API_KEY=fake"))
        with self.assertRaisesRegex(CloudRouterConfigurationError, "unsupported"):
            build_cloudrouter_gateway(("openai",), private_api_dir=self.private_dir, live_api=True)

    def test_missing_selected_model_preflights_before_transport(self):
        calls = []
        with self.assertRaises(CloudRouterConfigurationError):
            build_cloudrouter_gateway(
                ("openai", "google"),
                private_api_dir=self.private_dir,
                transport=lambda *args: calls.append(args) or {},
                live_api=True,
            )
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
