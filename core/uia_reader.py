"""Zero-screenshot Windows UI Automation (UIA) context reader.

Runs all UIA calls in a dedicated worker thread initialized with COM STA
(`uiautomation.UIAutomationInitializerInThread`) so the main/UI thread never
blocks or encounters COM threading errors.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import uiautomation as auto

from config.settings import DEFAULT_UIA_LIMITS, EXCLUDED_APPS_PATH, PRIVATE_APPS_PATH, UIALimits
from core.privacy_router import PrivacyTier, RoutingDecision, classify_context, classify_metadata

REDACTED_PASSWORD = "[REDACTED_PASSWORD]"

_INTERACTIVE_CONTROL_TYPES = {
    "ButtonControl",
    "CheckBoxControl",
    "ComboBoxControl",
    "EditControl",
    "HyperlinkControl",
    "ListItemControl",
    "MenuItemControl",
    "RadioButtonControl",
    "TabItemControl",
    "DocumentControl",
}

_TEXT_CONTROL_TYPES = {
    "TextControl",
    "DocumentControl",
    "EditControl",
    "PaneControl",
    "GroupControl",
    "CustomControl",
    "ListItemControl",
}

_ELECTRON_CHROMIUM_PROCESSES = frozenset(
    {
        "antigravity.exe",
        "chrome.exe",
        "msedge.exe",
        "code.exe",
        "electron.exe",
        "slack.exe",
        "discord.exe",
        "teams.exe",
        "ms-teams.exe",
        "notion.exe",
        "obsidian.exe",
    }
)


@dataclass
class UIAControlNode:
    """Compact representation of an interactive or text-bearing UIA control."""

    el_id: str
    control_type: str
    name: str
    value: str | None = None
    is_enabled: bool = True
    is_password: bool = False
    toggle_state: str | None = None


@dataclass
class WindowContext:
    """Pruned, zero-screenshot representation of a Windows application window."""

    hwnd: int
    process_name: str
    window_title: str
    bounding_rect: dict[str, int] = field(default_factory=dict)
    url_hint: str | None = None
    blocked: bool = False
    routing: RoutingDecision | None = None
    controls: list[UIAControlNode] = field(default_factory=list)
    text_blocks: list[str] = field(default_factory=list)

    def to_compact_dict(self) -> dict[str, Any]:
        """Serialize to a compact dictionary suitable for LLM JSON prompts."""
        return {
            "hwnd": self.hwnd,
            "process_name": self.process_name,
            "window_title": self.window_title,
            "bounding_rect": self.bounding_rect,
            "url_hint": self.url_hint,
            "blocked": self.blocked,
            "tier": self.routing.tier.value if self.routing else None,
            "controls": [asdict(c) for c in self.controls],
            "text_blocks": self.text_blocks,
        }


def _get_process_name_from_pid(pid: int) -> str:
    """Resolve an executable name from a Windows process ID using Win32 APIs."""
    if not pid:
        return ""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf_size = ctypes.wintypes.DWORD(260)
        buf = ctypes.create_unicode_buffer(260)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_size)):
            return Path(buf.value).name.lower()
    finally:
        kernel32.CloseHandle(handle)
    return ""


def _safe_str(value: Any, max_len: int = 500) -> str:
    """Normalize and truncate UIA string properties."""
    if value is None:
        return ""
    text = str(value).strip()
    if len(text) > max_len:
        return text[:max_len] + "..."
    return text


def get_non_chrome_char_count(context: WindowContext) -> int:
    """Return total character count of extracted text blocks excluding window title chrome."""
    title_norm = (context.window_title or "").strip()
    total = 0
    for block in context.text_blocks:
        cleaned = block.strip()
        if cleaned and cleaned != title_norm:
            total += len(cleaned)
    return total


def _read_legacy_iaccessible_text(control: auto.Control) -> str | None:
    """Fallback text extraction via LegacyIAccessibilityPattern for Electron/custom controls."""
    try:
        lp = control.GetLegacyIAccessiblePattern()
        if lp is None:
            return None
        for attr in ("Value", "Description", "Name"):
            raw = getattr(lp, attr, None)
            if raw:
                cleaned = _safe_str(raw, max_len=2000)
                if cleaned:
                    return cleaned
    except Exception:
        return None
    return None


def _read_control_value(
    control: auto.Control,
    is_password: bool,
    max_chars: int = 4000,
) -> str | None:
    """Safely extract control value/text, redacting password fields immediately."""
    if is_password:
        return REDACTED_PASSWORD

    try:
        vp = control.GetValuePattern()
        if vp is not None:
            val = vp.Value
            if val is not None:
                cleaned = _safe_str(val, max_len=min(2000, max_chars))
                if cleaned:
                    return cleaned
    except Exception:
        pass

    try:
        tp = control.GetTextPattern()
        if tp is not None:
            doc_text = tp.DocumentRange.GetText(-1)
            if doc_text:
                return _safe_str(doc_text, max_len=max_chars)
    except Exception:
        pass

    return _read_legacy_iaccessible_text(control)


def _read_toggle_state(control: auto.Control) -> str | None:
    """Read TogglePattern state if supported."""
    try:
        tp = control.GetTogglePattern()
        if tp is not None:
            state = tp.ToggleState
            return {0: "Off", 1: "On", 2: "Indeterminate"}.get(state, str(state))
    except Exception:
        return None
    return None


def _is_password_control(control: auto.Control) -> bool:
    """Return True if UIA reports IsPassword=true."""
    try:
        return bool(control.IsPassword)
    except Exception:
        return False


_IGNORED_SHELL_CLASSES = frozenset(
    {"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW"}
)


def get_foreground_window_metadata(
    exclude_pids: set[int] | None = None,
    exclude_hwnds: set[int] | None = None,
) -> tuple[int, str, str] | None:
    """Return (hwnd, process_name, window_title) for the active non-excluded window.

    Uses pure Win32 APIs (no UIA tree walk) so lightweight polling never touches
    or records application contents.
    """
    user32 = ctypes.windll.user32
    fg = int(user32.GetForegroundWindow() or 0)
    if not fg:
        return None
    if exclude_hwnds and fg in exclude_hwnds:
        return None

    proc_id = ctypes.wintypes.DWORD()
    user32.GetWindowThreadProcessId(fg, ctypes.byref(proc_id))
    pid = int(proc_id.value)
    if exclude_pids and pid in exclude_pids:
        return None

    cls_buf = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(fg, cls_buf, 128)
    if cls_buf.value in _IGNORED_SHELL_CLASSES:
        return None

    length = user32.GetWindowTextLengthW(fg)
    title_buf = ctypes.create_unicode_buffer(max(1, length + 1))
    user32.GetWindowTextW(fg, title_buf, len(title_buf))
    title = title_buf.value.strip()
    if not title or title.lower() == "taskbar":
        return None

    proc_name = _get_process_name_from_pid(pid)
    return fg, proc_name, title


def _find_target_window(
    hwnd: int | None = None,
    exclude_pids: set[int] | None = None,
) -> auto.Control | None:
    """Locate either a specific HWND or the foreground non-excluded window."""
    if hwnd is not None:
        ctrl = auto.ControlFromHandle(hwnd)
        return ctrl

    fg = auto.GetForegroundWindow()
    if fg:
        fg_ctrl = auto.ControlFromHandle(fg)
        if fg_ctrl:
            pid = getattr(fg_ctrl, "ProcessId", 0)
            cls_name = _safe_str(getattr(fg_ctrl, "ClassName", ""))
            if (not exclude_pids or pid not in exclude_pids) and cls_name not in _IGNORED_SHELL_CLASSES:
                return fg_ctrl

    # Fallback: walk top-level windows if foreground belongs to excluded PID (e.g. our overlay)
    root = auto.GetRootControl()
    for child in root.GetChildren():
        pid = getattr(child, "ProcessId", 0)
        if exclude_pids and pid in exclude_pids:
            continue
        cls_name = _safe_str(getattr(child, "ClassName", ""))
        name = _safe_str(getattr(child, "Name", ""))
        if cls_name in _IGNORED_SHELL_CLASSES:
            continue
        if name and name.lower() != "taskbar":
            return child
    return None


def _inspect_in_uia_thread(
    hwnd: int | None,
    exclude_pids: set[int] | None,
    manual_private: bool,
    limits: UIALimits,
    excluded_path: Path,
    private_path: Path,
) -> WindowContext:
    """Execute UIA inspection inside a dedicated COM-initialized worker thread."""
    with auto.UIAutomationInitializerInThread():
        window = _find_target_window(hwnd=hwnd, exclude_pids=exclude_pids)
        if window is None:
            raise RuntimeError("No target window found for UIA inspection.")

        target_hwnd = int(getattr(window, "NativeWindowHandle", 0) or 0)
        pid = int(getattr(window, "ProcessId", 0) or 0)
        process_name = _get_process_name_from_pid(pid)
        window_title = _safe_str(getattr(window, "Name", ""), max_len=300)

        rect_obj = getattr(window, "BoundingRectangle", None)
        bounding_rect = (
            {
                "left": int(rect_obj.left),
                "top": int(rect_obj.top),
                "right": int(rect_obj.right),
                "bottom": int(rect_obj.bottom),
            }
            if rect_obj is not None
            else {}
        )

        # Tier 1 check BEFORE walking child controls
        meta_decision = classify_metadata(
            process_name=process_name,
            window_title=window_title,
            excluded_path=excluded_path,
            private_path=private_path,
        )
        if not meta_decision.allow_read:
            return WindowContext(
                hwnd=target_hwnd,
                process_name=process_name,
                window_title=window_title,
                bounding_rect=bounding_rect,
                blocked=True,
                routing=meta_decision,
            )

        controls: list[UIAControlNode] = []
        text_blocks: list[str] = []
        seen_text: set[str] = set()
        url_hint: str | None = None
        total_text_len = 0
        el_counter = 0

        # Breadth-first / bounded-depth traversal (deeper for Electron/Chromium)
        depth_limit = (
            limits.electron_max_tree_depth
            if process_name in _ELECTRON_CHROMIUM_PROCESSES
            else limits.max_tree_depth
        )
        queue: list[tuple[auto.Control, int]] = [(window, 0)]
        visited = 0

        while queue and visited < limits.max_nodes:
            node, depth = queue.pop(0)
            visited += 1

            ctrl_type = _safe_str(getattr(node, "ControlTypeName", ""), max_len=80)
            name = _safe_str(getattr(node, "Name", ""), max_len=300)
            is_pwd = _is_password_control(node)
            is_enabled = bool(getattr(node, "IsEnabled", True))

            val = _read_control_value(node, is_password=is_pwd, max_chars=limits.max_text_chars)
            toggle_state = _read_toggle_state(node) if ctrl_type == "CheckBoxControl" else None

            # Capture browser address bar URL hint without treating it as instructions
            if (
                url_hint is None
                and ctrl_type == "EditControl"
                and ("address" in name.lower() or "url" in name.lower())
                and val
                and val != REDACTED_PASSWORD
            ):
                url_hint = val

            if ctrl_type in _INTERACTIVE_CONTROL_TYPES and (name or val is not None):
                el_counter += 1
                controls.append(
                    UIAControlNode(
                        el_id=f"el_{el_counter}",
                        control_type=ctrl_type,
                        name=name,
                        value=val,
                        is_enabled=is_enabled,
                        is_password=is_pwd,
                        toggle_state=toggle_state,
                    )
                )

            if not is_pwd and ctrl_type in _TEXT_CONTROL_TYPES:
                candidate_text = val if val else name
                if (
                    candidate_text
                    and candidate_text not in seen_text
                    and total_text_len < limits.max_text_chars
                ):
                    seen_text.add(candidate_text)
                    remaining = limits.max_text_chars - total_text_len
                    clipped = candidate_text[:remaining]
                    text_blocks.append(clipped)
                    total_text_len += len(clipped)

            if depth < depth_limit:
                try:
                    for child in node.GetChildren():
                        queue.append((child, depth + 1))
                except Exception:
                    pass

        joined_text = "\n".join(text_blocks)
        final_decision = classify_context(
            process_name=process_name,
            window_title=window_title,
            text_content=joined_text,
            url_hint=url_hint,
            manual_private=manual_private,
            excluded_path=excluded_path,
            private_path=private_path,
        )

        if final_decision.tier == PrivacyTier.TIER_1_BLOCKED:
            return WindowContext(
                hwnd=target_hwnd,
                process_name=process_name,
                window_title=window_title,
                bounding_rect=bounding_rect,
                url_hint=url_hint,
                blocked=True,
                routing=final_decision,
            )

        return WindowContext(
            hwnd=target_hwnd,
            process_name=process_name,
            window_title=window_title,
            bounding_rect=bounding_rect,
            url_hint=url_hint,
            blocked=False,
            routing=final_decision,
            controls=controls,
            text_blocks=text_blocks,
        )


def read_window_context(
    hwnd: int | None = None,
    exclude_pids: set[int] | None = None,
    manual_private: bool = False,
    limits: UIALimits = DEFAULT_UIA_LIMITS,
    excluded_path: Path = EXCLUDED_APPS_PATH,
    private_path: Path = PRIVATE_APPS_PATH,
) -> WindowContext:
    """Public entry point: inspect a window on a dedicated UIA COM thread."""
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="uia-reader") as pool:
        future = pool.submit(
            _inspect_in_uia_thread,
            hwnd,
            exclude_pids,
            manual_private,
            limits,
            excluded_path,
            private_path,
        )
        return future.result(timeout=limits.uia_timeout_seconds)
