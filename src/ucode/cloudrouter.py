"""Explicit, opt-in CloudRouter support for OpenAI-compatible providers.

This module reads the two private configuration files only when a caller
explicitly builds a live CloudRouter gateway. The gateway accepts one fixed
CloudRouter origin and sends bearer credentials to its chat-completions route.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from typing import Mapping, Sequence
from urllib.parse import urlsplit

from .provider_clients import JsonTransport, ProviderAPIError, ProviderClient, _http_json_transport
from .provider_registry import ProviderResponseRecord, ProviderSpec


_CLOUDROUTER_HOST = "console.cloudrouter.online"
_CLOUDROUTER_BASE_URL_KEY = "CLOUDROUTER_BASE_URL"
_SLOT_BY_PROVIDER_ID = {
    "openai": "OPENAI",
    "anthropic": "ANTHROPIC",
    "google": "GOOGLE",
    "deepseek": "DEEPSEEK",
    "moonshot_kimi": "KIMI",
    "qwen": "QWEN",
}
_SLOTS = tuple(_SLOT_BY_PROVIDER_ID.values())
_LEGACY_KEY_NAME_BY_SLOT = {slot: f"UCODE_{slot}_MODEL" for slot in _SLOTS}
_NAMED_KEY_NAME_BY_SLOT = {
    slot: f"CLOUDROUTER_{slot}_API_KEY" for slot in _SLOTS
}
_MODEL_NAME_BY_SLOT = {
    slot: f"UCODE_{slot}_MODEL" for slot in _SLOTS
}
# Accepted only so an existing private config can be migrated in place. These
# retired GLM names are never used to prepare a request.
_RETIRED_GLM_CREDENTIAL_KEY = "UCODE_GML_MODEL"
_RETIRED_GLM_MODEL_KEY = "UCODE_GLM_MODEL"
_ALLOWED_CLOUDROUTER_KEYS = frozenset(
    {
        _CLOUDROUTER_BASE_URL_KEY,
        *_LEGACY_KEY_NAME_BY_SLOT.values(),
        *_NAMED_KEY_NAME_BY_SLOT.values(),
        _RETIRED_GLM_CREDENTIAL_KEY,
    }
)
_ALLOWED_MODEL_KEYS = frozenset(
    {*_MODEL_NAME_BY_SLOT.values(), _RETIRED_GLM_MODEL_KEY}
)
_CREDENTIAL_WORDS = re.compile(
    r"(?:api[_-]?key|secret|token|password|credential|bearer|private[_-]?key)",
    re.IGNORECASE,
)
_CREDENTIAL_PREFIXES = (
    "sk-",
    "sk_",
    "sk-ant-",
    "AIza",
    "gsk_",
    "xai-",
    "ya29.",
    "Bearer ",
    "-----BEGIN ",
)


class CloudRouterConfigurationError(ValueError):
    """A CloudRouter configuration failed closed without exposing secrets."""


def normalize_cloudrouter_base_url(value: str) -> str:
    """Return the fixed CloudRouter v1 base URL after strict validation."""

    if not isinstance(value, str):
        raise CloudRouterConfigurationError("CLOUDROUTER_BASE_URL must be text")
    candidate = value.strip().replace(r"\:", ":")
    try:
        parsed = urlsplit(candidate)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        raise CloudRouterConfigurationError("invalid CLOUDROUTER_BASE_URL") from None
    if (
        parsed.scheme.lower() != "https"
        or hostname is None
        or hostname.lower() != _CLOUDROUTER_HOST
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or any(character.isspace() for character in candidate)
    ):
        raise CloudRouterConfigurationError("CLOUDROUTER_BASE_URL must use the approved HTTPS origin")
    path = parsed.path.rstrip("/")
    if path not in {"", "/v1"}:
        raise CloudRouterConfigurationError("CLOUDROUTER_BASE_URL must be the approved origin or its /v1 path")
    return f"https://{_CLOUDROUTER_HOST}/v1"


def _read_key_value_file(path: Path, allowed_keys: frozenset[str], label: str) -> dict[str, str]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        raise CloudRouterConfigurationError(f"unable to read {label}") from None
    values: dict[str, str] = {}
    for line_number, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise CloudRouterConfigurationError(f"invalid entry in {label} at line {line_number}")
        key, raw_value = line.split("=", 1)
        key = key.strip()
        value = raw_value.strip()
        # Some templates have an empty global key. Never use global credentials.
        if key == "CLOUDROUTER_API_KEY" and not value and allowed_keys == _ALLOWED_CLOUDROUTER_KEYS:
            continue
        if key not in allowed_keys:
            raise CloudRouterConfigurationError(f"unsupported entry in {label} at line {line_number}")
        if key in values:
            raise CloudRouterConfigurationError(f"duplicate entry in {label} at line {line_number}")
        if not value or any(character in value for character in "\r\n"):
            raise CloudRouterConfigurationError(f"empty entry in {label} at line {line_number}")
        values[key] = value
    return values


def _gateway_specs() -> tuple[ProviderSpec, ...]:
    from . import provider_registry

    specs = getattr(provider_registry, "GATEWAY_PROVIDER_SPECS", None)
    if specs is None:
        raise CloudRouterConfigurationError("GATEWAY_PROVIDER_SPECS is unavailable")
    try:
        result = tuple(specs)
    except TypeError:
        raise CloudRouterConfigurationError("GATEWAY_PROVIDER_SPECS is invalid") from None
    if not result:
        raise CloudRouterConfigurationError("GATEWAY_PROVIDER_SPECS is empty")
    seen: set[str] = set()
    for spec in result:
        if not isinstance(spec, ProviderSpec):
            raise CloudRouterConfigurationError("GATEWAY_PROVIDER_SPECS contains an invalid provider")
        if spec.provider_id in seen or spec.provider_id not in _SLOT_BY_PROVIDER_ID:
            raise CloudRouterConfigurationError("GATEWAY_PROVIDER_SPECS contains an unsupported provider")
        if spec.api_style != "openai_compatible":
            raise CloudRouterConfigurationError("CloudRouter providers must use OpenAI-compatible requests")
        seen.add(spec.provider_id)
    return result


def gateway_provider_specs() -> tuple[ProviderSpec, ...]:
    """Expose the registry's gateway provider specifications for CLI validation."""

    return _gateway_specs()


def _looks_like_credential(model_id: str) -> bool:
    if _CREDENTIAL_WORDS.search(model_id):
        return True
    return any(model_id.startswith(prefix) for prefix in _CREDENTIAL_PREFIXES)


def _validate_model_id(model_key: str, model_id: str, credential_values: Sequence[str]) -> str:
    value = model_id.strip()
    if (
        not value
        or any(character.isspace() for character in value)
        or _looks_like_credential(value)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9./_:@+-]{0,127}", value)
        or any(secret in value for secret in credential_values)
    ):
        raise CloudRouterConfigurationError(f"invalid or credential-like model ID for {model_key}")
    return value


def _credential_for_slot(values: Mapping[str, str], slot: str) -> str:
    named_key = _NAMED_KEY_NAME_BY_SLOT[slot]
    legacy_key = _LEGACY_KEY_NAME_BY_SLOT[slot]
    if named_key in values and legacy_key in values:
        raise CloudRouterConfigurationError(f"ambiguous credentials for slot {slot}")
    if named_key in values:
        return values[named_key]
    if legacy_key in values:
        return values[legacy_key]
    raise CloudRouterConfigurationError(f"missing CloudRouter credential for slot {slot}")


@dataclass(frozen=True, repr=False)
class CloudRouterGateway:
    """Prepared CloudRouter clients whose credentials are excluded from repr."""

    clients: Mapping[str, ProviderClient] = field(repr=False)
    model_ids: Mapping[str, str]
    _blocked_secrets: tuple[str, ...] = field(repr=False)

    def __repr__(self) -> str:
        return f"CloudRouterGateway(provider_ids={tuple(self.clients)})"

    def complete(
        self,
        provider_id: str,
        prompt: str,
        *,
        request_id: str,
        max_output_tokens: int = 2048,
        temperature: float | None = None,
    ) -> ProviderResponseRecord:
        try:
            client = self.clients[provider_id]
        except KeyError:
            raise ValueError(f"unknown gateway provider_id: {provider_id}") from None
        if any(secret in prompt or secret in request_id for secret in self._blocked_secrets):
            raise ProviderAPIError("request contained credential material")
        try:
            receipt = client.complete(
                prompt,
                request_id=request_id,
                max_output_tokens=max_output_tokens,
                temperature=temperature,
            )
        except ProviderAPIError as exc:
            # Never persist untrusted error bodies or arbitrary usage metadata.
            category = str(exc)
            if not re.fullmatch(r"provider (returned HTTP [0-9]{3}|returned no usable text|redirect refused)", category):
                category = "provider request failed"
            raise ProviderAPIError(
                category, elapsed_seconds=exc.elapsed_seconds,
                input_tokens=exc.input_tokens, output_tokens=exc.output_tokens,
            ) from None
        except (ValueError, KeyError, IndexError, TypeError):
            raise ProviderAPIError("invalid provider response") from None
        try:
            serialized = json.dumps(receipt.to_json(), ensure_ascii=False)
        except (TypeError, ValueError):
            raise ProviderAPIError("provider response could not be safely recorded") from None
        if any(secret and secret in serialized for secret in self._blocked_secrets):
            raise ProviderAPIError("provider response contained credential material")
        return receipt


def build_cloudrouter_gateway(
    provider_ids: Sequence[str],
    *,
    private_api_dir: str | Path | None = None,
    transport: JsonTransport = _http_json_transport,
    timeout_seconds: float = 120.0,
    live_api: bool = False,
) -> CloudRouterGateway:
    """Read both private files and prepare every requested gateway client."""

    if not live_api:
        raise CloudRouterConfigurationError("--live-api is required before reading CloudRouter configuration")
    specs = _gateway_specs()
    requested = tuple(provider_ids)
    if not requested:
        raise CloudRouterConfigurationError("CloudRouter requires explicit providers")
    if len(set(requested)) != len(requested):
        raise CloudRouterConfigurationError("provider IDs must be unique")
    spec_by_id = {spec.provider_id: spec for spec in specs}
    for provider_id in requested:
        if provider_id not in spec_by_id:
            raise CloudRouterConfigurationError("unknown CloudRouter provider ID")

    private_dir = Path(private_api_dir) if private_api_dir is not None else Path(__file__).resolve().parents[2] / "Private-API"
    cloudrouter_values = _read_key_value_file(
        private_dir / "CloudRouter.txt",
        _ALLOWED_CLOUDROUTER_KEYS,
        "Private-API/CloudRouter.txt",
    )
    base_value = cloudrouter_values.get(_CLOUDROUTER_BASE_URL_KEY)
    if base_value is None:
        raise CloudRouterConfigurationError("missing CLOUDROUTER_BASE_URL")
    endpoint = normalize_cloudrouter_base_url(base_value)

    model_values = _read_key_value_file(
        private_dir / "Models.txt",
        _ALLOWED_MODEL_KEYS,
        "Private-API/Models.txt",
    )
    credential_values = tuple(
        value
        for key, value in cloudrouter_values.items()
        if key != _CLOUDROUTER_BASE_URL_KEY
    )
    clients: dict[str, ProviderClient] = {}
    model_ids: dict[str, str] = {}
    for provider_id in requested:
        spec = spec_by_id[provider_id]
        slot = _SLOT_BY_PROVIDER_ID[provider_id]
        model_key = _MODEL_NAME_BY_SLOT[slot]
        model_id = model_values.get(model_key)
        if model_id is None:
            raise CloudRouterConfigurationError(f"missing model ID for {model_key}")
        model_id = _validate_model_id(model_key, model_id, credential_values)
        api_key = _credential_for_slot(cloudrouter_values, slot)
        if not api_key or any(character.isspace() for character in api_key):
            raise CloudRouterConfigurationError(f"invalid CloudRouter credential for slot {slot}")
        model_ids[provider_id] = model_id
        clients[provider_id] = ProviderClient(
            spec,
            model_id,
            api_key,
            endpoint=endpoint,
            timeout_seconds=timeout_seconds,
            transport=transport,
        )
    return CloudRouterGateway(clients, model_ids, tuple(credential_values))


def cloudrouter_provider_ids() -> tuple[str, ...]:
    """Return the provider IDs currently exported for the gateway."""

    return tuple(spec.provider_id for spec in _gateway_specs())
