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

    max_tree_depth: int = 10
    electron_max_tree_depth: int = 14
    max_nodes: int = 240
    max_text_chars: int = 12000
    max_doc_chars: int = 50000
    uia_timeout_seconds: float = 5.0


@dataclass(frozen=True)
class LLMConfig:
    """Default LLM provider settings for Tier 2 (Local) and Tier 3 (Cloud)."""

    cloud_provider: str = "gemini"  # "gemini" | "groq"
    gemini_model: str = "gemini-2.5-flash"
    groq_model: str = "llama-3.3-70b-versatile"
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "llama3.2"
    request_timeout_seconds: float = 25.0
    connect_timeout_seconds: float = 8.0
    read_timeout_seconds: float = 25.0
    write_timeout_seconds: float = 10.0
    pool_timeout_seconds: float = 8.0


DEFAULT_HOTKEYS = HotkeyConfig()
DEFAULT_UIA_LIMITS = UIALimits()
DEFAULT_LLM_CONFIG = LLMConfig()
