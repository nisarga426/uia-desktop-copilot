"""Safe UIA integration tests against isolated test windows (never user apps)."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import subprocess
import sys
import time
from pathlib import Path

import pytest

from core.privacy_router import PrivacyTier
from core.uia_reader import REDACTED_PASSWORD, read_window_context


def _find_hwnd_for_pid(pid: int, timeout: float = 8.0) -> int | None:
    """Wait for a visible top-level window belonging to `pid`."""
    user32 = ctypes.windll.user32
    found_hwnds: list[int] = []

    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)

    def callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        proc_id = ctypes.wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(proc_id))
        if proc_id.value == pid:
            found_hwnds.append(hwnd)
            return False
        return True

    deadline = time.time() + timeout
    while time.time() < deadline:
        found_hwnds.clear()
        user32.EnumWindows(EnumWindowsProc(callback), 0)
        if found_hwnds:
            return found_hwnds[0]
        time.sleep(0.2)
    return None


def _find_hwnd_by_title(title: str, timeout: float = 10.0) -> int | None:
    """Wait for a visible top-level window matching the exact title."""
    user32 = ctypes.windll.user32
    deadline = time.time() + timeout
    while time.time() < deadline:
        hwnd = user32.FindWindowW(None, title)
        if hwnd and user32.IsWindowVisible(hwnd):
            return int(hwnd)
        time.sleep(0.2)
    return None


def test_uia_reads_isolated_notepad_window(tmp_path: Path) -> None:
    note_file = tmp_path / "copilot_uia_note.txt"
    note_file.write_text("Zero-screenshot UIA test content.", encoding="utf-8")
    proc = subprocess.Popen(["notepad.exe", str(note_file)])
    try:
        hwnd = _find_hwnd_for_pid(proc.pid)
        if hwnd is None:
            pytest.skip("No visible GUI desktop session available for Notepad test.")

        time.sleep(0.6)
        ctx = read_window_context(hwnd=hwnd)
        assert ctx.blocked is False
        assert ctx.routing is not None
        assert ctx.routing.tier == PrivacyTier.TIER_3_GENERAL
        assert "notepad" in ctx.window_title.lower() or "copilot_uia_note" in ctx.window_title.lower()
    finally:
        if "hwnd" in locals() and hwnd:
            ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)
        proc.terminate()
        proc.wait(timeout=5)


def test_uia_reads_isolated_pyqt_window_and_redacts_password() -> None:
    title = "Copilot UIA Test Window"
    fixture = Path(__file__).parent / "fixtures" / "sample_pyqt_window.py"
    proc = subprocess.Popen([sys.executable, str(fixture), title])
    try:
        hwnd = _find_hwnd_by_title(title)
        if hwnd is None:
            pytest.skip("No visible GUI desktop session available for PyQt6 test window.")

        time.sleep(0.5)
        ctx = read_window_context(hwnd=hwnd)

        assert ctx.blocked is False
        assert ctx.window_title == "Copilot UIA Test Window"
        assert ctx.routing is not None
        assert ctx.routing.tier == PrivacyTier.TIER_3_GENERAL

        # Verify normal text & controls are captured
        serialized = str(ctx.to_compact_dict())
        assert "Submit Test" in serialized
        assert "Enable feature" in serialized

        # Verify password secret is NEVER exposed
        assert "SuperSecret123!" not in serialized
        password_nodes = [c for c in ctx.controls if c.is_password]
        assert len(password_nodes) >= 1
        for pnode in password_nodes:
            assert pnode.value == REDACTED_PASSWORD
    finally:
        if "hwnd" in locals() and hwnd:
            ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)
        proc.terminate()
        proc.wait(timeout=5)


def test_uia_blocks_tier1_title_without_reading_controls() -> None:
    title = "Bitwarden Password Manager"
    fixture = Path(__file__).parent / "fixtures" / "sample_pyqt_window.py"
    proc = subprocess.Popen([sys.executable, str(fixture), title])
    try:
        hwnd = _find_hwnd_by_title(title)
        if hwnd is None:
            pytest.skip("No visible GUI desktop session available for PyQt6 test window.")

        time.sleep(0.4)
        ctx = read_window_context(hwnd=hwnd)

        assert ctx.blocked is True
        assert ctx.routing is not None
        assert ctx.routing.tier == PrivacyTier.TIER_1_BLOCKED
        assert ctx.controls == []
        assert ctx.text_blocks == []
    finally:
        if "hwnd" in locals() and hwnd:
            ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)
        proc.terminate()
        proc.wait(timeout=5)
