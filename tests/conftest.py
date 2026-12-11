"""Shared pytest fixtures for PyQt6-WebEngine tests."""

from __future__ import annotations

import sys
import pytest
from PyQt6.QtWidgets import QApplication


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    """Provide a single session-wide QApplication with non-empty argv for WebEngine."""
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv or ["copilot-test"])
    return app  # type: ignore[return-value]
