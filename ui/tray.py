"""System tray icon, Waiting Approval queue dialog, and task scheduling dialog."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSpinBox,
    QStyle,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from core.scheduler import ProactiveScheduler
from db.storage import DatabaseStorage, ScheduledTaskRecord


class WaitingQueueDialog(QDialog):
    """Displays waiting_approval & pending_unlock tasks with overdue duration."""

    def __init__(
        self,
        storage: DatabaseStorage,
        scheduler: ProactiveScheduler,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.storage = storage
        self.scheduler = scheduler
        self.setWindowTitle("Waiting Approval Queue")
        self.resize(480, 320)

        layout = QVBoxLayout(self)
        self.list_widget = QListWidget()
        layout.addWidget(self.list_widget)

        btn_row = QHBoxLayout()
        self.approve_btn = QPushButton("Approve & Run")
        self.dismiss_btn = QPushButton("Dismiss")
        self.approve_btn.clicked.connect(self._approve_selected)
        self.dismiss_btn.clicked.connect(self._dismiss_selected)
        btn_row.addStretch()
        btn_row.addWidget(self.approve_btn)
        btn_row.addWidget(self.dismiss_btn)
        layout.addLayout(btn_row)
        self.refresh()

    def refresh(self) -> None:
        """Reload waiting_approval and pending_unlock tasks."""
        self.list_widget.clear()
        tasks: list[ScheduledTaskRecord] = (
            self.storage.list_tasks("waiting_approval")
            + self.storage.list_tasks("pending_unlock")
        )
        now = datetime.now(timezone.utc)
        for task in tasks:
            sched_dt = datetime.fromisoformat(task.scheduled_time)
            if sched_dt.tzinfo is None:
                sched_dt = sched_dt.replace(tzinfo=timezone.utc)
            overdue = max(timedelta(0), now - sched_dt)
            mins = int(overdue.total_seconds() // 60)
            item = QListWidgetItem(
                f"#{task.id} [{task.status}] {task.target_app}: {task.instruction} "
                f"(scheduled {task.scheduled_time[:16]}, overdue {mins}m)"
            )
            item.setData(1000, task.id)
            self.list_widget.addItem(item)

    def _approve_selected(self) -> None:
        item = self.list_widget.currentItem()
        if item is not None:
            self.scheduler.approve_waiting_task(int(item.data(1000)))
            self.refresh()

    def _dismiss_selected(self) -> None:
        item = self.list_widget.currentItem()
        if item is not None:
            self.scheduler.cancel_task(int(item.data(1000)))
            self.refresh()


class ScheduleTaskDialog(QDialog):
    """Dialog to create a new proactive scheduled task."""

    def __init__(self, scheduler: ProactiveScheduler, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.scheduler = scheduler
        self.setWindowTitle("Schedule Proactive Task")
        self.resize(400, 240)

        form = QFormLayout(self)
        self.instruction_edit = QLineEdit()
        self.target_app_edit = QLineEdit("notepad.exe")
        self.delay_spin = QSpinBox()
        self.delay_spin.setRange(1, 1440)
        self.delay_spin.setValue(5)
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["wait_for_approval", "auto_run"])
        self.privacy_combo = QComboBox()
        self.privacy_combo.addItems(["auto", "force_local"])

        form.addRow("Instruction:", self.instruction_edit)
        form.addRow("Target App:", self.target_app_edit)
        form.addRow("Run in (minutes):", self.delay_spin)
        form.addRow("Execution Mode:", self.mode_combo)
        form.addRow("Privacy Override:", self.privacy_combo)

        save_btn = QPushButton("Schedule")
        save_btn.clicked.connect(self._save)
        form.addRow(save_btn)

    def _save(self) -> None:
        instr = self.instruction_edit.text().strip()
        if not instr:
            return
        run_at = datetime.now(timezone.utc) + timedelta(minutes=self.delay_spin.value())
        self.scheduler.schedule_task(
            instruction=instr,
            target_app=self.target_app_edit.text().strip() or "notepad.exe",
            scheduled_time=run_at,
            execution_mode=self.mode_combo.currentText(),
            privacy_override=self.privacy_combo.currentText(),
        )
        self.accept()


class CopilotTray(QSystemTrayIcon):
    """Windows system tray icon managing overlay, queue, and notifications."""

    open_overlay_requested = pyqtSignal()
    toggle_private_requested = pyqtSignal()
    quit_requested = pyqtSignal()

    def __init__(
        self,
        storage: DatabaseStorage,
        scheduler: ProactiveScheduler,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.storage = storage
        self.scheduler = scheduler
        if parent is not None:
            icon = parent.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)
            self.setIcon(icon)

        self.menu = QMenu()
        self.open_action = QAction("Open Copilot Overlay", self.menu)
        self.private_action = QAction("Toggle Private Mode (🔒)", self.menu)
        self.queue_action = QAction("Waiting Approval Queue (0)", self.menu)
        self.schedule_action = QAction("Schedule New Task...", self.menu)
        self.quit_action = QAction("Quit", self.menu)

        self.open_action.triggered.connect(self.open_overlay_requested.emit)
        self.private_action.triggered.connect(self.toggle_private_requested.emit)
        self.queue_action.triggered.connect(self.show_waiting_queue)
        self.schedule_action.triggered.connect(self.show_schedule_dialog)
        self.quit_action.triggered.connect(self.quit_requested.emit)

        self.menu.addAction(self.open_action)
        self.menu.addAction(self.private_action)
        self.menu.addSeparator()
        self.menu.addAction(self.queue_action)
        self.menu.addAction(self.schedule_action)
        self.menu.addSeparator()
        self.menu.addAction(self.quit_action)

        self.setContextMenu(self.menu)
        self.refresh_queue_badge()

    def refresh_queue_badge(self) -> None:
        """Update tray tooltip and menu label with pending approval count."""
        count = len(self.storage.list_tasks("waiting_approval")) + len(
            self.storage.list_tasks("pending_unlock")
        )
        self.queue_action.setText(f"Waiting Approval Queue ({count})")
        self.setToolTip(f"Windows AI Copilot — {count} task(s) waiting")

    def show_waiting_queue(self) -> None:
        dlg = WaitingQueueDialog(self.storage, self.scheduler)
        dlg.exec()
        self.refresh_queue_badge()

    def show_schedule_dialog(self) -> None:
        dlg = ScheduleTaskDialog(self.scheduler)
        dlg.exec()
        self.refresh_queue_badge()
