"""PyQt6 floating Ask button and Copilot Overlay with non-blocking worker threads."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import json
import os
import threading
import traceback
from pathlib import Path
from typing import Callable

from PyQt6.QtCore import QEvent, QObject, QPoint, Qt, pyqtSignal
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.action_engine import execute_action_plan, preview_action_plan
from core.chatbot_bridge import discover_open_chatbots
from core.doc_extractor import DocumentContent, extract_document_from_context
from core.llm_client import BlockedContextError, HybridLLMClient, OllamaOfflineError
from core.local_discovery import discover_local_runtimes
from core.privacy_router import PrivacyTier, RoutingDecision, classify_context
from core.safety import (
    GLOBAL_KILL_SWITCH,
    ValidatedActionPlan,
    get_safe_logger,
    redact_for_cloud,
    wrap_untrusted_context,
)
from core.summarizer import summarize_document
from core.uia_reader import WindowContext, read_window_context
from db.storage import DatabaseStorage

_LOGGER = get_safe_logger("copilot.ui")


class _OverlayWorkerSignals(QObject):
    """Qt signals for marshaling background UIA/LLM results to the GUI thread."""

    context_ready = pyqtSignal(object)
    context_error = pyqtSignal(str)
    summary_ready = pyqtSignal(str, str)  # markdown, backend_label
    ollama_offline = pyqtSignal(str, object)  # message, retry_callback
    action_plan_ready = pyqtSignal(object)  # ValidatedActionPlan
    action_executed = pyqtSignal(str)
    task_failed = pyqtSignal(str)
    request_finished = pyqtSignal()
    backends_discovered = pyqtSignal(object, object)  # runtimes, chatbots


class FloatingAskButton(QWidget):
    """Small, draggable, always-on-top floating trigger button."""

    ask_clicked = pyqtSignal()
    _DRAG_THRESHOLD_PX = 6

    def __init__(self) -> None:
        super().__init__()
        self._drag_pos: QPoint | None = None
        self._press_global_pos: QPoint | None = None
        self._did_drag: bool = False
        self.last_foreground_hwnd: int | None = None
        self.setWindowFlags(
            Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)

        self.button = QPushButton("Ask Copilot")
        self.button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.button.setStyleSheet(
            "QPushButton { background-color: #1f6feb; color: white; border-radius: 16px; "
            "padding: 8px 14px; font-weight: bold; font-size: 12px; }"
            "QPushButton:hover { background-color: #388bfd; }"
        )
        self.button.clicked.connect(self.ask_clicked.emit)
        self.button.installEventFilter(self)
        layout.addWidget(self.button)
        self.adjustSize()
        self._dock_bottom_right()

    def _capture_foreground_hwnd(self) -> None:
        """Cache the active non-self, non-taskbar foreground HWND before focus changes."""
        try:
            user32 = ctypes.windll.user32
            fg = int(user32.GetForegroundWindow() or 0)
            if not fg or fg == int(self.winId()):
                return
            proc_id = ctypes.wintypes.DWORD()
            user32.GetWindowThreadProcessId(fg, ctypes.byref(proc_id))
            if proc_id.value == os.getpid():
                return
            cls_buf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(fg, cls_buf, 128)
            if cls_buf.value in {"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW"}:
                return
            self.last_foreground_hwnd = fg
        except Exception:
            pass

    def enterEvent(self, event) -> None:  # type: ignore[override]
        self._capture_foreground_hwnd()
        super().enterEvent(event)

    def _dock_bottom_right(self, margin: int = 24) -> None:
        """Position the floating button in the bottom-right corner of the primary screen."""
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            x = geo.right() - self.width() - margin
            y = geo.bottom() - self.height() - margin
            self.move(max(geo.left(), x), max(geo.top(), y))

    def _clamp_to_screen(self, pos: QPoint) -> QPoint:
        """Clamp target widget position within the primary screen's available geometry."""
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return pos
        geo = screen.availableGeometry()
        max_x = max(geo.left(), geo.right() - self.width())
        max_y = max(geo.top(), geo.bottom() - self.height())
        return QPoint(
            max(geo.left(), min(pos.x(), max_x)),
            max(geo.top(), min(pos.y(), max_y)),
        )

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # type: ignore[override]
        """Enable dragging directly on the child QPushButton with a 6px threshold."""
        if obj is self.button:
            etype = event.type()
            if etype == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:  # type: ignore[attr-defined]
                self._capture_foreground_hwnd()
                self._press_global_pos = event.globalPosition().toPoint()  # type: ignore[attr-defined]
                self._drag_pos = self._press_global_pos - self.frameGeometry().topLeft()
                self._did_drag = False
            elif etype == QEvent.Type.MouseMove and self._drag_pos is not None:
                if event.buttons() & Qt.MouseButton.LeftButton:  # type: ignore[attr-defined]
                    gpos = event.globalPosition().toPoint()  # type: ignore[attr-defined]
                    if (
                        self._press_global_pos is not None
                        and (gpos - self._press_global_pos).manhattanLength() >= self._DRAG_THRESHOLD_PX
                    ):
                        self._did_drag = True
                        self.move(self._clamp_to_screen(gpos - self._drag_pos))
                        return True
            elif etype == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:  # type: ignore[attr-defined]
                was_drag = self._did_drag
                self._drag_pos = None
                self._press_global_pos = None
                self._did_drag = False
                if was_drag:
                    self.button.setDown(False)
                    return True
        return super().eventFilter(obj, event)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_global_pos = event.globalPosition().toPoint()
            self._drag_pos = self._press_global_pos - self.frameGeometry().topLeft()
            self._did_drag = False
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            gpos = event.globalPosition().toPoint()
            if (
                self._press_global_pos is not None
                and (gpos - self._press_global_pos).manhattanLength() >= self._DRAG_THRESHOLD_PX
            ):
                self._did_drag = True
                self.move(self._clamp_to_screen(gpos - self._drag_pos))
            event.accept()

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        was_drag = self._did_drag
        self._drag_pos = None
        self._press_global_pos = None
        self._did_drag = False
        if not was_drag and event.button() == Qt.MouseButton.LeftButton:
            self.ask_clicked.emit()
        super().mouseReleaseEvent(event)


class CopilotOverlay(QWidget):
    """Main Zero-Screenshot Copilot overlay with live privacy badge and action preview."""

    def __init__(
        self,
        storage: DatabaseStorage,
        llm_client: HybridLLMClient | None = None,
    ) -> None:
        super().__init__()
        self.storage = storage
        self.llm_client = llm_client or HybridLLMClient()
        self.signals = _OverlayWorkerSignals()

        self.current_context: WindowContext | None = None
        self.current_document: DocumentContent | None = None
        self.pending_plan: ValidatedActionPlan | None = None

        self.setWindowTitle("Zero-Screenshot Windows AI Copilot")
        self.setWindowFlags(
            Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowCloseButtonHint
        )
        self.resize(560, 640)

        self._build_ui()
        self._connect_signals()
        self.reload_templates()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(8)

        # Top header: routing badge + Private Mode toggle + Payload Preview
        header = QHBoxLayout()
        self.badge_label = QLabel("☁️ Cloud (General)")
        self.badge_label.setStyleSheet(
            "padding: 4px 10px; border-radius: 10px; font-weight: bold; "
            "background-color: #e6f4ea; color: #137333;"
        )
        self.private_toggle = QCheckBox("🔒 Private Mode")
        self.private_toggle.stateChanged.connect(self._on_private_toggle_changed)

        self.auto_run_safe_checkbox = QCheckBox("Auto-run safe actions")
        self.auto_run_safe_checkbox.setToolTip(
            "Automatically execute low-risk validated actions without extra confirmation; "
            "high-risk actions still require manual confirmation."
        )

        self.backend_combo = QComboBox()
        self.provider_combo = self.backend_combo  # Backward-compatible alias
        self.backend_combo.setToolTip("Select Local AI, Desktop Chatbot, or Cloud API backend")
        self.backend_combo.currentIndexChanged.connect(self._on_backend_changed)

        self.refresh_backends_btn = QPushButton("↻")
        self.refresh_backends_btn.setToolTip("Refresh discovered Local AIs & Desktop Chatbots")
        self.refresh_backends_btn.setFixedWidth(28)
        self.refresh_backends_btn.clicked.connect(self.refresh_backends)

        self.preview_payload_btn = QPushButton("Preview Payload")
        self.preview_payload_btn.clicked.connect(self._show_payload_preview)

        self.refresh_ctx_btn = QPushButton("Read Active Window")
        self.refresh_ctx_btn.clicked.connect(lambda: self.capture_active_window_async())

        self.minimize_btn = QPushButton("—")
        self.minimize_btn.setToolTip("Minimize to floating button & tray")
        self.minimize_btn.setFixedWidth(28)
        self.minimize_btn.clicked.connect(self.hide)

        header.addWidget(self.badge_label)
        header.addWidget(self.private_toggle)
        header.addWidget(self.auto_run_safe_checkbox)
        header.addWidget(self.backend_combo)
        header.addWidget(self.refresh_backends_btn)
        header.addStretch()
        header.addWidget(self.preview_payload_btn)
        header.addWidget(self.refresh_ctx_btn)
        header.addWidget(self.minimize_btn)
        root.addLayout(header)
        self.refresh_backends(scan_live=False)

        # Target window info bar
        self.target_label = QLabel("Target: (No window read yet)")
        self.target_label.setStyleSheet("color: #444; font-size: 12px;")
        self.target_label.setWordWrap(True)
        root.addWidget(self.target_label)

        # Summary Preset Selector + Custom Instruction
        preset_row = QHBoxLayout()
        preset_row.addWidget(QLabel("Summary Mode:"))
        self.preset_combo = QComboBox()
        self.preset_combo.addItem("Simplify (ELI5)", "eli5")
        self.preset_combo.addItem("7-Step Research Paper Review", "research_7_step")
        self.preset_combo.addItem("Action Items & Deadlines", "action_items")
        self.preset_combo.addItem("Custom Prompt", "custom")
        preset_row.addWidget(self.preset_combo, stretch=1)

        self.save_tpl_btn = QPushButton("Save Template")
        self.save_tpl_btn.clicked.connect(self._save_custom_template)
        self.summarize_btn = QPushButton("Summarize")
        self.summarize_btn.clicked.connect(lambda: self.run_summary_async(False))
        preset_row.addWidget(self.save_tpl_btn)
        preset_row.addWidget(self.summarize_btn)
        root.addLayout(preset_row)

        # Prompt / Q&A / Action input
        prompt_row = QHBoxLayout()
        self.prompt_input = QLineEdit()
        self.prompt_input.setPlaceholderText(
            "Ask a question, enter a custom summary format, or describe a UI action..."
        )
        self.prompt_input.returnPressed.connect(lambda: self.run_ask_or_action_async(False))
        self.ask_btn = QPushButton("Ask / Plan Action")
        self.ask_btn.clicked.connect(lambda: self.run_ask_or_action_async(False))
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setStyleSheet(
            "QPushButton { background-color: #cf222e; color: white; font-weight: bold; }"
        )
        self.stop_btn.setToolTip("Abort the active request (KillSwitch)")
        self.stop_btn.setEnabled(False)
        self.stop_btn.setVisible(False)
        self.stop_btn.clicked.connect(self._stop_active_request)
        prompt_row.addWidget(self.prompt_input, stretch=1)
        prompt_row.addWidget(self.ask_btn)
        prompt_row.addWidget(self.stop_btn)
        root.addLayout(prompt_row)

        # Markdown Output Viewer
        self.output_viewer = QTextBrowser()
        self.output_viewer.setOpenExternalLinks(True)
        self.output_viewer.setPlaceholderText("Summary or Q&A output will appear here...")
        root.addWidget(self.output_viewer, stretch=1)

        # Action Preview Panel (hidden until an action plan is proposed)
        self.action_frame = QFrame()
        self.action_frame.setFrameShape(QFrame.Shape.StyledPanel)
        self.action_frame.setVisible(False)
        action_layout = QVBoxLayout(self.action_frame)
        self.action_preview_text = QTextEdit()
        self.action_preview_text.setReadOnly(True)
        self.action_preview_text.setMaximumHeight(110)
        action_btns = QHBoxLayout()
        self.run_action_btn = QPushButton("Run")
        self.run_action_btn.setStyleSheet("background-color: #1a7f37; color: white; font-weight: bold;")
        self.run_action_btn.clicked.connect(self._confirm_and_run_action)
        self.cancel_action_btn = QPushButton("Cancel")
        self.cancel_action_btn.clicked.connect(self._cancel_action_preview)
        action_btns.addWidget(QLabel("Proposed UIA Actions:"))
        action_btns.addStretch()
        action_btns.addWidget(self.run_action_btn)
        action_btns.addWidget(self.cancel_action_btn)
        action_layout.addLayout(action_btns)
        action_layout.addWidget(self.action_preview_text)
        root.addWidget(self.action_frame)

        # Bottom bar: Copy, Export, Status
        bottom = QHBoxLayout()
        self.copy_btn = QPushButton("Copy")
        self.copy_btn.clicked.connect(self._copy_markdown)
        self.export_btn = QPushButton("Export to Markdown")
        self.export_btn.clicked.connect(self._export_markdown)
        self.status_label = QLabel("Ready")
        bottom.addWidget(self.copy_btn)
        bottom.addWidget(self.export_btn)
        bottom.addStretch()
        bottom.addWidget(self.status_label)
        root.addLayout(bottom)

    def _connect_signals(self) -> None:
        self.signals.context_ready.connect(self._on_context_ready)
        self.signals.context_error.connect(self._on_task_failed)
        self.signals.summary_ready.connect(self._on_summary_ready)
        self.signals.ollama_offline.connect(self._on_ollama_offline)
        self.signals.action_plan_ready.connect(self._on_action_plan_ready)
        self.signals.action_executed.connect(self._on_action_executed)
        self.signals.task_failed.connect(self._on_task_failed)
        self.signals.request_finished.connect(self._on_request_finished)
        self.signals.backends_discovered.connect(self._populate_backends)

    def _set_busy(self, busy: bool, backend_label: str = "") -> None:
        """Toggle busy controls and show immediate live progress in output & status."""
        self.ask_btn.setEnabled(not busy)
        self.summarize_btn.setEnabled(not busy)
        self.refresh_ctx_btn.setEnabled(not busy)
        self.stop_btn.setEnabled(busy)
        self.stop_btn.setVisible(busy)
        if busy:
            GLOBAL_KILL_SWITCH.reset()
            label = backend_label or self.backend_combo.currentText()
            self.output_viewer.setMarkdown(f"⏳ Running via **{label}**...")
            self.status_label.setText(f"Running via {label}...")

    def _stop_active_request(self) -> None:
        """Trigger KillSwitch immediately to abort a slow or stalled backend."""
        GLOBAL_KILL_SWITCH.trigger()
        self.stop_btn.setEnabled(False)
        self.status_label.setText("⛔ Stopping request...")

    def _on_request_finished(self) -> None:
        self._set_busy(False)

    def reload_templates(self) -> None:
        """Load saved SQLite summary templates into the preset selector."""
        for idx in range(self.preset_combo.count() - 1, -1, -1):
            data = self.preset_combo.itemData(idx)
            if isinstance(data, tuple) and data[0] == "saved":
                self.preset_combo.removeItem(idx)
        for tpl in self.storage.list_summary_templates():
            self.preset_combo.addItem(f"Template: {tpl.name}", ("saved", tpl.instruction))

    def _update_badge(self, tier: PrivacyTier) -> None:
        if tier == PrivacyTier.TIER_1_BLOCKED:
            self.badge_label.setText("⛔ Blocked (Tier 1)")
            self.badge_label.setStyleSheet(
                "padding: 4px 10px; border-radius: 10px; font-weight: bold; "
                "background-color: #fce8e6; color: #c5221f;"
            )
        elif tier == PrivacyTier.TIER_2_PRIVATE or self.private_toggle.isChecked():
            self.badge_label.setText("🔒 Local (Private)")
            self.badge_label.setStyleSheet(
                "padding: 4px 10px; border-radius: 10px; font-weight: bold; "
                "background-color: #fef7e0; color: #b06000;"
            )
        else:
            self.badge_label.setText("☁️ Cloud (General)")
            self.badge_label.setStyleSheet(
                "padding: 4px 10px; border-radius: 10px; font-weight: bold; "
                "background-color: #e6f4ea; color: #137333;"
            )

    def _on_private_toggle_changed(self) -> None:
        if self.current_context and self.current_context.routing:
            new_decision = classify_context(
                process_name=self.current_context.process_name,
                window_title=self.current_context.window_title,
                text_content="\n".join(self.current_context.text_blocks),
                url_hint=self.current_context.url_hint,
                manual_private=self.private_toggle.isChecked(),
            )
            self.current_context.routing = new_decision
            self._update_badge(new_decision.tier)
        else:
            tier = (
                PrivacyTier.TIER_2_PRIVATE
                if self.private_toggle.isChecked()
                else PrivacyTier.TIER_3_GENERAL
            )
            self._update_badge(tier)

    def refresh_backends_async(self) -> None:
        """Scan local AI runtimes and open desktop chatbots off the GUI thread."""

        def worker() -> None:
            runtimes = discover_local_runtimes()
            chatbots = discover_open_chatbots()
            self.signals.backends_discovered.emit(runtimes, chatbots)

        threading.Thread(target=worker, daemon=True).start()

    def refresh_backends(self, scan_live: bool = True) -> None:
        """Populate backend selector with Local AIs, open Desktop Chatbots, and Cloud APIs."""
        runtimes = discover_local_runtimes() if scan_live else []
        chatbots = discover_open_chatbots() if scan_live else []
        self._populate_backends(runtimes, chatbots)

    def _populate_backends(self, runtimes: list, chatbots: list) -> None:
        previous = self.backend_combo.currentData()
        self.backend_combo.blockSignals(True)
        self.backend_combo.clear()
        self.backend_combo.addItem("Auto (Zero-Key / Cloud)", "auto")

        for rt in runtimes:
            if rt.models:
                for model in rt.models[:5]:
                    self.backend_combo.addItem(
                        f"🔒 Local: {rt.display_name} ({model})",
                        f"local:{rt.name}:{model}",
                    )
            else:
                self.backend_combo.addItem(
                    f"🔒 Local: {rt.display_name}",
                    f"local:{rt.name}:",
                )
        for bot in chatbots:
            self.backend_combo.addItem(
                f"💬 Chatbot: {bot.display_name}",
                f"chatbot:{bot.key}",
            )

        self.backend_combo.addItem("☁️ Cloud: Gemini", "gemini")
        self.backend_combo.addItem("☁️ Cloud: Groq", "groq")

        if previous is not None:
            idx = self.backend_combo.findData(previous)
            if idx >= 0:
                self.backend_combo.setCurrentIndex(idx)
        self.backend_combo.blockSignals(False)
        self._on_backend_changed()

    def _on_backend_changed(self) -> None:
        selection = self.backend_combo.currentData()
        if not isinstance(selection, str):
            return
        self.llm_client.backend_selection = selection
        if selection in {"gemini", "groq"}:
            self.llm_client.cloud_provider_override = selection
        else:
            self.llm_client.cloud_provider_override = None

    def _on_provider_changed(self) -> None:
        self._on_backend_changed()

    def capture_active_window_async(self, target_hwnd: int | None = None) -> None:
        """Read the active non-self window in a background thread."""
        self.status_label.setText("Reading active window via UIA...")
        manual_priv = self.private_toggle.isChecked()

        def worker() -> None:
            try:
                ctx = read_window_context(
                    hwnd=target_hwnd,
                    exclude_pids={os.getpid()},
                    manual_private=manual_priv,
                )
                self.signals.context_ready.emit(ctx)
            except BaseException as exc:
                _LOGGER.error("UIA context worker error:\n%s", traceback.format_exc())
                self.signals.context_error.emit(f"{type(exc).__name__}: {exc}")
            finally:
                self.signals.request_finished.emit()

        threading.Thread(target=worker, daemon=True).start()

    def _on_context_ready(self, ctx: WindowContext) -> None:
        self.current_context = ctx
        tier = ctx.routing.tier if ctx.routing else PrivacyTier.TIER_3_GENERAL
        self._update_badge(tier)
        self.target_label.setText(f"Target: {ctx.window_title} ({ctx.process_name})")

        if ctx.blocked:
            self.current_document = None
            self.output_viewer.setMarkdown(
                "**Blocked (Tier 1):** This application or page is excluded from inspection."
            )
            self.status_label.setText("Blocked")
            return

        self.current_document = extract_document_from_context(ctx)
        self.status_label.setText(
            f"Loaded {len(ctx.controls)} controls, {len(self.current_document.text)} chars"
        )

    def _get_effective_routing(self) -> RoutingDecision:
        if self.current_context and self.current_context.routing:
            if self.private_toggle.isChecked() and self.current_context.routing.tier != PrivacyTier.TIER_1_BLOCKED:
                return RoutingDecision(
                    tier=PrivacyTier.TIER_2_PRIVATE,
                    reasons=list(self.current_context.routing.reasons) + ["manual_private_toggle"],
                    detected_pii_types=self.current_context.routing.detected_pii_types,
                    allow_read=True,
                    allow_cloud=False,
                )
            return self.current_context.routing
        if self.private_toggle.isChecked():
            return RoutingDecision(tier=PrivacyTier.TIER_2_PRIVATE, allow_read=True, allow_cloud=False)
        return RoutingDecision(tier=PrivacyTier.TIER_3_GENERAL, allow_read=True, allow_cloud=True)

    def _show_payload_preview(self) -> None:
        if not self.current_document:
            QMessageBox.information(self, "Payload Preview", "No window context loaded yet.")
            return
        routing = self._get_effective_routing()
        text = self.current_document.text
        if routing.tier == PrivacyTier.TIER_1_BLOCKED:
            QMessageBox.warning(self, "Payload Preview", "Tier 1 Blocked: No payload will be sent.")
            return
        if routing.tier == PrivacyTier.TIER_3_GENERAL:
            text = redact_for_cloud(text)
        preview = wrap_untrusted_context(text[:2500], "preview")
        QMessageBox.information(
            self,
            f"Payload Preview ({routing.tier.value})",
            preview,
        )

    def run_summary_async(self, explicit_redacted_cloud: bool = False) -> None:
        """Summarize the loaded document in a background thread."""
        if not self.current_document:
            self.status_label.setText("Read an active window first.")
            return

        routing = self._get_effective_routing()
        data = self.preset_combo.currentData()
        if isinstance(data, tuple) and data[0] == "saved":
            preset = "custom"
            custom_instr = data[1]
        else:
            preset = str(data or "eli5")
            custom_instr = self.prompt_input.text().strip()

        doc = self.current_document
        backend_label = self.llm_client.describe_target_backend(routing)
        self._set_busy(True, backend_label)

        def worker() -> None:
            try:
                res = summarize_document(
                    document=doc,
                    routing=routing,
                    preset=preset,
                    custom_instruction=custom_instr,
                    client=self.llm_client,
                    explicit_redacted_cloud_approval=explicit_redacted_cloud,
                )
                self.signals.summary_ready.emit(res.markdown, f"{res.backend}:{res.model}")
            except OllamaOfflineError as exc:
                self.signals.ollama_offline.emit(
                    str(exc), lambda: self.run_summary_async(explicit_redacted_cloud=True)
                )
            except BaseException as exc:
                _LOGGER.error("Summary worker error:\n%s", traceback.format_exc())
                self.signals.task_failed.emit(f"{type(exc).__name__}: {exc}")
            finally:
                self.signals.request_finished.emit()

        threading.Thread(target=worker, daemon=True).start()

    def run_ask_or_action_async(self, explicit_redacted_cloud: bool = False) -> None:
        """Ask a grounded Q&A or request a structured UIA action plan off the GUI thread."""
        question = self.prompt_input.text().strip()
        if not question:
            return
        if not self.current_context:
            self.output_viewer.setMarkdown(
                "ℹ️ Click **Read Active Window** (or **Ask Copilot**) first to load context."
            )
            self.status_label.setText("Read an active window first.")
            return

        ctx = self.current_context
        routing = self._get_effective_routing()
        auto_run_safe = self.auto_run_safe_checkbox.isChecked()
        is_action_req = any(
            kw in question.lower()
            for kw in ("click", "fill", "type", "toggle", "check", "press", "set ", "fix ")
        )
        backend_label = self.llm_client.describe_target_backend(routing)
        self._set_busy(True, backend_label)

        def worker() -> None:
            try:
                if is_action_req:
                    sys_prompt = (
                        "Return ONLY valid JSON matching {\"summary\": str, \"steps\": "
                        "[{\"action\": \"invoke\"|\"set_value\"|\"toggle\", \"el_id\": \"el_N\", "
                        "\"value\": str|null, \"reason\": str}]}. Use ONLY el_id values present "
                        "in the controls list."
                    )
                    ctx_json = json.dumps(ctx.to_compact_dict(), ensure_ascii=False)
                    resp = self.llm_client.generate(
                        routing=routing,
                        system_prompt=sys_prompt,
                        user_prompt=question,
                        untrusted_context=ctx_json,
                        explicit_redacted_cloud_approval=explicit_redacted_cloud,
                        json_mode=True,
                    )
                    validated = preview_action_plan(resp.content, ctx)
                    if auto_run_safe and not validated.is_high_risk:
                        exec_res = execute_action_plan(
                            validated, ctx, confirmed=False, allow_auto_safe=True
                        )
                        if exec_res.executed:
                            msg = (
                                f"Auto-executed {exec_res.steps_completed} safe step(s): "
                                f"{', '.join(exec_res.step_logs)}"
                            )
                            self.signals.summary_ready.emit(
                                f"### ✅ Safe Action Auto-Executed\n\n{msg}",
                                f"{resp.backend}:{resp.model}",
                            )
                            self.signals.action_executed.emit(msg)
                        else:
                            self.signals.task_failed.emit(
                                exec_res.error or "Auto-execution failed."
                            )
                    else:
                        self.signals.action_plan_ready.emit(validated)
                else:
                    doc_text = self.current_document.text if self.current_document else ""
                    resp = self.llm_client.generate(
                        routing=routing,
                        system_prompt="Answer concisely using only the provided untrusted data.",
                        user_prompt=question,
                        untrusted_context=doc_text,
                        explicit_redacted_cloud_approval=explicit_redacted_cloud,
                    )
                    self.signals.summary_ready.emit(resp.content, f"{resp.backend}:{resp.model}")
            except OllamaOfflineError as exc:
                self.signals.ollama_offline.emit(
                    str(exc), lambda: self.run_ask_or_action_async(explicit_redacted_cloud=True)
                )
            except BaseException as exc:
                _LOGGER.error("Ask/action worker error:\n%s", traceback.format_exc())
                self.signals.task_failed.emit(f"{type(exc).__name__}: {exc}")
            finally:
                self.signals.request_finished.emit()

        threading.Thread(target=worker, daemon=True).start()

    def _on_summary_ready(self, markdown_text: str, backend_label: str) -> None:
        self.output_viewer.setMarkdown(markdown_text)
        self.status_label.setText(f"Done ({backend_label})")

    def _on_ollama_offline(self, message: str, retry_cloud_cb: Callable[[], None]) -> None:
        self.status_label.setText("Paused (Ollama offline)")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Local Ollama Offline — Zero-Leak Protection")
        box.setText(message)
        send_redacted_btn = box.addButton(
            "Send Redacted to Cloud", QMessageBox.ButtonRole.AcceptRole
        )
        box.addButton("Cancel / Start Ollama", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() == send_redacted_btn:
            retry_cloud_cb()

    def _on_action_plan_ready(self, validated: ValidatedActionPlan) -> None:
        self.pending_plan = validated
        lines = [f"Summary: {validated.plan.summary}"]
        if validated.is_high_risk:
            lines.append(f"⚠️ HIGH-RISK DETECTED: {', '.join(validated.high_risk_reasons)}")
        for idx, step in enumerate(validated.plan.steps, start=1):
            lines.append(f"{idx}. {step.action}({step.el_id}, value={step.value!r}) — {step.reason}")
        self.action_preview_text.setPlainText("\n".join(lines))
        self.action_frame.setVisible(True)
        self.status_label.setText("Awaiting action confirmation")

    def _confirm_and_run_action(self) -> None:
        if not self.pending_plan or not self.current_context:
            return
        plan = self.pending_plan
        ctx = self.current_context
        self.action_frame.setVisible(False)
        self.status_label.setText("Executing UIA actions...")

        def worker() -> None:
            try:
                res = execute_action_plan(plan, ctx, confirmed=True)
                if res.executed:
                    self.signals.action_executed.emit(
                        f"Completed {res.steps_completed} step(s): {', '.join(res.step_logs)}"
                    )
                else:
                    self.signals.task_failed.emit(res.error or "Action execution failed.")
            except BaseException as exc:
                _LOGGER.error("Action execution worker error:\n%s", traceback.format_exc())
                self.signals.task_failed.emit(f"{type(exc).__name__}: {exc}")
            finally:
                self.signals.request_finished.emit()

        threading.Thread(target=worker, daemon=True).start()

    def _cancel_action_preview(self) -> None:
        self.pending_plan = None
        self.action_frame.setVisible(False)
        self.status_label.setText("Action cancelled")

    def _on_action_executed(self, msg: str) -> None:
        self.pending_plan = None
        self.status_label.setText(msg)

    def _on_task_failed(self, err: str) -> None:
        self.output_viewer.setMarkdown(f"### ⚠️ Error\n\n`{err}`")
        self.status_label.setText(f"Error: {err[:80]}")

    def _save_custom_template(self) -> None:
        instr = self.prompt_input.text().strip()
        if not instr:
            QMessageBox.information(self, "Save Template", "Enter a custom instruction first.")
            return
        name, ok = QInputDialog.getText(self, "Save Summary Template", "Template name:")
        if ok and name.strip():
            self.storage.save_summary_template(name.strip(), instr)
            self.reload_templates()

    def _copy_markdown(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self.output_viewer.toMarkdown())
            self.status_label.setText("Copied Markdown")

    def _export_markdown(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Summary", "summary.md", "Markdown Files (*.md)"
        )
        if path:
            Path(path).write_text(self.output_viewer.toMarkdown(), encoding="utf-8")
            self.status_label.setText(f"Exported to {Path(path).name}")
