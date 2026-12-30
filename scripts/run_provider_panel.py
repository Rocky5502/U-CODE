"""Run one prompt against a configured provider panel and save every attempt."""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from ucode.cloudrouter import (
    CloudRouterConfigurationError,
    build_cloudrouter_gateway,
    gateway_provider_specs,
)
from ucode.provider_clients import ProviderAPIError, ProviderClient
from ucode.provider_registry import (
    DEFAULT_PROVIDER_SPECS,
    ProviderResponseRecord,
    prompt_digest,
    write_jsonl,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prompt_file", type=Path)
    parser.add_argument(
        "--providers",
        nargs="+",
        default=None,
    )
    parser.add_argument(
        "--cloudrouter",
        action="store_true",
        help="use the explicit CloudRouter gateway configuration",
    )
    parser.add_argument("--request-prefix", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-output-tokens", type=int, default=2048)
    parser.add_argument("--timeout-seconds", type=float, default=120.0)
    parser.add_argument(
        "--live-api",
        action="store_true",
        help="required before sending the prompt to hosted providers",
    )
    args = parser.parse_args()
    if args.cloudrouter:
        if args.providers is None:
            parser.error("--cloudrouter requires explicit --providers")
        try:
            valid_provider_ids = {spec.provider_id for spec in gateway_provider_specs()}
        except CloudRouterConfigurationError as exc:
            parser.error(str(exc))
    else:
        args.providers = args.providers or [spec.provider_id for spec in DEFAULT_PROVIDER_SPECS]
        valid_provider_ids = {spec.provider_id for spec in DEFAULT_PROVIDER_SPECS}
    if any(provider_id not in valid_provider_ids for provider_id in args.providers):
        parser.error("unknown provider ID for the selected mode")
    if not args.live_api:
        parser.error(
            "no API request was sent. Add --live-api only after reviewing prompt privacy and provider billing"
        )

    if len(set(args.providers)) != len(args.providers):
        parser.error("provider IDs must be unique to prevent duplicate billing")
    if args.output.exists():
        parser.error("choose a fresh receipt path to avoid replacing an earlier run")
    prompt = args.prompt_file.read_text(encoding="utf-8")
    if not prompt.strip():
        parser.error("prompt file is empty")
    if args.cloudrouter:
        try:
            gateway = build_cloudrouter_gateway(
                args.providers,
                timeout_seconds=args.timeout_seconds,
                live_api=True,
            )
        except (CloudRouterConfigurationError, ValueError) as exc:
            parser.error(str(exc))
        receipts = []
        failures = 0
        for provider_id in args.providers:
            request_id = f"{args.request_prefix}-{provider_id}"
            model_id = gateway.model_ids[provider_id]
            try:
                receipt = gateway.complete(
                    provider_id,
                    prompt,
                    request_id=request_id,
                    max_output_tokens=args.max_output_tokens,
                )
            except (ValueError, ProviderAPIError) as exc:
                failures += 1
                receipt = ProviderResponseRecord(
                    request_id=request_id,
                    provider_id=provider_id,
                    model_id=model_id,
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
            receipts.append(receipt)
        write_jsonl(receipts, args.output)
        print(
            f"saved {len(receipts)} provider receipts, including {failures} failed attempts, to {args.output}"
        )
        return 2 if failures else 0
    specs = {spec.provider_id: spec for spec in DEFAULT_PROVIDER_SPECS}
    receipts = []
    failures = 0
    for provider_id in args.providers:
        spec = specs[provider_id]
        request_id = f"{args.request_prefix}-{provider_id}"
        model_id = os.environ.get(spec.model_env_var) or "not_configured"
        try:
            client = ProviderClient.from_environment(
                provider_id, timeout_seconds=args.timeout_seconds
            )
            receipt = client.complete(
                prompt,
                request_id=request_id,
                max_output_tokens=args.max_output_tokens,
            )
        except (ValueError, ProviderAPIError) as exc:
            failures += 1
            receipt = ProviderResponseRecord(
                request_id=request_id,
                provider_id=provider_id,
                model_id=model_id,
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
        receipts.append(receipt)
    write_jsonl(receipts, args.output)
    print(
        f"saved {len(receipts)} provider receipts, including {failures} failed attempts, to {args.output}"
    )
    return 2 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
