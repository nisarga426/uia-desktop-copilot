"""Unit tests for HybridLLMClient (Zero-Leak Fallback) and Summarizer."""

from __future__ import annotations

import httpx
import pytest

import core.llm_client as llm_mod
from core.doc_extractor import DocumentContent
from core.llm_client import (
    BlockedContextError,
    HybridLLMClient,
    LLMClientError,
    LLMResponse,
    LLMTimeoutError,
    OllamaOfflineError,
    validate_local_ollama_url,
)
from core.privacy_router import PrivacyTier, RoutingDecision
from core.summarizer import summarize_document


def test_validate_local_ollama_url_rejects_remote_hosts() -> None:
    assert validate_local_ollama_url("http://127.0.0.1:11434/") == "http://127.0.0.1:11434"
    assert validate_local_ollama_url("http://localhost:11434") == "http://localhost:11434"
    with pytest.raises(LLMClientError):
        validate_local_ollama_url("https://remote-server.example.com:11434")


def test_tier1_blocked_never_calls_llm() -> None:
    client = HybridLLMClient()
    routing = RoutingDecision(tier=PrivacyTier.TIER_1_BLOCKED, allow_read=False, allow_cloud=False)
    with pytest.raises(BlockedContextError):
        client.generate(routing, "sys", "summarize", untrusted_context="secret vault")


def test_tier2_zero_leak_fallback_when_ollama_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm_mod, "is_ollama_running", lambda _url="": False)
    cloud_called = False

    def fake_cloud(*_args, **_kwargs) -> LLMResponse:
        nonlocal cloud_called
        cloud_called = True
        return LLMResponse(content="cloud", backend="gemini", model="m", tier_used=PrivacyTier.TIER_2_PRIVATE)

    client = HybridLLMClient()
    monkeypatch.setattr(client, "_call_cloud", fake_cloud)

    routing = RoutingDecision(tier=PrivacyTier.TIER_2_PRIVATE, allow_read=True, allow_cloud=False)
    with pytest.raises(OllamaOfflineError, match="local Ollama model is offline"):
        client.generate(routing, "sys", "summarize", untrusted_context="My email is a@b.com")

    assert cloud_called is False


def test_tier2_explicit_cloud_approval_redacts_pii(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm_mod, "is_ollama_running", lambda _url="": False)
    captured_payloads: list[str] = []

    def fake_cloud(_sys: str, user_content: str, tier: PrivacyTier, redacted: bool, json_mode: bool) -> LLMResponse:
        captured_payloads.append(user_content)
        return LLMResponse(
            content="Summary ok",
            backend="gemini",
            model="gemini-3.5-flash",
            tier_used=tier,
            redacted_for_cloud=redacted,
        )

    client = HybridLLMClient()
    monkeypatch.setattr(client, "_call_cloud", fake_cloud)

    routing = RoutingDecision(tier=PrivacyTier.TIER_2_PRIVATE, allow_read=True, allow_cloud=False)
    resp = client.generate(
        routing,
        "sys",
        "Summarize this",
        untrusted_context="Contact alice@company.com",
        explicit_redacted_cloud_approval=True,
    )
    assert resp.redacted_for_cloud is True
    assert "alice@company.com" not in captured_payloads[0]
    assert "[REDACTED_EMAIL]" in captured_payloads[0]


def test_summarizer_7_step_and_chunking(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    class FakeClient(HybridLLMClient):
        def generate(self, routing, system_prompt, user_prompt, untrusted_context="", **_kwargs) -> LLMResponse:
            calls.append(user_prompt)
            return LLMResponse(
                content="1. Title & Core Problem\nTest\n2. Motivation & Gap\nTest",
                backend="ollama",
                model="llama3.2",
                tier_used=routing.tier,
            )

    doc = DocumentContent(source_type="pdf_file", text="A" * 1200, page_count=2)
    routing = RoutingDecision(tier=PrivacyTier.TIER_2_PRIVATE, allow_read=True, allow_cloud=False)
    res = summarize_document(
        doc,
        routing,
        preset="research_7_step",
        client=FakeClient(),
        chunk_size=1000,
    )
    assert res.preset_used == "research_7_step"
    assert res.chunks_processed == 2
    assert len(calls) == 3  # 2 chunk map calls + 1 reduce synthesis call
    assert "1. Title & Core Problem" in res.markdown


def test_gemini_thinking_budget_zero_and_timeout_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm_mod, "get_api_key", lambda p: "fake-key" if p == "gemini" else None)
    captured_payloads: list[dict[str, object]] = []
    attempts = 0

    class FakeResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {"candidates": [{"content": {"parts": [{"text": "Fast reply"}]}}]}

    class FakeHttpxClient:
        def __init__(self, **_kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def post(self, _url: str, headers=None, json=None):
            nonlocal attempts
            attempts += 1
            captured_payloads.append(json)
            if attempts == 1:
                raise httpx.ReadTimeout("simulated read timeout")
            return FakeResp()

    monkeypatch.setattr(httpx, "Client", FakeHttpxClient)

    client = HybridLLMClient()
    monkeypatch.setattr(client, "_find_any_online_local", lambda: None)
    routing = RoutingDecision(tier=PrivacyTier.TIER_3_GENERAL, allow_read=True, allow_cloud=True)
    resp = client.generate(routing, "sys", "Summarize this")
    assert attempts == 2
    assert resp.content == "Fast reply"
    gen_cfg = captured_payloads[0]["generationConfig"]
    assert gen_cfg["thinkingConfig"] == {"thinkingBudget": 0}  # type: ignore[index]


def test_cloud_auto_fallback_to_groq_on_gemini_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm_mod, "get_api_key", lambda p: "fake-key" if p in {"gemini", "groq"} else None)
    client = HybridLLMClient()
    monkeypatch.setattr(client, "_find_any_online_local", lambda: None)

    def timeout_gemini(*_args, **_kwargs) -> LLMResponse:
        raise LLMTimeoutError("Request timed out (ReadTimeout)")

    def ok_groq(_sys: str, _user: str, tier: PrivacyTier, redacted: bool, _json: bool) -> LLMResponse:
        return LLMResponse(
            content="Groq fallback reply",
            backend="groq",
            model="llama-3.3-70b-versatile",
            tier_used=tier,
            redacted_for_cloud=redacted,
        )

    monkeypatch.setattr(client, "_call_gemini", timeout_gemini)
    monkeypatch.setattr(client, "_call_groq", ok_groq)

    routing = RoutingDecision(tier=PrivacyTier.TIER_3_GENERAL, allow_read=True, allow_cloud=True)
    resp = client.generate(routing, "sys", "Hello")
    assert resp.backend == "groq"
    assert resp.content == "Groq fallback reply"


def test_auto_mode_falls_through_from_cloud_error_to_local_ai(monkeypatch: pytest.MonkeyPatch) -> None:
    from core.local_discovery import LocalRuntime

    monkeypatch.setattr(llm_mod, "get_api_key", lambda p: "fake-key" if p == "gemini" else None)
    client = HybridLLMClient(prefer_local_in_auto=False)
    monkeypatch.setattr(client, "_call_cloud", lambda *_a, **_k: (_ for _ in ()).throw(LLMTimeoutError("timeout")))
    monkeypatch.setattr(
        client,
        "_find_any_online_local",
        lambda: (LocalRuntime("ollama", "Ollama", "http://127.0.0.1:11434", "ollama", ["llama3.2"]), "llama3.2"),
    )
    monkeypatch.setattr(
        client,
        "_call_local_runtime",
        lambda rt, model, *_a, **_k: LLMResponse(
            content="Local fallthrough reply",
            backend=rt.name,
            model=model,
            tier_used=PrivacyTier.TIER_3_GENERAL,
        ),
    )

    routing = RoutingDecision(tier=PrivacyTier.TIER_3_GENERAL, allow_read=True, allow_cloud=True)
    assert "Auto" in client.describe_target_backend(routing)
    resp = client.generate(routing, "sys", "Hello")
    assert resp.backend == "ollama"
    assert resp.content == "Local fallthrough reply"


def test_auto_mode_prefers_local_first_without_calling_cloud(monkeypatch: pytest.MonkeyPatch) -> None:
    from core.local_discovery import LocalRuntime

    monkeypatch.setattr(llm_mod, "get_api_key", lambda p: "fake-key" if p == "gemini" else None)
    client = HybridLLMClient(prefer_local_in_auto=True)
    monkeypatch.setattr(
        client,
        "_call_cloud",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("Cloud should not be called when local is online")),
    )
    monkeypatch.setattr(
        client,
        "_find_any_online_local",
        lambda: (LocalRuntime("ollama", "Ollama", "http://127.0.0.1:11434", "ollama", ["llama3.2"]), "llama3.2"),
    )
    monkeypatch.setattr(
        client,
        "_call_local_runtime",
        lambda rt, model, *_a, **_k: LLMResponse(
            content="Local-first reply",
            backend=rt.name,
            model=model,
            tier_used=PrivacyTier.TIER_3_GENERAL,
        ),
    )

    routing = RoutingDecision(tier=PrivacyTier.TIER_3_GENERAL, allow_read=True, allow_cloud=True)
    resp = client.generate(routing, "sys", "What is on my screen?")
    assert resp.backend == "ollama"
    assert resp.content == "Local-first reply"
