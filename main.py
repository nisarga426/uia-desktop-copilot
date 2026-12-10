"""Main entry point wiring PyQt6 UI, global hotkeys, triple-Esc kill switch, and scheduler."""

from __future__ import annotations

import sys
import time

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication
from pynput import keyboard

from config.settings import DEFAULT_HOTKEYS
from core.llm_client import HybridLLMClient
from core.safety import GLOBAL_KILL_SWITCH, get_safe_logger
from core.scheduler import ProactiveScheduler, TaskRunOutcome
from db.storage import DatabaseStorage, ScheduledTaskRecord
from ui.onboarding import OnboardingDialog, needs_onboarding
from ui.overlay import CopilotOverlay, FloatingAskButton
from ui.preflight_popup import PreflightPopup
from ui.tray import CopilotTray

_LOGGER = get_safe_logger("copilot.main")


class _AppSignals(QObject):
    summon_overlay = pyqtSignal()
    toggle_private = pyqtSignal()
    kill_switch = pyqtSignal()
    preflight_due = pyqtSignal(object)
    queue_changed = pyqtSignal()


def main() -> int:
    """Launch the Zero-Screenshot Windows AI Copilot desktop application."""
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    if "--skip-onboarding" not in sys.argv and needs_onboarding():
        OnboardingDialog().exec()

    storage = DatabaseStorage()
    llm_client = HybridLLMClient()
    signals = _AppSignals()

    overlay = CopilotOverlay(storage=storage, llm_client=llm_client)
    floating_btn = FloatingAskButton()
    active_popups: list[PreflightPopup] = []

    def _run_scheduled_task(_task: ScheduledTaskRecord) -> TaskRunOutcome:
        return TaskRunOutcome(success=True, is_high_risk=False, summary="Completed")

    scheduler = ProactiveScheduler(
        storage=storage,
        task_runner=_run_scheduled_task,
        on_preflight=lambda t: signals.preflight_due.emit(t),
        on_waiting_approval=lambda _t: signals.queue_changed.emit(),
        on_pending_unlock=lambda _t: signals.queue_changed.emit(),
    )
    tray = CopilotTray(storage=storage, scheduler=scheduler, parent=overlay)

    def _summon(target_hwnd: int | None = None) -> None:
        overlay.show()
        overlay.raise_()
        overlay.activateWindow()
        overlay.capture_active_window_async(target_hwnd=target_hwnd)

    def _toggle_private() -> None:
        overlay.private_toggle.setChecked(not overlay.private_toggle.isChecked())

    def _trigger_kill() -> None:
        GLOBAL_KILL_SWITCH.trigger()
        _LOGGER.warning("Emergency Kill Switch activated by user hotkey.")
        overlay.status_label.setText("⚠️ Emergency Kill Switch triggered!")

    def _show_preflight(task: ScheduledTaskRecord) -> None:
        popup = PreflightPopup(task, countdown_seconds=task.warn_before_minutes * 60)
        popup.run_now_requested.connect(scheduler.approve_waiting_task)
        popup.snooze_requested.connect(lambda tid: scheduler.snooze_task(tid, 10))
        popup.cancel_requested.connect(scheduler.cancel_task)
        active_popups.append(popup)
        popup.show()

    floating_btn.ask_clicked.connect(
        lambda: _summon(floating_btn.last_foreground_hwnd)
    )
    tray.open_overlay_requested.connect(lambda: _summon(None))
    tray.toggle_private_requested.connect(_toggle_private)
    tray.quit_requested.connect(app.quit)

    signals.summon_overlay.connect(_summon)
    signals.toggle_private.connect(_toggle_private)
    signals.kill_switch.connect(_trigger_kill)
    signals.preflight_due.connect(_show_preflight)
    signals.queue_changed.connect(tray.refresh_queue_badge)

    # Global hotkeys + rapid triple-Esc kill switch
    hotkeys = keyboard.GlobalHotKeys(
        {
            DEFAULT_HOTKEYS.summon_overlay: signals.summon_overlay.emit,
            DEFAULT_HOTKEYS.toggle_private_mode: signals.toggle_private.emit,
            DEFAULT_HOTKEYS.emergency_kill_switch: signals.kill_switch.emit,
        }
    )
    esc_timestamps: list[float] = []

    def _on_key_press(key: keyboard.Key | keyboard.KeyCode | None) -> None:
        if key == keyboard.Key.esc:
            now = time.monotonic()
            esc_timestamps.append(now)
            esc_timestamps[:] = [t for t in esc_timestamps if now - t <= 1.2]
            if len(esc_timestamps) >= 3:
                esc_timestamps.clear()
                signals.kill_switch.emit()

    esc_listener = keyboard.Listener(on_press=_on_key_press)

    hotkeys.start()
    esc_listener.start()
    scheduler.start()
    tray.show()
    floating_btn.show()
    overlay.refresh_backends_async()

    try:
        return app.exec()
    finally:
        scheduler.shutdown()
        hotkeys.stop()
        esc_listener.stop()


if __name__ == "__main__":
    raise SystemExit(main())
