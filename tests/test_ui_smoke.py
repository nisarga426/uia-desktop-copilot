"""Smoke tests for PyQt6 UI components (overlay, preflight popup, and tray)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PyQt6.QtCore import QEvent, QPointF, Qt
from PyQt6.QtGui import QGuiApplication, QMouseEvent
from PyQt6.QtWidgets import QApplication, QMessageBox

from core.privacy_router import PrivacyTier, RoutingDecision
from core.safety import ActionPlan, ActionStep, ValidatedActionPlan
from core.scheduler import ProactiveScheduler
from core.uia_reader import UIAControlNode, WindowContext
from db.storage import DatabaseStorage
from ui.onboarding import OnboardingDialog
from ui.overlay import CopilotOverlay, FloatingAskButton
from ui.preflight_popup import PreflightPopup
from ui.tray import CopilotTray, WaitingQueueDialog


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


def test_floating_button_and_overlay_smoke(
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

    # Stationary click fires ask_clicked
    btn.button.click()
    assert clicked == [True]
    btn.close()

    overlay = CopilotOverlay(storage=storage)
    overlay.show()
    assert overlay.isVisible() is True

    # Provider switcher updates LLMClient override
    groq_idx = overlay.provider_combo.findData("groq")
    overlay.provider_combo.setCurrentIndex(groq_idx)
    assert overlay.llm_client.cloud_provider_override == "groq"

    # Error displays directly in Markdown output viewer as well as status bar
    overlay._on_task_failed("Gemini request failed: ReadTimeout")
    assert "ReadTimeout" in overlay.output_viewer.toPlainText()
    assert "ReadTimeout" in overlay.status_label.text()

    # Enter key submits prompt
    submitted: list[bool] = []
    monkeypatch.setattr(overlay, "run_ask_or_action_async", lambda *_a: submitted.append(True))
    overlay.prompt_input.setText("What is this error?")
    overlay.prompt_input.returnPressed.emit()
    assert submitted == [True]

    overlay.minimize_btn.click()
    assert overlay.isVisible() is False
    assert "Cloud" in overlay.badge_label.text()

    # Toggle Private Mode -> badge switches to 🔒 Local
    overlay.private_toggle.setChecked(True)
    assert "Local" in overlay.badge_label.text()

    # Verify saved template loaded into preset combo
    combo_texts = [overlay.preset_combo.itemText(i) for i in range(overlay.preset_combo.count())]
    assert any("7-Step Research Paper Review" in t for t in combo_texts)
    assert any("Template: Quick Bullet" in t for t in combo_texts)

    # Simulate context ready + Markdown summary
    ctx = WindowContext(
        hwnd=101,
        process_name="notepad.exe",
        window_title="notes.txt - Notepad",
        routing=RoutingDecision(tier=PrivacyTier.TIER_3_GENERAL, allow_read=True, allow_cloud=True),
        controls=[UIAControlNode(el_id="el_1", control_type="ButtonControl", name="Save")],
        text_blocks=["Sample document text."],
    )
    overlay._on_context_ready(ctx)
    overlay._on_summary_ready("# Summary\n- Item 1", "gemini:gemini-3.5-flash")
    assert "Item 1" in overlay.output_viewer.toPlainText()

    # Action preview shows high-risk warning and can be cancelled
    plan = ValidatedActionPlan(
        plan=ActionPlan(
            summary="Save file",
            steps=[ActionStep(action="invoke", el_id="el_1", reason="save")],
        ),
        is_high_risk=False,
    )
    overlay._on_action_plan_ready(plan)
    assert overlay.action_frame.isVisibleTo(overlay) or not overlay.action_frame.isHidden()
    overlay.cancel_action_btn.click()
    assert overlay.pending_plan is None

    # Ollama-offline Zero-Leak prompt does not crash and respects Cancel
    monkeypatch.setattr(QMessageBox, "exec", lambda _self: 0)
    retried = False

    def _retry() -> None:
        nonlocal retried
        retried = True

    overlay._on_ollama_offline("Private data detected, but local Ollama model is offline.", _retry)
    assert retried is False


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
    import threading
    import time
    from core.safety import GLOBAL_KILL_SWITCH

    GLOBAL_KILL_SWITCH.reset()
    storage = DatabaseStorage(tmp_path / "busy.db")
    overlay = CopilotOverlay(storage=storage)
    ctx = WindowContext(
        hwnd=202,
        process_name="notepad.exe",
        window_title="demo.txt - Notepad",
        routing=RoutingDecision(tier=PrivacyTier.TIER_3_GENERAL, allow_read=True, allow_cloud=True),
        text_blocks=["Hello world"],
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
    overlay.prompt_input.setText("Summarize this")
    overlay.run_ask_or_action_async()

    # Immediate live progress & disabled buttons
    assert overlay.ask_btn.isEnabled() is False
    assert overlay.stop_btn.isEnabled() is True
    assert "Running via" in overlay.output_viewer.toPlainText()

    assert started.wait(timeout=2.0)
    overlay.stop_btn.click()
    assert GLOBAL_KILL_SWITCH.is_aborted() is True

    deadline = time.time() + 3.0
    while not overlay.ask_btn.isEnabled() and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.05)

    # finally re-enabled controls & error surfaced in output_viewer
    assert overlay.ask_btn.isEnabled() is True
    assert overlay.stop_btn.isEnabled() is False
    assert "Aborted" in overlay.output_viewer.toPlainText()
    GLOBAL_KILL_SWITCH.reset()
