"""Small synchronous HTTPS clients for the six configured LLM providers.

No API request occurs at import time. Calls are opt-in through
``ProviderClient.complete``. Credentials are read from environment variables by
``from_environment`` and are never written to the response receipt.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import os
import time
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .provider_registry import (
    DEFAULT_PROVIDER_SPECS,
    ProviderResponseRecord,
    ProviderSpec,
    prompt_digest,
)


_DEFAULT_BASE_URL = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "google": "https://generativelanguage.googleapis.com/v1beta",
    "deepseek": "https://api.deepseek.com",
    "moonshot_kimi": "https://api.moonshot.ai/v1",
    "qwen": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
}


class ProviderAPIError(RuntimeError):
    """A provider request or response failed without exposing credential data."""

    def __init__(
        self,
        message: str,
        *,
        elapsed_seconds: float = 0.0,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        usage_metadata: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.elapsed_seconds = max(0.0, float(elapsed_seconds))
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.usage_metadata = dict(usage_metadata) if usage_metadata is not None else None


JsonTransport = Callable[[str, Mapping[str, str], Mapping[str, Any], float], Mapping[str, Any]]


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        raise ProviderAPIError("provider redirect refused")


def _http_json_transport(
    url: str,
    headers: Mapping[str, str],
    payload: Mapping[str, Any],
    timeout: float,
) -> Mapping[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(url, data=body, headers=dict(headers), method="POST")
    try:
        with build_opener(_NoRedirectHandler()).open(request, timeout=timeout) as response:
            decoded = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        # Provider bodies are intentionally omitted because they may echo prompts
        # or user code. A retry is also avoided because a timed-out request may
        # already have consumed billable inference.
        raise ProviderAPIError(f"provider returned HTTP {exc.code}") from None
    except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise ProviderAPIError(f"provider request failed ({type(exc).__name__})") from None
    if not isinstance(decoded, Mapping):
        raise ProviderAPIError("provider returned a non-object JSON response")
    return decoded


def _nonnegative_int(value: Any) -> int | None:
    if type(value) is int and value >= 0:
        return value
    return None


def _extract_openai_text(response: Mapping[str, Any]) -> tuple[str, str, int | None, int | None]:
    text = response.get("output_text")
    if not isinstance(text, str):
        pieces: list[str] = []
        for item in response.get("output", []):
            if not isinstance(item, Mapping):
                continue
            for content in item.get("content", []):
                if isinstance(content, Mapping) and content.get("type") in {"output_text", "text"}:
                    value = content.get("text")
                    if isinstance(value, str):
                        pieces.append(value)
        text = "".join(pieces)
    usage = response.get("usage", {})
    if not isinstance(usage, Mapping):
        usage = {}
    return (
        text,
        str(response.get("status") or "unknown"),
        _nonnegative_int(usage.get("input_tokens")),
        _nonnegative_int(usage.get("output_tokens")),
    )


def _extract_anthropic_text(response: Mapping[str, Any]) -> tuple[str, str, int | None, int | None]:
    pieces = []
    for item in response.get("content", []):
        if (
            isinstance(item, Mapping)
            and item.get("type") == "text"
            and isinstance(item.get("text"), str)
        ):
            pieces.append(item["text"])
    usage = response.get("usage", {})
    if not isinstance(usage, Mapping):
        usage = {}
    return (
        "".join(pieces),
        str(response.get("stop_reason") or "unknown"),
        _nonnegative_int(usage.get("input_tokens")),
        _nonnegative_int(usage.get("output_tokens")),
    )


def _extract_google_text(response: Mapping[str, Any]) -> tuple[str, str, int | None, int | None]:
    pieces: list[str] = []
    direct_text = response.get("output_text")
    for step in response.get("steps", []):
        if not isinstance(step, Mapping) or step.get("type") != "model_output":
            continue
        for block in step.get("content", []):
            if (
                isinstance(block, Mapping)
                and block.get("type") == "text"
                and isinstance(block.get("text"), str)
            ):
                pieces.append(block["text"])
    text = direct_text if isinstance(direct_text, str) else "".join(pieces)
    usage = response.get("usage", {})
    if not isinstance(usage, Mapping):
        usage = {}
    output = _nonnegative_int(usage.get("total_output_tokens"))
    thoughts = _nonnegative_int(usage.get("total_thought_tokens"))
    if output is not None and thoughts is not None:
        output += thoughts
    return (
        text,
        str(response.get("status") or "unknown"),
        _nonnegative_int(usage.get("total_input_tokens")),
        output,
    )


def _extract_chat_text(response: Mapping[str, Any]) -> tuple[str, str, int | None, int | None]:
    choices = response.get("choices", [])
    if not choices or not isinstance(choices[0], Mapping):
        return "", "unknown", None, None
    choice = choices[0]
    message = choice.get("message", {})
    text = message.get("content") if isinstance(message, Mapping) else None
    usage = response.get("usage", {})
    if not isinstance(usage, Mapping):
        usage = {}
    return (
        text if isinstance(text, str) else "",
        str(choice.get("finish_reason") or "unknown"),
        _nonnegative_int(usage.get("prompt_tokens")),
        _nonnegative_int(usage.get("completion_tokens")),
    )


@dataclass(frozen=True)
class ProviderClient:
    spec: ProviderSpec
    model_id: str
    api_key: str = field(repr=False)
    endpoint: str | None = None
    timeout_seconds: float = 120.0
    transport: JsonTransport = _http_json_transport

    def __post_init__(self) -> None:
        if not isinstance(self.spec, ProviderSpec):
            raise TypeError("spec must be a ProviderSpec")
        if not isinstance(self.model_id, str) or not self.model_id.strip():
            raise ValueError("model_id must be nonempty")
        if not isinstance(self.api_key, str) or not self.api_key.strip():
            raise ValueError("api_key must be nonempty")
        if type(self.timeout_seconds) not in (int, float) or self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if not callable(self.transport):
            raise ValueError("transport must be callable")
        if self.endpoint is not None and not self.endpoint.startswith("https://"):
            raise ValueError("endpoint overrides must use HTTPS")

    @classmethod
    def from_environment(
        cls,
        provider_id: str,
        *,
        environ: Mapping[str, str] | None = None,
        transport: JsonTransport = _http_json_transport,
        timeout_seconds: float = 120.0,
    ) -> "ProviderClient":
        env = os.environ if environ is None else environ
        specs = {spec.provider_id: spec for spec in DEFAULT_PROVIDER_SPECS}
        if provider_id not in specs:
            raise ValueError(f"unknown provider_id: {provider_id}")
        spec = specs[provider_id]
        model_id = env.get(spec.model_env_var, "")
        api_key = env.get(spec.api_key_env_var, "")
        endpoint = env.get(spec.endpoint_env_var) if spec.endpoint_env_var else None
        if not model_id:
            raise ValueError(f"missing environment variable {spec.model_env_var}")
        if not api_key:
            raise ValueError(f"missing environment variable {spec.api_key_env_var}")
        if provider_id in {"moonshot_kimi", "qwen"} and not endpoint:
            raise ValueError(
                f"regional endpoint must be explicitly set with {spec.endpoint_env_var}"
            )
        return cls(spec, model_id, api_key, endpoint, timeout_seconds, transport)

    def _url_and_headers(self) -> tuple[str, dict[str, str]]:
        base = (self.endpoint or _DEFAULT_BASE_URL[self.spec.provider_id]).rstrip("/")
        headers = {"Content-Type": "application/json"}
        style = self.spec.api_style
        if style == "openai_responses":
            headers["Authorization"] = f"Bearer {self.api_key}"
            return f"{base}/responses", headers
        if style == "anthropic_messages":
            headers["x-api-key"] = self.api_key
            headers["anthropic-version"] = "2023-06-01"
            return f"{base}/v1/messages", headers
        if style == "gemini_interactions":
            headers["x-goog-api-key"] = self.api_key
            return f"{base}/interactions", headers
        if style == "openai_compatible":
            headers["Authorization"] = f"Bearer {self.api_key}"
            return f"{base}/chat/completions", headers
        raise ValueError(f"unsupported api_style: {style}")

    def complete(
        self,
        prompt: str,
        *,
        request_id: str,
        max_output_tokens: int = 2048,
        temperature: float | None = None,
    ) -> ProviderResponseRecord:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("prompt must be nonempty")
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError("request_id must be nonempty")
        if type(max_output_tokens) is not int or max_output_tokens < 1:
            raise ValueError("max_output_tokens must be a positive integer")
        if temperature is not None and (
            self.spec.api_style != "openai_compatible"
            or type(temperature) not in (int, float)
            or not math.isfinite(temperature)
            or not 0 <= temperature <= 2
        ):
            raise ValueError("temperature must be finite in [0, 2] for an OpenAI-compatible endpoint")
        url, headers = self._url_and_headers()
        if self.spec.api_style == "openai_responses":
            payload = {
                "model": self.model_id,
                "input": prompt,
                "max_output_tokens": max_output_tokens,
            }
            extractor = _extract_openai_text
        elif self.spec.api_style == "anthropic_messages":
            payload = {
                "model": self.model_id,
                "max_tokens": max_output_tokens,
                "messages": [{"role": "user", "content": prompt}],
            }
            extractor = _extract_anthropic_text
        elif self.spec.api_style == "gemini_interactions":
            payload = {
                "model": self.model_id,
                "input": prompt,
                "store": False,
                "stream": False,
                "generation_config": {"max_output_tokens": max_output_tokens},
            }
            extractor = _extract_google_text
        else:
            payload = {
                "model": self.model_id,
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": max_output_tokens,
            }
            if temperature is not None:
                payload["temperature"] = float(temperature)
            extractor = _extract_chat_text

        started = time.monotonic()
        try:
            response = self.transport(url, headers, payload, float(self.timeout_seconds))
        except ProviderAPIError as exc:
            raise ProviderAPIError(
                str(exc),
                elapsed_seconds=time.monotonic() - started,
                input_tokens=exc.input_tokens,
                output_tokens=exc.output_tokens,
                usage_metadata=exc.usage_metadata,
            ) from None
        except Exception as exc:
            raise ProviderAPIError(
                f"provider transport failed ({type(exc).__name__})",
                elapsed_seconds=time.monotonic() - started,
            ) from None
        elapsed = time.monotonic() - started
        text, finish_reason, input_tokens, output_tokens = extractor(response)
        usage_payload = response.get("usage")
        if not isinstance(usage_payload, Mapping):
            usage_payload = response.get("usageMetadata")
        if not isinstance(text, str) or not text.strip():
            raise ProviderAPIError(
                "provider returned no usable text",
                elapsed_seconds=elapsed,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                usage_metadata=usage_payload if isinstance(usage_payload, Mapping) else None,
            )
        return ProviderResponseRecord(
            request_id=request_id,
            provider_id=self.spec.provider_id,
            model_id=self.model_id,
            reported_model=response.get("model"),
            prompt_sha256=prompt_digest(prompt),
            response_text=text,
            finish_reason=finish_reason,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            elapsed_seconds=elapsed,
            usage_metadata=(dict(usage_payload) if isinstance(usage_payload, Mapping) else None),
        )
