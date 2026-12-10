"""First-run onboarding wizard for API key setup (keyring) and Ollama check."""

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

from core.llm_client import get_api_key, is_ollama_running

_KEYRING_SERVICE = "windows-ai-copilot"


def needs_onboarding() -> bool:
    """Return True if neither Gemini nor Groq API key is configured yet."""
    return get_api_key("gemini") is None and get_api_key("groq") is None


class OnboardingDialog(QDialog):
    """Guides first-time users through the 3-tier privacy model and keyring setup."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Welcome — Zero-Screenshot Windows AI Copilot")
        self.resize(480, 320)

        layout = QVBoxLayout(self)
        intro = QLabel(
            "<b>How Your Privacy Is Protected (Zero-Screenshot Policy)</b><br>"
            "• <b>Tier 1 (Blocked):</b> Password managers, banking tabs & password fields are never read.<br>"
            "• <b>Tier 2 (Private):</b> Messaging, email & PII stay strictly on-device via Ollama.<br>"
            "• <b>Tier 3 (General):</b> Public tasks use your configured Cloud LLM with PII redaction."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        form = QFormLayout()
        self.provider_combo = QComboBox()
        self.provider_combo.addItems(["gemini", "groq"])
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("Stored securely in Windows Credential Manager")

        form.addRow("Cloud Provider (Tier 3):", self.provider_combo)
        form.addRow("Cloud API Key:", self.api_key_edit)
        layout.addLayout(form)

        self.ollama_status_label = QLabel("Local Ollama (127.0.0.1:11434): Not checked")
        check_ollama_btn = QPushButton("Check Local Ollama")
        check_ollama_btn.clicked.connect(self._check_ollama)

        ollama_row = QHBoxLayout()
        ollama_row.addWidget(self.ollama_status_label, stretch=1)
        ollama_row.addWidget(check_ollama_btn)
        layout.addLayout(ollama_row)

        btn_row = QHBoxLayout()
        save_btn = QPushButton("Save & Continue")
        skip_btn = QPushButton("Skip for Now (Local Only)")
        save_btn.clicked.connect(self._save_and_accept)
        skip_btn.clicked.connect(self.accept)
        btn_row.addStretch()
        btn_row.addWidget(skip_btn)
        btn_row.addWidget(save_btn)
        layout.addLayout(btn_row)

    def _check_ollama(self) -> None:
        running = is_ollama_running()
        if running:
            self.ollama_status_label.setText("Local Ollama (127.0.0.1:11434): ✅ Running")
        else:
            self.ollama_status_label.setText("Local Ollama (127.0.0.1:11434): ⚠️ Offline")

    def _save_and_accept(self) -> None:
        provider = self.provider_combo.currentText()
        key = self.api_key_edit.text().strip()
        if not key:
            QMessageBox.warning(self, "API Key", "Enter an API key or click Skip for Now.")
            return
        keyring.set_password(_KEYRING_SERVICE, f"{provider}_api_key", key)
        os.environ["CLOUD_LLM_PROVIDER"] = provider
        self.accept()
