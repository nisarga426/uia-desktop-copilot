"""Application configuration, non-conflicting hotkeys, and UIA limits."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

BASE_DIR: Path = Path(__file__).resolve().parent.parent
CONFIG_DIR: Path = BASE_DIR / "config"
EXCLUDED_APPS_PATH: Path = CONFIG_DIR / "excluded_apps.json"
PRIVATE_APPS_PATH: Path = CONFIG_DIR / "private_apps.json"


@dataclass(frozen=True)
class HotkeyConfig:
    """Configurable global hotkeys avoiding Windows-reserved shortcuts."""

    summon_overlay: str = "<ctrl>+<alt>+<space>"
    toggle_private_mode: str = "<ctrl>+<alt>+p"
    emergency_kill_switch: str = "<ctrl>+<alt>+<backspace>"


@dataclass(frozen=True)
class UIALimits:
    """Pruning bounds to keep UIA JSON compact and latency low."""

    max_tree_depth: int = 6
    max_nodes: int = 120
    max_text_chars: int = 12000
    max_doc_chars: int = 50000
    uia_timeout_seconds: float = 5.0


DEFAULT_HOTKEYS = HotkeyConfig()
DEFAULT_UIA_LIMITS = UIALimits()
