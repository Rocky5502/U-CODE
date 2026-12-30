"""Send one explicitly authorized prompt to a configured provider and receipt it."""
from __future__ import annotations

import argparse
from pathlib import Path

from ucode.provider_clients import ProviderAPIError, ProviderClient
from ucode.provider_registry import ProviderResponseRecord, prompt_digest, write_jsonl


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "provider", choices=("openai", "anthropic", "google", "deepseek", "moonshot_kimi", "qwen")
    )
    parser.add_argument("prompt_file", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--request-id", required=True)
    parser.add_argument("--max-output-tokens", type=int, default=2048)
    parser.add_argument("--timeout-seconds", type=float, default=120.0)
    parser.add_argument(
        "--live-api", action="store_true", help="required to send the prompt to a hosted provider"
    )
    args = parser.parse_args()
    if not args.live_api:
        parser.error(
            "no API request was sent. Add --live-api only after reviewing prompt privacy and provider billing"
        )
    if args.output.exists():
        parser.error("choose a fresh receipt path to avoid replacing an earlier run")
    prompt = args.prompt_file.read_text(encoding="utf-8")
    client = ProviderClient.from_environment(args.provider, timeout_seconds=args.timeout_seconds)
    try:
        receipt = client.complete(
            prompt, request_id=args.request_id, max_output_tokens=args.max_output_tokens
        )
    except ProviderAPIError as exc:
        failed = ProviderResponseRecord(
            request_id=args.request_id,
            provider_id=client.spec.provider_id,
            model_id=client.model_id,
            prompt_sha256=prompt_digest(prompt),
            response_text="",
            finish_reason="error",
            status="failed",
            error_category=str(exc),
            elapsed_seconds=getattr(exc, "elapsed_seconds", 0.0),
            input_tokens=getattr(exc, "input_tokens", None),
            output_tokens=getattr(exc, "output_tokens", None),
            usage_metadata=getattr(exc, "usage_metadata", None),
        )
        write_jsonl([failed], args.output)
        print(f"provider call failed; redacted failure receipt written to {args.output}")
        return 2
    write_jsonl([receipt], args.output)
    print(f"provider receipt written to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
