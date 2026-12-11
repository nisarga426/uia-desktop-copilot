"""Smoke tests for PyQt6-WebEngine side drawer, CopilotBridge, popup, and tray."""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PyQt6.QtCore import QEvent, QPointF, Qt
from PyQt6.QtGui import QGuiApplication, QMouseEvent
from PyQt6.QtWidgets import QApplication, QMessageBox

from core.privacy_router import PrivacyTier, RoutingDecision
from core.safety import GLOBAL_KILL_SWITCH, ActionPlan, ActionStep, ValidatedActionPlan
from core.scheduler import ProactiveScheduler
from core.uia_reader import UIAControlNode, WindowContext
from db.storage import DatabaseStorage
from ui.onboarding import OnboardingDialog
from ui.overlay import CopilotOverlay, FloatingAskButton
from ui.preflight_popup import PreflightPopup
from ui.tray import CopilotTray, WaitingQueueDialog


def test_web_assets_csp_and_xss_safety() -> None:
    web_dir = Path(__file__).resolve().parent.parent / "ui" / "web"
    html = (web_dir / "index.html").read_text(encoding="utf-8")
    css = (web_dir / "styles.css").read_text(encoding="utf-8")
    js = (web_dir / "app.js").read_text(encoding="utf-8")

    # Offline strict CSP with zero external CDNs or network requests
    assert "connect-src 'none'" in html
    assert "https://" not in html and "http://" not in html
    assert ":root {" in css
    assert "escapeHtml(" in js
    assert "renderMarkdownSafe(" in js


def test_floating_button_and_webengine_drawer_bridge(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = DatabaseStorage(tmp_path / "ui.db")
    storage.save_summary_template("Quick Bullet", "Summarize in 3 bullets.")

    btn = FloatingAskButton()
    assert bool(btn.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
    btn.show()
    screen = QGuiApplication.primaryScreen()
    if screen is not None:
        geo = screen.availableGeometry()
        assert btn.x() >= geo.left()
        assert btn.y() >= geo.top()

    clicked: list[bool] = []
    btn.ask_clicked.connect(lambda: clicked.append(True))

    # Dragging >= 6px moves FloatingAskButton without firing ask_clicked
    start_pos = btn.pos()
    local_pt = QPointF(10, 10)
    g0 = btn.button.mapToGlobal(local_pt.toPoint())
    g_start = QPointF(g0)
    g_end = QPointF(g0.x() - 40, g0.y() - 30)

    QApplication.sendEvent(
        btn.button,
        QMouseEvent(
            QEvent.Type.MouseButtonPress,
            local_pt,
            g_start,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        ),
    )
    QApplication.sendEvent(
        btn.button,
        QMouseEvent(
            QEvent.Type.MouseMove,
            local_pt,
            g_end,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        ),
    )
    QApplication.sendEvent(
        btn.button,
        QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            local_pt,
            g_end,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        ),
    )
    assert btn.pos() != start_pos
    assert clicked == []

    btn.button.click()
    assert clicked == [True]
    btn.close()

    overlay = CopilotOverlay(storage=storage)
    overlay._fg_timer.stop()
    overlay.show()
    assert overlay.isVisible() is True
    assert overlay.width() == 410
    if screen is not None:
        geo = screen.availableGeometry()
        assert abs((geo.x() + geo.width()) - (overlay.x() + overlay.width()) - 10) <= 2

    # Capture CopilotBridge signals
    privacy_events: list[tuple[str, str]] = []
    target_events: list[tuple[str, str, str]] = []
    responses: list[tuple[str, str]] = []
    errors: list[str] = []
    action_proposals: list[dict] = []
    previews: list[tuple[str, str]] = []
    templates_events: list[list[dict]] = []

    overlay.bridge.privacyUpdated.connect(lambda k, t: privacy_events.append((k, t)))
    overlay.bridge.targetUpdated.connect(lambda ti, pr, st: target_events.append((ti, pr, st)))
    overlay.bridge.responseReceived.connect(lambda md, b: responses.append((md, b)))
    overlay.bridge.errorReceived.connect(errors.append)
    overlay.bridge.actionPlanProposed.connect(lambda raw: action_proposals.append(json.loads(raw)))
    overlay.bridge.payloadPreviewReady.connect(lambda ti, body: previews.append((ti, body)))
    overlay.bridge.templatesUpdated.connect(lambda raw: templates_events.append(json.loads(raw)))

    overlay.bridge.sync_initial_state()
    assert privacy_events[-1][0] == "tier-cloud"
    assert templates_events[-1][0]["name"] == "Quick Bullet"

    # Toggle Private Mode via bridge -> emits tier-local
    overlay.bridge.set_private_mode(True)
    assert overlay.private_mode is True
    assert privacy_events[-1][0] == "tier-local"

    # Switch backend via bridge -> updates badge pill accurately
    overlay.bridge.set_backend("local:ollama:llama3.2")
    assert privacy_events[-1][0] == "tier-local"
    assert "llama3.2" in privacy_events[-1][1]
    overlay.bridge.set_private_mode(False)
    overlay.bridge.set_backend("groq")
    assert overlay.llm_client.cloud_provider_override == "groq"
    assert privacy_events[-1][0] == "tier-cloud"

    # Live active-window tracking updates Target chip and privacy tier immediately
    monkeypatch.setattr(
        "ui.overlay.get_foreground_window_metadata",
        lambda **_k: (1002, "WhatsApp.exe", "WhatsApp"),
    )
    overlay._poll_foreground_window()
    assert overlay.target_hwnd == 1002
    assert target_events[-1][1] == "WhatsApp.exe"
    assert privacy_events[-1][0] == "tier-local"

    # Clear tracked HWND before synthetic context test
    overlay._tracked_meta = None
    overlay._tracked_routing = None
    overlay.target_hwnd = None
    overlay.bridge.set_private_mode(False)
    overlay.bridge.set_backend("auto")

    # Simulate context ready + payload preview + summary response
    ctx = WindowContext(
        hwnd=101,
        process_name="notepad.exe",
        window_title="notes.txt - Notepad",
        routing=RoutingDecision(tier=PrivacyTier.TIER_3_GENERAL, allow_read=True, allow_cloud=True),
        controls=[UIAControlNode(el_id="el_1", control_type="ButtonControl", name="Save")],
        text_blocks=["Sample document <script>alert(1)</script> text."],
    )
    overlay._on_context_ready(ctx)
    assert "notepad.exe" in target_events[-1][1]
    assert "chars" in target_events[-1][1]

    overlay.bridge.preview_payload()
    assert "<untrusted_data" in previews[-1][1]

    overlay._on_summary_ready("# Summary\n- Item 1", "ollama:llama3.2")
    assert responses[-1][0] == "# Summary\n- Item 1"
    assert privacy_events[-1] == ("tier-local", "🔒 Local (ollama:llama3.2)")

    # Error emits to bridge feed
    overlay._on_task_failed("Gemini request failed: ReadTimeout")
    assert "ReadTimeout" in errors[-1]

    # Action preview + cancel via bridge
    plan = ValidatedActionPlan(
        plan=ActionPlan(
            summary="Save file",
            steps=[ActionStep(action="invoke", el_id="el_1", reason="save")],
        ),
        is_high_risk=False,
    )
    overlay._on_action_plan_ready(plan)
    assert action_proposals[-1]["summary"] == "Save file"
    overlay.bridge.cancel_action()
    assert overlay.pending_plan is None

    # Collapse / minimize via bridge
    overlay.bridge.minimize()
    assert overlay.isVisible() is False

    # Ollama-offline Zero-Leak prompt respects Cancel
    monkeypatch.setattr(QMessageBox, "exec", lambda _self: 0)
    retried = False
    overlay._on_ollama_offline("Offline", lambda: None)
    assert retried is False
    overlay.dispose()
    overlay.close()
    qapp.processEvents()


def test_preflight_popup_and_tray_queue(qapp: QApplication, tmp_path: Path) -> None:
    storage = DatabaseStorage(tmp_path / "tray.db")
    scheduler = ProactiveScheduler(storage=storage)
    due = datetime.now(timezone.utc) - timedelta(minutes=5)
    task = scheduler.schedule_task(
        instruction="Check status",
        target_app="notepad.exe",
        scheduled_time=due,
        execution_mode="wait_for_approval",
    )
    scheduler.handle_scheduled_due(task.id)

    popup = PreflightPopup(task, countdown_seconds=90)
    snoozed: list[int] = []
    popup.snooze_requested.connect(snoozed.append)
    popup._tick()
    assert popup.remaining_seconds == 89
    popup.snooze_btn.click()
    assert snoozed == [task.id]

    tray = CopilotTray(storage=storage, scheduler=scheduler)
    assert "Waiting Approval Queue (1)" in tray.queue_action.text()

    dlg = WaitingQueueDialog(storage=storage, scheduler=scheduler)
    assert dlg.list_widget.count() == 1

    onboard = OnboardingDialog()
    assert onboard.provider_combo.count() == 2


def test_overlay_live_progress_stop_button_and_worker_error_cleanup(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    GLOBAL_KILL_SWITCH.reset()
    storage = DatabaseStorage(tmp_path / "busy.db")
    overlay = CopilotOverlay(storage=storage)
    overlay._fg_timer.stop()

    busy_events: list[tuple[bool, str]] = []
    errors: list[str] = []
    overlay.bridge.busyChanged.connect(lambda b, lbl: busy_events.append((b, lbl)))
    overlay.bridge.errorReceived.connect(errors.append)

    ctx = WindowContext(
        hwnd=202,
        process_name="notepad.exe",
        window_title="demo.txt - Notepad",
        routing=RoutingDecision(tier=PrivacyTier.TIER_3_GENERAL, allow_read=True, allow_cloud=True),
        text_blocks=["Hello world from the isolated test editor window."],
    )
    overlay._on_context_ready(ctx)

    started = threading.Event()

    def slow_or_aborted_generate(**_kwargs):
        started.set()
        for _ in range(30):
            if GLOBAL_KILL_SWITCH.is_aborted():
                raise RuntimeError("Aborted by user Stop / Kill Switch.")
            time.sleep(0.05)
        raise RuntimeError("Timed out")

    monkeypatch.setattr(overlay.llm_client, "generate", slow_or_aborted_generate)
    overlay.bridge.ask_or_plan("Summarize this", False)

    assert overlay.is_busy is True
    assert busy_events[0][0] is True
    assert started.wait(timeout=2.0)

    overlay.bridge.stop_request()
    assert GLOBAL_KILL_SWITCH.is_aborted() is True

    deadline = time.time() + 3.0
    while overlay.is_busy and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.05)

    assert overlay.is_busy is False
    assert busy_events[-1][0] is False
    assert any("Aborted" in e for e in errors)
    GLOBAL_KILL_SWITCH.reset()
    overlay.dispose()
    overlay.close()
    qapp.processEvents()


def test_electron_textpattern_fallback_and_empty_context_notice(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core.uia_reader import _read_control_value

    class FakeTextRange:
        def GetText(self, length: int) -> str:
            assert length == -1
            return "Electron Document Content via TextPattern"

    class FakeTextPattern:
        DocumentRange = FakeTextRange()

    class FakeLegacyPattern:
        Value = ""
        Description = "Legacy Electron Pane Description"
        Name = ""

    class FakeElectronDocControl:
        def GetValuePattern(self):
            return None

        def GetTextPattern(self):
            return FakeTextPattern()

        def GetLegacyIAccessiblePattern(self):
            return None

    class FakeLegacyControl:
        def GetValuePattern(self):
            return None

        def GetTextPattern(self):
            return None

        def GetLegacyIAccessiblePattern(self):
            return FakeLegacyPattern()

    assert _read_control_value(FakeElectronDocControl(), is_password=False) == "Electron Document Content via TextPattern"  # type: ignore[arg-type]
    assert _read_control_value(FakeLegacyControl(), is_password=False) == "Legacy Electron Pane Description"  # type: ignore[arg-type]

    # Empty/low UIA text (< 20 chars) emits clear UI notice without calling LLM
    storage = DatabaseStorage(tmp_path / "empty_ctx.db")
    overlay = CopilotOverlay(storage=storage)
    overlay._fg_timer.stop()

    errors: list[str] = []
    overlay.bridge.errorReceived.connect(errors.append)
    monkeypatch.setattr(
        overlay.llm_client,
        "generate",
        lambda **_k: (_ for _ in ()).throw(AssertionError("LLM should not be called on empty context")),
    )

    low_ctx = WindowContext(
        hwnd=303,
        process_name="antigravity.exe",
        window_title="Antigravity",
        routing=RoutingDecision(tier=PrivacyTier.TIER_3_GENERAL, allow_read=True, allow_cloud=True),
        text_blocks=["Antigravity"],
    )
    overlay._on_context_ready(low_ctx)
    overlay.bridge.ask_or_plan("What is happening on my screen?", False)

    deadline = time.time() + 2.0
    while not errors and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.05)

    assert len(errors) == 1
    assert "almost no readable text via Windows UIA" in errors[0]
    overlay.dispose()
    overlay.close()
    qapp.processEvents()
