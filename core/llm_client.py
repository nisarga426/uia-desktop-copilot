"""Hybrid LLM Client enforcing 3-Tier Privacy Routing & Zero-Leak Fallback."""

from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx
import keyring
from dotenv import load_dotenv

from config.settings import DEFAULT_LLM_CONFIG, LLMConfig
from core.chatbot_bridge import ChatbotPrivacyError, discover_open_chatbots, query_chatbot
from core.local_discovery import (
    DEFAULT_LOCAL_RUNTIMES,
    LocalRuntime,
    discover_local_runtimes,
    validate_loopback_url,
)
from core.privacy_router import PrivacyTier, RoutingDecision
from core.safety import (
    GLOBAL_KILL_SWITCH,
    get_safe_logger,
    redact_for_cloud,
    wrap_untrusted_context,
)

_KEYRING_SERVICE = "windows-ai-copilot"
_LOGGER = get_safe_logger("copilot.llm")


class BlockedContextError(PermissionError):
    """Raised when attempting to send Tier 1 Blocked context to any LLM."""


class OllamaOfflineError(RuntimeError):
    """Raised when Tier 2 Private data requires Ollama, but Ollama is offline."""


class LLMClientError(RuntimeError):
    """Raised on provider HTTP, timeout, or configuration errors."""


class LLMTimeoutError(LLMClientError):
    """Raised when an LLM HTTP request times out after retries."""


@dataclass(frozen=True)
class LLMResponse:
    """Normalized response from either Local Ollama or Cloud LLM."""

    content: str
    backend: str  # "ollama" | "gemini" | "groq"
    model: str
    tier_used: PrivacyTier
    redacted_for_cloud: bool = False


def get_api_key(provider: str) -> str | None:
    """Retrieve API key from Windows Credential Manager first, then .env for dev."""
    load_dotenv(override=False)
    key_name = f"{provider.lower()}_api_key"
    try:
        secret = keyring.get_password(_KEYRING_SERVICE, key_name)
        if secret:
            return secret.strip()
    except Exception:
        pass

    env_var = f"{provider.upper()}_API_KEY"
    val = os.getenv(env_var, "").strip()
    if val and not val.startswith("your_"):
        return val
    return None


def validate_local_ollama_url(base_url: str) -> str:
    """Ensure Ollama base URL is strictly bound to localhost / 127.0.0.1."""
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in {"127.0.0.1", "localhost"}:
        raise LLMClientError(
            f"Ollama URL must be bound to localhost or 127.0.0.1, got: {base_url}"
        )
    return base_url.rstrip("/")


def is_ollama_running(base_url: str = DEFAULT_LLM_CONFIG.ollama_base_url) -> bool:
    """Check if local Ollama server is reachable on localhost."""
    clean_url = validate_local_ollama_url(base_url)
    try:
        with httpx.Client(timeout=1.5) as client:
            resp = client.get(f"{clean_url}/api/tags")
            return resp.status_code == 200
    except Exception:
        return False


class HybridLLMClient:
    """Routes LLM requests strictly through PrivacyTier rules."""

    def __init__(
        self,
        config: LLMConfig = DEFAULT_LLM_CONFIG,
        prefer_local_in_auto: bool = True,
    ) -> None:
        self.config = config
        self.prefer_local_in_auto = prefer_local_in_auto
        self.cloud_provider_override: str | None = None
        self.backend_selection: str = "auto"
        load_dotenv(override=False)

    def _build_timeout(self) -> httpx.Timeout:
        """Build explicit connect/read/write/pool timeouts."""
        return httpx.Timeout(
            connect=self.config.connect_timeout_seconds,
            read=self.config.read_timeout_seconds,
            write=self.config.write_timeout_seconds,
            pool=self.config.pool_timeout_seconds,
        )

    def _post_with_timeout_retry(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json_payload: dict[str, object],
        verify: bool = True,
        max_attempts: int = 2,
    ) -> httpx.Response:
        """POST JSON with configurable timeout retry and KillSwitch check."""
        timeout = self._build_timeout()
        last_exc: Exception | None = None
        for attempt in range(max_attempts):
            if GLOBAL_KILL_SWITCH.is_aborted():
                raise LLMClientError("Request aborted by user Stop / Kill Switch.")
            try:
                with httpx.Client(verify=verify, timeout=timeout) as client:
                    resp = client.post(url, headers=headers, json=json_payload)
                    resp.raise_for_status()
                    return resp
            except (httpx.ReadTimeout, httpx.ConnectTimeout) as exc:
                last_exc = exc
                if attempt + 1 < max_attempts:
                    _LOGGER.warning("HTTP timeout on %s; retrying once.", urlparse(url).netloc)
                    continue
                raise LLMTimeoutError(f"Request timed out ({type(exc).__name__})") from exc
        raise LLMTimeoutError(f"Request timed out ({type(last_exc).__name__})")

    def describe_target_backend(self, routing: RoutingDecision) -> str:
        """Return a human-readable label for the backend that will handle `routing`."""
        _, badge = self.resolve_effective_badge(routing)
        return badge

    def resolve_effective_badge(
        self,
        routing: RoutingDecision,
        manual_private: bool = False,
        cached_local_runtimes: list[LocalRuntime] | None = None,
    ) -> tuple[str, str]:
        """Return (css_tier_class, pill_text) reflecting actual resolved tier and backend."""
        if routing.tier == PrivacyTier.TIER_1_BLOCKED:
            return "tier-blocked", "⛔ Blocked"

        sel = (self.backend_selection or "auto").strip()
        if routing.tier == PrivacyTier.TIER_2_PRIVATE or manual_private:
            if sel.startswith("local:"):
                parts = sel.split(":", 2)
                model_name = parts[2] if len(parts) > 2 and parts[2] else (parts[1] if len(parts) > 1 else "local")
                return "tier-local", f"🔒 Local (Private: {model_name})"
            if cached_local_runtimes:
                rt = cached_local_runtimes[0]
                model = rt.models[0] if rt.models else self.config.ollama_model
                return "tier-local", f"🔒 Local (Private: {model})"
            return "tier-local", "🔒 Local (Private)"

        if sel.startswith("local:"):
            parts = sel.split(":", 2)
            rt_name = parts[1] if len(parts) > 1 else "local"
            model_name = parts[2] if len(parts) > 2 and parts[2] else ""
            suffix = f"{rt_name}: {model_name}" if model_name else rt_name
            return "tier-local", f"🔒 Local ({suffix})"

        if sel.startswith("chatbot:"):
            app_key = sel.split(":", 1)[1]
            return "tier-cloud", f"☁️ Cloud ({app_key})"

        if sel in {"gemini", "groq"} or self.cloud_provider_override:
            prov = self.cloud_provider_override or sel
            model = self.config.gemini_model if prov == "gemini" else self.config.groq_model
            return "tier-cloud", f"☁️ Cloud ({model})"

        # Auto mode on Tier 3: prefer local runtime when available, else Cloud
        if self.prefer_local_in_auto and cached_local_runtimes:
            rt = cached_local_runtimes[0]
            model = rt.models[0] if rt.models else self.config.ollama_model
            return "tier-local", f"🔒 Local (Auto: {rt.display_name}: {model})"

        if get_api_key("gemini") or get_api_key("groq"):
            prov = os.getenv("CLOUD_LLM_PROVIDER", self.config.cloud_provider).strip().lower()
            model = self.config.gemini_model if prov == "gemini" else self.config.groq_model
            return "tier-cloud", f"☁️ Cloud (Auto: {model})"

        if cached_local_runtimes:
            rt = cached_local_runtimes[0]
            model = rt.models[0] if rt.models else self.config.ollama_model
            return "tier-local", f"🔒 Local (Auto: {rt.display_name}: {model})"

        return "tier-cloud", "☁️ Cloud (Auto)"

    def _resolve_selected_local(self) -> tuple[LocalRuntime, str] | None:
        """Resolve an explicitly selected `local:<runtime>:<model>` backend."""
        sel = (self.backend_selection or "auto").strip()
        if not sel.startswith("local:"):
            return None
        parts = sel.split(":", 2)
        rt_name = parts[1] if len(parts) > 1 else ""
        model_override = parts[2] if len(parts) > 2 else ""
        for rt in discover_local_runtimes():
            if rt.name == rt_name:
                model = model_override or (rt.models[0] if rt.models else self.config.ollama_model)
                return rt, model
        return None

    def _find_any_online_local(self) -> tuple[LocalRuntime, str] | None:
        """Return Ollama if running, or any other online loopback runtime."""
        if is_ollama_running(self.config.ollama_base_url):
            rt = LocalRuntime(
                name="ollama",
                display_name="Ollama",
                base_url=validate_local_ollama_url(self.config.ollama_base_url),
                api_style="ollama",
                models=[os.getenv("OLLAMA_MODEL", self.config.ollama_model)],
            )
            return rt, os.getenv("OLLAMA_MODEL", self.config.ollama_model)

        for rt in discover_local_runtimes():
            model = rt.models[0] if rt.models else self.config.ollama_model
            return rt, model
        return None

    def generate(
        self,
        routing: RoutingDecision,
        system_prompt: str,
        user_prompt: str,
        untrusted_context: str = "",
        explicit_redacted_cloud_approval: bool = False,
        json_mode: bool = False,
    ) -> LLMResponse:
        """Execute an LLM request respecting Tier 1/2/3 privacy boundaries."""
        if routing.tier == PrivacyTier.TIER_1_BLOCKED or not routing.allow_read:
            _LOGGER.warning("Blocked LLM request for Tier 1 context.")
            raise BlockedContextError("Tier 1 Blocked content cannot be sent to any LLM.")

        sel = (self.backend_selection or "auto").strip()

        if routing.tier == PrivacyTier.TIER_2_PRIVATE:
            if sel.startswith("chatbot:"):
                raise ChatbotPrivacyError(
                    "Desktop cloud chatbots cannot be used for Tier 2 Private data."
                )

            explicit_local = self._resolve_selected_local()
            if explicit_local is not None:
                rt, model = explicit_local
                wrapped = wrap_untrusted_context(untrusted_context) if untrusted_context else ""
                full_user = f"{user_prompt}\n\n{wrapped}".strip()
                return self._call_local_runtime(rt, model, system_prompt, full_user, json_mode)

            any_local = self._find_any_online_local()
            if any_local is not None:
                rt, model = any_local
                wrapped = wrap_untrusted_context(untrusted_context) if untrusted_context else ""
                full_user = f"{user_prompt}\n\n{wrapped}".strip()
                return self._call_local_runtime(rt, model, system_prompt, full_user, json_mode)

            if not explicit_redacted_cloud_approval:
                _LOGGER.info("Tier 2 request paused: local AI offline and no cloud approval.")
                raise OllamaOfflineError(
                    "Private data detected, but local Ollama model is offline. "
                    "Start Ollama, or explicitly approve sending redacted text to the cloud."
                )

            # User explicitly approved sending redacted text to cloud
            safe_ctx = redact_for_cloud(untrusted_context) if untrusted_context else ""
            safe_user = redact_for_cloud(user_prompt)
            wrapped = wrap_untrusted_context(safe_ctx) if safe_ctx else ""
            full_user = f"{safe_user}\n\n{wrapped}".strip()
            return self._call_cloud(
                system_prompt,
                full_user,
                tier=PrivacyTier.TIER_2_PRIVATE,
                redacted=True,
                json_mode=json_mode,
            )

        # Tier 3 General: support explicit local, desktop chatbot, cloud API, or zero-key auto
        if sel.startswith("local:"):
            explicit_local = self._resolve_selected_local()
            if explicit_local is None:
                raise LLMClientError(f"Selected local runtime is offline: {sel}")
            rt, model = explicit_local
            wrapped = wrap_untrusted_context(untrusted_context) if untrusted_context else ""
            full_user = f"{user_prompt}\n\n{wrapped}".strip()
            return self._call_local_runtime(rt, model, system_prompt, full_user, json_mode)

        if sel.startswith("chatbot:"):
            app_key = sel.split(":", 1)[1]
            return self._call_desktop_chatbot(
                app_key, routing, system_prompt, user_prompt, untrusted_context
            )

        # Auto or explicit Cloud API ("gemini" / "groq")
        has_cloud_key = bool(get_api_key("gemini") or get_api_key("groq"))
        if sel in {"gemini", "groq"} or self.cloud_provider_override:
            safe_ctx = redact_for_cloud(untrusted_context) if untrusted_context else ""
            safe_user = redact_for_cloud(user_prompt)
            wrapped = wrap_untrusted_context(safe_ctx) if safe_ctx else ""
            full_user = f"{safe_user}\n\n{wrapped}".strip()
            return self._call_cloud(
                system_prompt,
                full_user,
                tier=PrivacyTier.TIER_3_GENERAL,
                redacted=True,
                json_mode=json_mode,
            )

        errors: list[str] = []

        # Local-first Auto on Tier 3: run discovered local AI before Cloud to prevent stalls
        if self.prefer_local_in_auto and not GLOBAL_KILL_SWITCH.is_aborted():
            any_local = self._find_any_online_local()
            if any_local is not None:
                rt, model = any_local
                _LOGGER.info("Auto selected backend (local-first): %s (%s)", rt.display_name, model)
                try:
                    wrapped = wrap_untrusted_context(untrusted_context) if untrusted_context else ""
                    full_user = f"{user_prompt}\n\n{wrapped}".strip()
                    resp = self._call_local_runtime(rt, model, system_prompt, full_user, json_mode)
                    return LLMResponse(
                        content=resp.content,
                        backend=resp.backend,
                        model=resp.model,
                        tier_used=PrivacyTier.TIER_3_GENERAL,
                        redacted_for_cloud=False,
                    )
                except LLMClientError as exc:
                    if GLOBAL_KILL_SWITCH.is_aborted():
                        raise
                    errors.append(f"{rt.display_name}: {exc}")
                    _LOGGER.warning("Auto Local backend failed (%s); falling back.", exc)

        if has_cloud_key and not GLOBAL_KILL_SWITCH.is_aborted():
            prov = os.getenv("CLOUD_LLM_PROVIDER", self.config.cloud_provider).strip().lower()
            _LOGGER.info("Auto selected backend: Cloud (%s)", prov)
            try:
                safe_ctx = redact_for_cloud(untrusted_context) if untrusted_context else ""
                safe_user = redact_for_cloud(user_prompt)
                wrapped = wrap_untrusted_context(safe_ctx) if safe_ctx else ""
                full_user = f"{safe_user}\n\n{wrapped}".strip()
                return self._call_cloud(
                    system_prompt,
                    full_user,
                    tier=PrivacyTier.TIER_3_GENERAL,
                    redacted=True,
                    json_mode=json_mode,
                )
            except LLMClientError as exc:
                if GLOBAL_KILL_SWITCH.is_aborted():
                    raise
                errors.append(f"Cloud: {exc}")
                _LOGGER.warning("Auto Cloud backend failed (%s); checking Local/Chatbot.", exc)

        # Fallback if prefer_local_in_auto was False or local wasn't tried yet
        if not self.prefer_local_in_auto and not GLOBAL_KILL_SWITCH.is_aborted():
            any_local = self._find_any_online_local()
            if any_local is not None:
                rt, model = any_local
                _LOGGER.info("Auto fallback selected backend: %s (%s)", rt.display_name, model)
                try:
                    wrapped = wrap_untrusted_context(untrusted_context) if untrusted_context else ""
                    full_user = f"{user_prompt}\n\n{wrapped}".strip()
                    return self._call_local_runtime(rt, model, system_prompt, full_user, json_mode)
                except LLMClientError as exc:
                    if GLOBAL_KILL_SWITCH.is_aborted():
                        raise
                    errors.append(f"{rt.display_name}: {exc}")
                    _LOGGER.warning("Auto Local backend failed (%s); checking Chatbot.", exc)

        if not GLOBAL_KILL_SWITCH.is_aborted():
            chatbots = discover_open_chatbots()
            if chatbots:
                _LOGGER.info("Auto selected backend: Chatbot Bridge (%s)", chatbots[0].display_name)
                return self._call_desktop_chatbot(
                    chatbots[0].key, routing, system_prompt, user_prompt, untrusted_context
                )

        if errors:
            raise LLMClientError(" ; ".join(errors))
        raise LLMClientError(
            "No Cloud API key, local AI runtime (Ollama/LM Studio/Jan/GPT4All), "
            "or open desktop chatbot found."
        )

    def _call_local_runtime(
        self,
        runtime: LocalRuntime,
        model: str,
        system_prompt: str,
        user_content: str,
        json_mode: bool,
    ) -> LLMResponse:
        if runtime.api_style == "ollama":
            return self._call_ollama(
                system_prompt, user_content, json_mode=json_mode, model_override=model
            )
        return self._call_local_openai(runtime, model, system_prompt, user_content, json_mode)

    def _call_local_openai(
        self,
        runtime: LocalRuntime,
        model: str,
        system_prompt: str,
        user_content: str,
        json_mode: bool,
    ) -> LLMResponse:
        base = validate_loopback_url(runtime.base_url)
        payload: dict[str, object] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "temperature": 0.2,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        try:
            resp = self._post_with_timeout_retry(
                f"{base}/v1/chat/completions",
                json_payload=payload,
                verify=True,
            )
            data = resp.json()
            text = data["choices"][0]["message"]["content"]
            return LLMResponse(
                content=text,
                backend=runtime.name,
                model=model,
                tier_used=PrivacyTier.TIER_2_PRIVATE,
                redacted_for_cloud=False,
            )
        except Exception as exc:
            raise LLMClientError(f"{runtime.display_name} request failed: {exc}") from exc

    def _call_desktop_chatbot(
        self,
        app_key: str,
        routing: RoutingDecision,
        system_prompt: str,
        user_prompt: str,
        untrusted_context: str,
    ) -> LLMResponse:
        combined_prompt = f"{system_prompt}\n\nRequest: {user_prompt}".strip()
        answer = query_chatbot(
            app_name=app_key,
            prompt=combined_prompt,
            routing=routing,
            untrusted_context=untrusted_context,
            kill_switch=GLOBAL_KILL_SWITCH,
            timeout_s=self.config.read_timeout_seconds,
        )
        return LLMResponse(
            content=answer,
            backend=f"chatbot:{app_key}",
            model=app_key,
            tier_used=routing.tier,
            redacted_for_cloud=True,
        )

    def _call_ollama(
        self,
        system_prompt: str,
        user_content: str,
        json_mode: bool,
        model_override: str | None = None,
    ) -> LLMResponse:
        base = validate_local_ollama_url(self.config.ollama_base_url)
        model = model_override or os.getenv("OLLAMA_MODEL", self.config.ollama_model)
        payload: dict[str, object] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "stream": False,
        }
        if json_mode:
            payload["format"] = "json"

        try:
            resp = self._post_with_timeout_retry(
                f"{base}/api/chat",
                json_payload=payload,
                verify=True,
            )
            data = resp.json()
            text = data["message"]["content"]
            return LLMResponse(
                content=text,
                backend="ollama",
                model=model,
                tier_used=PrivacyTier.TIER_2_PRIVATE,
                redacted_for_cloud=False,
            )
        except Exception as exc:
            raise LLMClientError(f"Ollama request failed: {exc}") from exc

    def _call_cloud(
        self,
        system_prompt: str,
        user_content: str,
        tier: PrivacyTier,
        redacted: bool,
        json_mode: bool,
    ) -> LLMResponse:
        provider = (
            self.cloud_provider_override
            or os.getenv("CLOUD_LLM_PROVIDER", self.config.cloud_provider)
        ).strip().lower()
        if provider == "groq":
            return self._call_groq(system_prompt, user_content, tier, redacted, json_mode)

        try:
            return self._call_gemini(system_prompt, user_content, tier, redacted, json_mode)
        except LLMTimeoutError:
            if get_api_key("groq"):
                _LOGGER.info("Gemini timed out; falling back automatically to Groq.")
                return self._call_groq(system_prompt, user_content, tier, redacted, json_mode)
            raise

    def _call_gemini(
        self,
        system_prompt: str,
        user_content: str,
        tier: PrivacyTier,
        redacted: bool,
        json_mode: bool,
    ) -> LLMResponse:
        api_key = get_api_key("gemini")
        if not api_key:
            raise LLMClientError("Missing Gemini API key in keyring or environment.")

        model = os.getenv("GEMINI_MODEL", self.config.gemini_model)
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        gen_cfg: dict[str, object] = {"temperature": 0.2}
        if "2.5" in model:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"

        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_content}]}],
            "generationConfig": gen_cfg,
        }
        try:
            resp = self._post_with_timeout_retry(
                url,
                headers={"x-goog-api-key": api_key},
                json_payload=payload,
                verify=True,
            )
            data = resp.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            return LLMResponse(
                content=text,
                backend="gemini",
                model=model,
                tier_used=tier,
                redacted_for_cloud=redacted,
            )
        except LLMTimeoutError:
            raise
        except Exception as exc:
            raise LLMClientError(f"Gemini request failed: {type(exc).__name__}") from exc

    def _call_groq(
        self,
        system_prompt: str,
        user_content: str,
        tier: PrivacyTier,
        redacted: bool,
        json_mode: bool,
    ) -> LLMResponse:
        api_key = get_api_key("groq")
        if not api_key:
            raise LLMClientError("Missing Groq API key in keyring or environment.")

        model = os.getenv("GROQ_MODEL", self.config.groq_model)
        url = "https://api.groq.com/openai/v1/chat/completions"
        payload: dict[str, object] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "temperature": 0.2,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        try:
            resp = self._post_with_timeout_retry(
                url,
                headers={"Authorization": f"Bearer {api_key}"},
                json_payload=payload,
                verify=True,
            )
            data = resp.json()
            text = data["choices"][0]["message"]["content"]
            return LLMResponse(
                content=text,
                backend="groq",
                model=model,
                tier_used=tier,
                redacted_for_cloud=redacted,
            )
        except LLMTimeoutError:
            raise
        except Exception as exc:
            raise LLMClientError(f"Groq request failed: {type(exc).__name__}") from exc
