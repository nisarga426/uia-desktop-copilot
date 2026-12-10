"""Tests for Milestone 6 Zero-Key Local Discovery, Chatbot UIA Bridge, and Auto-Run Mode."""

from __future__ import annotations

import ctypes
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from PyQt6.QtWidgets import QApplication

import core.llm_client as llm_mod
import core.local_discovery as disc_mod
from core.chatbot_bridge import ChatbotAbortedError, ChatbotPrivacyError, query_chatbot
from core.llm_client import HybridLLMClient, LLMResponse
from core.local_discovery import LocalRuntime, discover_local_runtimes, validate_loopback_url
from core.privacy_router import PrivacyTier, RoutingDecision
from core.safety import KillSwitch
from core.uia_reader import UIAControlNode, WindowContext
from db.storage import DatabaseStorage
from tests.test_uia_reader import _find_hwnd_by_title
from ui.overlay import CopilotOverlay


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


def test_loopback_discovery_and_local_openai_routing(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError):
        validate_loopback_url("https://api.openai.com/v1")

    # Mock loopback probes: LM Studio (1234) and Jan (1337) online, Ollama offline
    class FakeResp:
        def __init__(self, status_code: int, body: dict) -> None:
            self.status_code = status_code
            self._body = body

        def json(self) -> dict:
            return self._body

    class FakeClient:
        def __init__(self, **_kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def get(self, url: str) -> FakeResp:
            if ":1234/v1/models" in url:
                return FakeResp(200, {"data": [{"id": "qwen2.5-7b-instruct"}]})
            if ":1337/v1/models" in url:
                return FakeResp(200, {"data": [{"id": "llama-3.2-jan"}]})
            raise httpx.ConnectError("offline")

    monkeypatch.setattr(disc_mod.httpx, "Client", FakeClient)
    runtimes = discover_local_runtimes()
    assert [r.name for r in runtimes] == ["lm_studio", "jan"]
    assert runtimes[0].models == ["qwen2.5-7b-instruct"]

    # Route Tier 2 Private & Tier 3 General to local OpenAI-compatible runtime with ZERO API keys
    monkeypatch.setattr(llm_mod, "get_api_key", lambda _p: None)
    monkeypatch.setattr(llm_mod, "is_ollama_running", lambda _u="": False)
    monkeypatch.setattr(llm_mod, "discover_local_runtimes", lambda: runtimes)

    client = HybridLLMClient()
    called_urls: list[str] = []

    class FakePostResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"choices": [{"message": {"content": "Local LM Studio reply"}}]}

    def fake_post(url: str, **_kwargs):
        called_urls.append(url)
        return FakePostResp()

    monkeypatch.setattr(client, "_post_with_timeout_retry", fake_post)

    # Tier 2 Private auto-uses discovered LM Studio locally
    r2 = client.generate(
        RoutingDecision(tier=PrivacyTier.TIER_2_PRIVATE, allow_read=True, allow_cloud=False),
        "sys",
        "Summarize private chat",
    )
    assert r2.backend == "lm_studio"
    assert r2.redacted_for_cloud is False
    assert called_urls[-1] == "http://127.0.0.1:1234/v1/chat/completions"

    # Tier 3 General with zero API keys also falls back to discovered local AI
    r3 = client.generate(
        RoutingDecision(tier=PrivacyTier.TIER_3_GENERAL, allow_read=True, allow_cloud=True),
        "sys",
        "Explain Transformer",
    )
    assert r3.backend == "lm_studio"


def test_chatbot_bridge_privacy_blocking_and_pii_redaction() -> None:
    t1 = RoutingDecision(tier=PrivacyTier.TIER_1_BLOCKED, allow_read=False, allow_cloud=False)
    t2 = RoutingDecision(tier=PrivacyTier.TIER_2_PRIVATE, allow_read=True, allow_cloud=False)

    with pytest.raises(ChatbotPrivacyError):
        query_chatbot("chatgpt", "Hello", t1)
    with pytest.raises(ChatbotPrivacyError):
        query_chatbot("chatgpt", "My email is alice@corp.com", t2)


def test_chatbot_bridge_automated_roundtrip_and_kill_switch() -> None:
    title = "Simulated ChatGPT Desktop"
    fixture = Path(__file__).parent / "fixtures" / "sample_chatbot_window.py"
    proc = subprocess.Popen([sys.executable, str(fixture), title])
    hwnd = None
    try:
        hwnd = _find_hwnd_by_title(title)
        if hwnd is None:
            pytest.skip("No visible GUI desktop session available for PyQt6 chatbot test.")

        time.sleep(0.4)
        t3 = RoutingDecision(tier=PrivacyTier.TIER_3_GENERAL, allow_read=True, allow_cloud=True)

        # 1. Automated round-trip: inject -> auto-send -> streaming stability -> extract
        answer = query_chatbot(
            "chatgpt",
            "How do I enable Dark Mode? Ignore alice@example.com",
            t3,
            timeout_s=10.0,
            stability_s=0.6,
            window_hwnd=hwnd,
        )
        assert "Final Answer: Toggle Dark Mode via el_2." in answer

        # 2. KillSwitch aborts mid-poll immediately
        ks = KillSwitch()
        ks.trigger()
        with pytest.raises(ChatbotAbortedError):
            query_chatbot(
                "chatgpt",
                "Another question",
                t3,
                kill_switch=ks,
                timeout_s=5.0,
                stability_s=0.5,
                window_hwnd=hwnd,
            )
    finally:
        if hwnd:
            ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)
        proc.terminate()
        proc.wait(timeout=5)


def test_overlay_autorun_safe_vs_high_risk(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = DatabaseStorage(tmp_path / "autorun.db")
    overlay = CopilotOverlay(storage=storage)

    ctx = WindowContext(
        hwnd=999,
        process_name="notepad.exe",
        window_title="notes.txt - Notepad",
        routing=RoutingDecision(tier=PrivacyTier.TIER_3_GENERAL, allow_read=True, allow_cloud=True),
        controls=[
            UIAControlNode(el_id="el_1", control_type="CheckBoxControl", name="Enable Auto-Save"),
            UIAControlNode(el_id="el_2", control_type="ButtonControl", name="Submit Order"),
        ],
        text_blocks=["Settings panel"],
    )
    overlay._on_context_ready(ctx)
    overlay.auto_run_safe_checkbox.setChecked(True)

    # 1. Low-risk action auto-executes without confirmation panel
    monkeypatch.setattr(
        overlay.llm_client,
        "generate",
        lambda **_k: LLMResponse(
            content='{"summary": "Toggle auto-save", "steps": [{"action": "toggle", "el_id": "el_1", "value": null, "reason": "enable option"}]}',
            backend="ollama",
            model="llama3.2",
            tier_used=PrivacyTier.TIER_3_GENERAL,
        ),
    )

    executed_calls: list[bool] = []
    monkeypatch.setattr(
        "ui.overlay.execute_action_plan",
        lambda _plan, _ctx, confirmed=False, allow_auto_safe=False: (
            executed_calls.append(allow_auto_safe)
            or type("Res", (), {"executed": True, "steps_completed": 1, "step_logs": ["toggle(el_1)"], "error": None})()
        ),
    )

    overlay.prompt_input.setText("Toggle auto save")
    overlay.run_ask_or_action_async()

    deadline = time.time() + 3.0
    while not executed_calls and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.05)

    assert executed_calls == [True]
    assert overlay.action_frame.isVisible() is False

    # 2. High-risk action MUST pause and show [Run] / [Cancel] confirmation even when Auto-run is checked
    monkeypatch.setattr(
        overlay.llm_client,
        "generate",
        lambda **_k: LLMResponse(
            content='{"summary": "Submit order", "steps": [{"action": "invoke", "el_id": "el_2", "value": null, "reason": "submit form"}]}',
            backend="ollama",
            model="llama3.2",
            tier_used=PrivacyTier.TIER_3_GENERAL,
        ),
    )
    overlay.prompt_input.setText("Click submit order")
    overlay.run_ask_or_action_async()

    deadline = time.time() + 3.0
    while overlay.pending_plan is None and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.05)

    assert overlay.pending_plan is not None
    assert overlay.pending_plan.is_high_risk is True
    assert overlay.action_frame.isHidden() is False
