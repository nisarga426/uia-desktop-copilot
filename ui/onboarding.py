"""First-run onboarding wizard supporting Zero-Key Local/Chatbot mode & optional keyring setup."""

from __future__ import annotations

import os

import keyring
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.chatbot_bridge import discover_open_chatbots
from core.llm_client import get_api_key
from core.local_discovery import discover_local_runtimes

_KEYRING_SERVICE = "windows-ai-copilot"


def needs_onboarding() -> bool:
    """Return True only if neither a Cloud API key nor any local AI runtime is available."""
    if get_api_key("gemini") is not None or get_api_key("groq") is not None:
        return False
    if discover_local_runtimes():
        return False
    return True


class OnboardingDialog(QDialog):
    """Guides first-time users through Zero-Key Local/Chatbot mode or optional keyring setup."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Welcome — Zero-Screenshot Windows AI Copilot")
        self.resize(520, 360)

        layout = QVBoxLayout(self)
        intro = QLabel(
            "<b>How Your Privacy Is Protected (Zero-Screenshot Policy)</b><br>"
            "• <b>Tier 1 (Blocked):</b> Password managers, banking tabs & password fields are never read.<br>"
            "• <b>Tier 2 (Private):</b> Messaging, email & PII stay strictly on-device via local AI.<br>"
            "• <b>Tier 3 (General):</b> Uses Local AI, open Desktop Chatbots, or optional Cloud APIs.<br><br>"
            "<i>No API key is required if you run Ollama, LM Studio, Jan, GPT4All, or a Desktop Chatbot.</i>"
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.discovery_label = QLabel("Local AI & Desktop Chatbots: Click Scan to detect")
        self.discovery_label.setWordWrap(True)
        scan_btn = QPushButton("Scan Local AI & Chatbots")
        scan_btn.clicked.connect(self._scan_zero_key_backends)

        scan_row = QHBoxLayout()
        scan_row.addWidget(self.discovery_label, stretch=1)
        scan_row.addWidget(scan_btn)
        layout.addLayout(scan_row)

        form = QFormLayout()
        self.provider_combo = QComboBox()
        self.provider_combo.addItems(["gemini", "groq"])
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("Optional: stored in Windows Credential Manager")

        form.addRow("Optional Cloud Provider:", self.provider_combo)
        form.addRow("Optional Cloud API Key:", self.api_key_edit)
        layout.addLayout(form)

        btn_row = QHBoxLayout()
        zero_key_btn = QPushButton("Continue with Zero-Key Mode")
        save_btn = QPushButton("Save Key & Continue")
        zero_key_btn.clicked.connect(self.accept)
        save_btn.clicked.connect(self._save_and_accept)
        btn_row.addStretch()
        btn_row.addWidget(zero_key_btn)
        btn_row.addWidget(save_btn)
        layout.addLayout(btn_row)

    def _scan_zero_key_backends(self) -> None:
        runtimes = discover_local_runtimes()
        chatbots = discover_open_chatbots()
        parts: list[str] = []
        if runtimes:
            parts.append("Local: " + ", ".join(f"{r.display_name} ({len(r.models)} models)" for r in runtimes))
        if chatbots:
            parts.append("Chatbots: " + ", ".join(c.display_name for c in chatbots))
        if parts:
            self.discovery_label.setText("✅ Detected — " + " | ".join(parts))
        else:
            self.discovery_label.setText("⚠️ No local runtime or chatbot detected yet (you can start one anytime).")

    def _save_and_accept(self) -> None:
        provider = self.provider_combo.currentText()
        key = self.api_key_edit.text().strip()
        if not key:
            QMessageBox.information(
                self,
                "Zero-Key Mode",
                "No API key entered — continuing in Zero-Key Local/Chatbot mode.",
            )
            self.accept()
            return
        keyring.set_password(_KEYRING_SERVICE, f"{provider}_api_key", key)
        os.environ["CLOUD_LLM_PROVIDER"] = provider
        self.accept()
