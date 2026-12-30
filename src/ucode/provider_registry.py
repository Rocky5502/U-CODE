"""Provider-neutral model records and offline replay support.

The registry describes providers without making network calls. Live inference
must be added behind a reviewed adapter and must write immutable response
records before those records enter calibration or evaluation.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from math import isfinite
import json
from pathlib import Path
from typing import Any, Iterable, Mapping


@dataclass(frozen=True)
class ProviderSpec:
    provider_id: str
    api_style: str
    model_env_var: str
    api_key_env_var: str
    endpoint_env_var: str | None = None
    supports_logprobs: bool = False

    def __post_init__(self) -> None:
        for field in ("provider_id", "api_style", "model_env_var", "api_key_env_var"):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field} must be nonempty")
        if self.endpoint_env_var is not None and not self.endpoint_env_var.strip():
            raise ValueError("endpoint_env_var must be nonempty or None")


DEFAULT_PROVIDER_SPECS: tuple[ProviderSpec, ...] = (
    ProviderSpec("openai", "openai_responses", "UCODE_OPENAI_MODEL", "OPENAI_API_KEY"),
    ProviderSpec("anthropic", "anthropic_messages", "UCODE_ANTHROPIC_MODEL", "ANTHROPIC_API_KEY"),
    ProviderSpec("google", "gemini_interactions", "UCODE_GOOGLE_MODEL", "GOOGLE_API_KEY"),
    ProviderSpec(
        "deepseek",
        "openai_compatible",
        "UCODE_DEEPSEEK_MODEL",
        "DEEPSEEK_API_KEY",
        "UCODE_DEEPSEEK_BASE_URL",
    ),
    ProviderSpec(
        "moonshot_kimi",
        "openai_compatible",
        "UCODE_KIMI_MODEL",
        "MOONSHOT_API_KEY",
        "UCODE_KIMI_BASE_URL",
    ),
    ProviderSpec(
        "qwen", "openai_compatible", "UCODE_QWEN_MODEL", "DASHSCOPE_API_KEY", "UCODE_QWEN_BASE_URL"
    ),
)


# CloudRouter presents one OpenAI-compatible chat-completions endpoint for the
# six explicitly selected provider slots. This registry is separate from the
# native-provider adapters above so using the gateway never silently changes a
# native endpoint or replaces the historical default roster.
GATEWAY_PROVIDER_SPECS: tuple[ProviderSpec, ...] = (
    ProviderSpec("openai", "openai_compatible", "UCODE_OPENAI_MODEL", "CLOUDROUTER_OPENAI_API_KEY"),
    ProviderSpec("anthropic", "openai_compatible", "UCODE_ANTHROPIC_MODEL", "CLOUDROUTER_ANTHROPIC_API_KEY"),
    ProviderSpec("google", "openai_compatible", "UCODE_GOOGLE_MODEL", "CLOUDROUTER_GOOGLE_API_KEY"),
    ProviderSpec("deepseek", "openai_compatible", "UCODE_DEEPSEEK_MODEL", "CLOUDROUTER_DEEPSEEK_API_KEY"),
    ProviderSpec("moonshot_kimi", "openai_compatible", "UCODE_KIMI_MODEL", "CLOUDROUTER_KIMI_API_KEY"),
    ProviderSpec("qwen", "openai_compatible", "UCODE_QWEN_MODEL", "CLOUDROUTER_QWEN_API_KEY"),
)


# Keep the retired route recognizable for validation and replay of the
# historical pilot. New CloudRouter panels use the active six-slot roster.
LEGACY_REPLAY_PROVIDER_IDS = frozenset({"glm"})
REGISTERED_PROVIDER_IDS = frozenset(
    spec.provider_id for spec in DEFAULT_PROVIDER_SPECS + GATEWAY_PROVIDER_SPECS
) | LEGACY_REPLAY_PROVIDER_IDS


@dataclass(frozen=True)
class ProviderResponseRecord:
    """Serializable response receipt with no secret material."""

    request_id: str
    provider_id: str
    model_id: str
    prompt_sha256: str
    response_text: str
    finish_reason: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    response_sha256: str | None = None
    logprob_available: bool = False
    elapsed_seconds: float = 0.0
    status: str = "completed"
    error_category: str | None = None
    usage_metadata: Mapping[str, Any] | None = None
    reported_model: str | None = None

    def __post_init__(self) -> None:
        for field in ("request_id", "provider_id", "model_id", "prompt_sha256", "finish_reason"):
            if not isinstance(getattr(self, field), str) or not getattr(self, field):
                raise ValueError(f"{field} must be nonempty")
        if self.reported_model is not None and not isinstance(self.reported_model, str):
            raise ValueError("reported_model must be text or None")
        if not isinstance(self.response_text, str):
            raise ValueError("response_text must be a string")
        if len(self.prompt_sha256) != 64 or any(
            c not in "0123456789abcdef" for c in self.prompt_sha256
        ):
            raise ValueError("prompt_sha256 must be a lowercase SHA-256 digest")
        if self.input_tokens is not None and (
            type(self.input_tokens) is not int or self.input_tokens < 0
        ):
            raise ValueError("input_tokens must be a nonnegative integer or None")
        if self.output_tokens is not None and (
            type(self.output_tokens) is not int or self.output_tokens < 0
        ):
            raise ValueError("output_tokens must be a nonnegative integer or None")
        if (
            type(self.elapsed_seconds) not in (int, float)
            or not isfinite(float(self.elapsed_seconds))
            or self.elapsed_seconds < 0
        ):
            raise ValueError("elapsed_seconds must be finite and nonnegative")
        if not isinstance(self.status, str) or self.status not in {"completed", "failed"}:
            raise ValueError("status must be completed or failed")
        if not isinstance(self.logprob_available, bool):
            raise ValueError("logprob_available must be bool")
        if self.usage_metadata is not None:
            if not isinstance(self.usage_metadata, Mapping):
                raise ValueError("usage_metadata must be an object or None")
            try:
                json.dumps(dict(self.usage_metadata))
            except (TypeError, ValueError) as exc:
                raise ValueError("usage_metadata must be JSON-serializable") from exc
        if self.status == "completed":
            if not self.response_text:
                raise ValueError("completed response_text must be nonempty")
            if self.error_category is not None:
                raise ValueError("completed receipt cannot contain error_category")
            expected = sha256(self.response_text.encode("utf-8")).hexdigest()
            if self.response_sha256 is not None and self.response_sha256 != expected:
                raise ValueError("response_sha256 does not match response_text")
            object.__setattr__(self, "response_sha256", expected)
        else:
            if self.response_text or self.response_sha256:
                raise ValueError("failed receipt cannot retain response text or digest")
            if not isinstance(self.error_category, str) or not self.error_category.strip():
                raise ValueError("failed receipt needs a nonempty error_category")

    def to_json(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "provider_id": self.provider_id,
            "model_id": self.model_id,
            "reported_model": self.reported_model,
            "prompt_sha256": self.prompt_sha256,
            "response_text": self.response_text,
            "finish_reason": self.finish_reason,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "response_sha256": self.response_sha256,
            "logprob_available": self.logprob_available,
            "elapsed_seconds": self.elapsed_seconds,
            "status": self.status,
            "error_category": self.error_category,
            "usage_metadata": dict(self.usage_metadata)
            if self.usage_metadata is not None
            else None,
        }


def prompt_digest(prompt: str) -> str:
    if not isinstance(prompt, str) or not prompt:
        raise ValueError("prompt must be nonempty")
    return sha256(prompt.encode("utf-8")).hexdigest()


def write_jsonl(records: Iterable[ProviderResponseRecord], path: str | Path) -> None:
    """Write response receipts in deterministic key order."""
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record.to_json(), sort_keys=True) + "\n")


def read_jsonl(path: str | Path) -> tuple[ProviderResponseRecord, ...]:
    """Read offline response receipts and reject malformed rows."""
    rows: list[ProviderResponseRecord] = []
    with Path(path).open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
                rows.append(ProviderResponseRecord(**payload))
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                raise ValueError(f"invalid provider receipt at line {line_number}") from exc
    return tuple(rows)
