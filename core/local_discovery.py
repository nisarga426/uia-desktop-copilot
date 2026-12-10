"""Auto-discovery for local AI runtimes strictly bound to 127.0.0.1."""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx

from core.safety import get_safe_logger

_LOGGER = get_safe_logger("copilot.discovery")


@dataclass(frozen=True)
class LocalRuntimeSpec:
    """Endpoint specification for a local AI runtime."""

    name: str
    display_name: str
    port: int
    models_path: str
    api_style: str  # "ollama" | "openai"


@dataclass(frozen=True)
class LocalRuntime:
    """Discovered online local AI runtime and its available models."""

    name: str
    display_name: str
    base_url: str
    api_style: str
    models: list[str] = field(default_factory=list)


DEFAULT_LOCAL_RUNTIMES: tuple[LocalRuntimeSpec, ...] = (
    LocalRuntimeSpec("ollama", "Ollama", 11434, "/api/tags", "ollama"),
    LocalRuntimeSpec("lm_studio", "LM Studio", 1234, "/v1/models", "openai"),
    LocalRuntimeSpec("jan", "Jan", 1337, "/v1/models", "openai"),
    LocalRuntimeSpec("gpt4all", "GPT4All", 4891, "/v1/models", "openai"),
)


def validate_loopback_url(base_url: str) -> str:
    """Ensure a local AI endpoint is strictly bound to 127.0.0.1 or localhost."""
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in {"127.0.0.1", "localhost"}:
        raise ValueError(
            f"Local AI runtime URL must be loopback (127.0.0.1/localhost), got: {base_url}"
        )
    return base_url.rstrip("/")


def _extract_models(api_style: str, payload: dict[str, object]) -> list[str]:
    """Parse model IDs from Ollama (/api/tags) or OpenAI (/v1/models) JSON."""
    models: list[str] = []
    if api_style == "ollama":
        raw_list = payload.get("models", [])
        if isinstance(raw_list, list):
            for item in raw_list:
                if isinstance(item, dict) and item.get("name"):
                    models.append(str(item["name"]))
    else:
        raw_list = payload.get("data", [])
        if isinstance(raw_list, list):
            for item in raw_list:
                if isinstance(item, dict) and item.get("id"):
                    models.append(str(item["id"]))
    return models


def probe_local_runtime(
    spec: LocalRuntimeSpec,
    timeout_s: float = 0.6,
) -> LocalRuntime | None:
    """Probe a single 127.0.0.1 runtime and return LocalRuntime if reachable."""
    base_url = validate_loopback_url(f"http://127.0.0.1:{spec.port}")
    try:
        with httpx.Client(timeout=timeout_s) as client:
            resp = client.get(f"{base_url}{spec.models_path}")
            if resp.status_code != 200:
                return None
            data = resp.json()
            models = _extract_models(spec.api_style, data if isinstance(data, dict) else {})
            return LocalRuntime(
                name=spec.name,
                display_name=spec.display_name,
                base_url=base_url,
                api_style=spec.api_style,
                models=models,
            )
    except Exception:
        return None


def discover_local_runtimes(
    specs: tuple[LocalRuntimeSpec, ...] = DEFAULT_LOCAL_RUNTIMES,
    timeout_s: float = 0.6,
) -> list[LocalRuntime]:
    """Discover all running local AI runtimes on 127.0.0.1."""
    found: list[LocalRuntime] = []
    for spec in specs:
        rt = probe_local_runtime(spec, timeout_s=timeout_s)
        if rt is not None:
            found.append(rt)
    _LOGGER.info("Local AI discovery found %d runtime(s).", len(found))
    return found
