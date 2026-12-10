"""Isolated simulated PyQt6 desktop chatbot window for UIA round-trip testing."""

from __future__ import annotations

import sys

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


def main() -> int:
    """Launch a simulated desktop AI chatbot with streaming UIA-readable output."""
    title = sys.argv[1] if len(sys.argv) > 1 else "Simulated ChatGPT Desktop"
    app = QApplication(sys.argv)
    win = QWidget()
    win.setWindowTitle(title)
    win.resize(440, 300)

    layout = QVBoxLayout(win)
    response_label = QLabel("Assistant ready.")
    response_label.setWordWrap(True)

    input_edit = QLineEdit()
    input_edit.setAccessibleName("Message Input")
    send_btn = QPushButton("Send")

    def on_send() -> None:
        prompt = input_edit.text().strip()
        if not prompt:
            return
        input_edit.clear()
        response_label.setText("Generating...")

        def step1() -> None:
            response_label.setText(f"Answer for [{prompt[:20]}]: Step 1...")

        def step2() -> None:
            response_label.setText("Final Answer: Toggle Dark Mode via el_2.")

        QTimer.singleShot(150, step1)
        QTimer.singleShot(350, step2)

    send_btn.clicked.connect(on_send)
    input_edit.returnPressed.connect(on_send)

    row = QHBoxLayout()
    row.addWidget(input_edit, stretch=1)
    row.addWidget(send_btn)

    layout.addWidget(response_label, stretch=1)
    layout.addLayout(row)
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
