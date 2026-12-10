"""Unit tests for HybridLLMClient (Zero-Leak Fallback) and Summarizer."""

from __future__ import annotations

import pytest

import core.llm_client as llm_mod
from core.doc_extractor import DocumentContent
from core.llm_client import (
    BlockedContextError,
    HybridLLMClient,
    LLMClientError,
    LLMResponse,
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
