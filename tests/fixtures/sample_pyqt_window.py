"""Isolated PyQt6 test window for safe UIA verification."""

from __future__ import annotations

import sys
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


def main() -> int:
    """Launch a small PyQt6 window with known controls including a password field."""
    title = sys.argv[1] if len(sys.argv) > 1 else "Copilot UIA Test Window"
    app = QApplication(sys.argv)
    win = QWidget()
    win.setWindowTitle(title)
    win.resize(420, 260)

    layout = QVBoxLayout()
    label = QLabel("Welcome to the isolated UIA test target.")
    normal_edit = QLineEdit()
    normal_edit.setAccessibleName("Username Field")
    normal_edit.setText("alice_demo")

    pwd_edit = QLineEdit()
    pwd_edit.setAccessibleName("Password Field")
    pwd_edit.setEchoMode(QLineEdit.EchoMode.Password)
    pwd_edit.setText("SuperSecret123!")

    checkbox = QCheckBox("Enable feature")
    button = QPushButton("Submit Test")

    layout.addWidget(label)
    layout.addWidget(normal_edit)
    layout.addWidget(pwd_edit)
    layout.addWidget(checkbox)
    layout.addWidget(button)
    win.setLayout(layout)
    win.show()

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
