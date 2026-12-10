"""Unit tests for the deterministic 3-tier hybrid privacy router."""

from __future__ import annotations

from core.privacy_router import PrivacyTier, classify_context, classify_metadata, detect_pii


def test_tier1_blocked_by_process_name() -> None:
    decision = classify_metadata(process_name="Bitwarden.exe", window_title="My Vault")
    assert decision.tier == PrivacyTier.TIER_1_BLOCKED
    assert decision.allow_read is False
    assert decision.allow_cloud is False


def test_tier1_blocked_by_domain_and_title() -> None:
    d_domain = classify_metadata(
        process_name="msedge.exe",
        window_title="Account Summary",
        url_hint="https://netbanking.hdfcbank.com/login",
    )
    assert d_domain.tier == PrivacyTier.TIER_1_BLOCKED
    assert d_domain.allow_read is False

    d_title = classify_metadata(
        process_name="chrome.exe",
        window_title="Chase Internet Banking - Sign In",
    )
    assert d_title.tier == PrivacyTier.TIER_1_BLOCKED
    assert d_title.allow_read is False


def test_tier2_private_by_app_domain_pii_and_toggle() -> None:
    d_app = classify_context(process_name="WhatsApp.exe", window_title="Chats")
    assert d_app.tier == PrivacyTier.TIER_2_PRIVATE
    assert d_app.allow_read is True
    assert d_app.allow_cloud is False

    d_domain = classify_context(
        process_name="chrome.exe",
        window_title="Work",
        url_hint="https://mail.google.com/mail/u/0/#inbox",
    )
    assert d_domain.tier == PrivacyTier.TIER_2_PRIVATE
    assert d_domain.allow_cloud is False

    d_pii = classify_context(
        process_name="notepad.exe",
        window_title="notes.txt - Notepad",
        text_content="Contact me at john.doe@example.com or 555-123-4567.",
    )
    assert d_pii.tier == PrivacyTier.TIER_2_PRIVATE
    assert "email" in d_pii.detected_pii_types
    assert "phone" in d_pii.detected_pii_types
    assert d_pii.allow_cloud is False

    d_toggle = classify_context(
        process_name="notepad.exe",
        window_title="scratch.txt - Notepad",
        text_content="Just public math notes.",
        manual_private=True,
    )
    assert d_toggle.tier == PrivacyTier.TIER_2_PRIVATE
    assert "manual_private_toggle" in d_toggle.reasons
    assert d_toggle.allow_cloud is False


def test_tier3_general_default() -> None:
    decision = classify_context(
        process_name="msedge.exe",
        window_title="Attention Is All You Need - arXiv",
        text_content="We propose a new simple network architecture, the Transformer.",
        url_hint="https://arxiv.org/abs/1706.03762",
    )
    assert decision.tier == PrivacyTier.TIER_3_GENERAL
    assert decision.allow_read is True
    assert decision.allow_cloud is True


def test_detect_pii_empty() -> None:
    assert detect_pii("") == []
    assert detect_pii("Transformer self-attention mechanism") == []
