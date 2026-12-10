"""Non-blocking bottom-right Pre-Flight confirmation popup for scheduled tasks."""

from __future__ import annotations

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from db.storage import ScheduledTaskRecord


class PreflightPopup(QWidget):
    """Bottom-right countdown toast with Run Now, Snooze 10m, and Cancel."""

    run_now_requested = pyqtSignal(int)
    snooze_requested = pyqtSignal(int)
    cancel_requested = pyqtSignal(int)

    def __init__(self, task: ScheduledTaskRecord, countdown_seconds: int = 180) -> None:
        super().__init__()
        self.task = task
        self.remaining_seconds = max(0, countdown_seconds)

        self.setWindowFlags(
            Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
        )
        self.setStyleSheet(
            "QWidget { background-color: #1f2328; color: #f0f6fc; border: 1px solid #444c56; "
            "border-radius: 8px; }"
            "QPushButton { background-color: #30363d; color: white; padding: 5px 10px; "
            "border-radius: 4px; }"
            "QPushButton:hover { background-color: #444c56; }"
        )
        self.resize(360, 150)

        layout = QVBoxLayout(self)
        badge = "🔒 Local" if task.privacy_override == "force_local" else "☁️ Cloud / Auto"
        self.header_label = QLabel(f"Scheduled Task #{task.id}  •  {badge}")
        self.header_label.setStyleSheet("font-weight: bold; font-size: 12px; border: none;")

        self.desc_label = QLabel(f"{task.target_app}: {task.instruction}")
        self.desc_label.setWordWrap(True)
        self.desc_label.setStyleSheet("border: none;")

        self.countdown_label = QLabel(self._format_countdown())
        self.countdown_label.setStyleSheet("color: #f2cc60; font-weight: bold; border: none;")

        btn_row = QHBoxLayout()
        self.run_btn = QPushButton("Run Now")
        self.snooze_btn = QPushButton("Snooze 10m")
        self.cancel_btn = QPushButton("Cancel")

        self.run_btn.clicked.connect(self._on_run)
        self.snooze_btn.clicked.connect(self._on_snooze)
        self.cancel_btn.clicked.connect(self._on_cancel)

        btn_row.addWidget(self.run_btn)
        btn_row.addWidget(self.snooze_btn)
        btn_row.addWidget(self.cancel_btn)

        layout.addWidget(self.header_label)
        layout.addWidget(self.desc_label)
        layout.addWidget(self.countdown_label)
        layout.addLayout(btn_row)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(1000)
        self._position_bottom_right()

    def _position_bottom_right(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self.move(geo.right() - self.width() - 16, geo.bottom() - self.height() - 16)

    def _format_countdown(self) -> str:
        mins, secs = divmod(self.remaining_seconds, 60)
        return f"Starts in {mins:02d}:{secs:02d} (mode: {self.task.execution_mode})"

    def _tick(self) -> None:
        if self.remaining_seconds > 0:
            self.remaining_seconds -= 1
            self.countdown_label.setText(self._format_countdown())
        else:
            self._timer.stop()
            self.close()

    def _on_run(self) -> None:
        self._timer.stop()
        self.run_now_requested.emit(self.task.id)
        self.close()

    def _on_snooze(self) -> None:
        self._timer.stop()
        self.snooze_requested.emit(self.task.id)
        self.close()

    def _on_cancel(self) -> None:
        self._timer.stop()
        self.cancel_requested.emit(self.task.id)
        self.close()
