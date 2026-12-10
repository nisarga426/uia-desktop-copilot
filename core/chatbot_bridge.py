"""Autonomous UIA bridge for open desktop AI chatbot apps (Zero-Key Tier 3)."""

from __future__ import annotations

import ctypes
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import uiautomation as auto

from core.privacy_router import PrivacyTier, RoutingDecision
from core.safety import (
    GLOBAL_KILL_SWITCH,
    KillSwitch,
    get_safe_logger,
    redact_for_cloud,
    wrap_untrusted_context,
)
from core.uia_reader import _get_process_name_from_pid

_LOGGER = get_safe_logger("copilot.chatbot_bridge")


class ChatbotPrivacyError(PermissionError):
    """Raised when Tier 1/2 content is blocked from cloud desktop chatbots."""


class ChatbotAbortedError(RuntimeError):
    """Raised when the Emergency Kill Switch aborts chatbot polling."""


@dataclass(frozen=True)
class ChatbotAdapter:
    """Process and title heuristics for a desktop AI chatbot application."""

    key: str
    display_name: str
    process_names: frozenset[str]
    title_keywords: tuple[str, ...]


@dataclass(frozen=True)
class DiscoveredChatbot:
    """An open desktop AI chatbot window available via UIA."""

    key: str
    display_name: str
    hwnd: int
    window_title: str
    process_name: str


CHATBOT_ADAPTERS: tuple[ChatbotAdapter, ...] = (
    ChatbotAdapter(
        key="chatgpt",
        display_name="ChatGPT Desktop",
        process_names=frozenset({"chatgpt.exe"}),
        title_keywords=("chatgpt",),
    ),
    ChatbotAdapter(
        key="claude",
        display_name="Claude Desktop",
        process_names=frozenset({"claude.exe"}),
        title_keywords=("claude",),
    ),
    ChatbotAdapter(
        key="copilot",
        display_name="Microsoft Copilot",
        process_names=frozenset({"copilot.exe", "msedgewebview2.exe"}),
        title_keywords=("copilot",),
    ),
)


def _match_adapter(process_name: str, window_title: str) -> ChatbotAdapter | None:
    proc = (process_name or "").lower()
    title = (window_title or "").lower()
    if "zero-screenshot windows ai copilot" in title:
        return None
    for adapter in CHATBOT_ADAPTERS:
        if proc in adapter.process_names and any(kw in title for kw in adapter.title_keywords):
            return adapter
        if proc in {"chatgpt.exe", "claude.exe"} and proc in adapter.process_names:
            return adapter
        if any(kw in title for kw in adapter.title_keywords) and proc != "python.exe":
            return adapter
    return None


def _discover_in_uia_thread(exclude_pids: set[int] | None) -> list[DiscoveredChatbot]:
    found: list[DiscoveredChatbot] = []
    seen_hwnds: set[int] = set()
    with auto.UIAutomationInitializerInThread():
        root = auto.GetRootControl()
        for child in root.GetChildren():
            pid = int(getattr(child, "ProcessId", 0) or 0)
            if exclude_pids and pid in exclude_pids:
                continue
            hwnd = int(getattr(child, "NativeWindowHandle", 0) or 0)
            if not hwnd or hwnd in seen_hwnds:
                continue
            title = str(getattr(child, "Name", "") or "").strip()
            if not title:
                continue
            proc_name = _get_process_name_from_pid(pid)
            adapter = _match_adapter(proc_name, title)
            if adapter is not None:
                seen_hwnds.add(hwnd)
                found.append(
                    DiscoveredChatbot(
                        key=adapter.key,
                        display_name=adapter.display_name,
                        hwnd=hwnd,
                        window_title=title,
                        process_name=proc_name,
                    )
                )
    return found


def discover_open_chatbots(exclude_pids: set[int] | None = None) -> list[DiscoveredChatbot]:
    """Scan open top-level windows for supported desktop AI chatbots."""
    pids = set(exclude_pids or set())
    pids.add(os.getpid())
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="uia-chatbot-scan") as pool:
        return pool.submit(_discover_in_uia_thread, pids).result(timeout=4.0)


def _walk_controls(window: auto.Control, max_nodes: int = 180) -> list[auto.Control]:
    """Bounded BFS traversal of UIA controls inside a chatbot window."""
    nodes: list[auto.Control] = []
    queue: list[auto.Control] = [window]
    while queue and len(nodes) < max_nodes:
        node = queue.pop(0)
        nodes.append(node)
        try:
            queue.extend(node.GetChildren())
        except Exception:
            pass
    return nodes


def _find_input_and_send(
    window: auto.Control,
) -> tuple[auto.Control | None, auto.Control | None]:
    """Locate the prompt input control and optional Send button."""
    nodes = _walk_controls(window)
    input_ctrl: auto.Control | None = None
    send_btn: auto.Control | None = None

    for node in nodes:
        ctype = str(getattr(node, "ControlTypeName", "") or "")
        name = str(getattr(node, "Name", "") or "").lower()
        is_enabled = bool(getattr(node, "IsEnabled", True))
        if not is_enabled:
            continue

        if ctype == "EditControl" and not bool(getattr(node, "IsPassword", False)):
            input_ctrl = node
        elif ctype == "DocumentControl" and input_ctrl is None:
            # Check if editable via ValuePattern
            try:
                vp = node.GetValuePattern()
                if vp is not None and not vp.IsReadOnly:
                    input_ctrl = node
            except Exception:
                pass
        elif ctype == "ButtonControl" and send_btn is None:
            if any(kw in name for kw in ("send", "submit", "ask")):
                send_btn = node

    return input_ctrl, send_btn


def _extract_chat_messages(window: auto.Control) -> list[str]:
    """Extract ordered non-empty message texts from the chatbot UIA tree."""
    messages: list[str] = []
    seen: set[str] = set()
    for node in _walk_controls(window):
        ctype = str(getattr(node, "ControlTypeName", "") or "")
        if ctype == "EditControl":
            try:
                vp = node.GetValuePattern()
                if vp is None or not vp.IsReadOnly:
                    continue
            except Exception:
                continue
        elif ctype not in {"TextControl", "DocumentControl", "ListItemControl"}:
            continue
        text = ""
        try:
            tp = node.GetTextPattern()
            if tp is not None:
                text = str(tp.DocumentRange.GetText(8000) or "").strip()
        except Exception:
            pass
        if not text:
            try:
                vp = node.GetValuePattern()
                if vp is not None and vp.Value:
                    text = str(vp.Value).strip()
            except Exception:
                pass
        if not text:
            text = str(getattr(node, "Name", "") or "").strip()

        if text and text not in seen:
            seen.add(text)
            messages.append(text)
    return messages


def _set_clipboard_text(text: str) -> None:
    """Copy text to the Windows clipboard using Win32 APIs (fallback for ValuePattern)."""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002

    data = (text + "\x00").encode("utf-16-le")
    h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not h_mem:
        return
    ptr = kernel32.GlobalLock(h_mem)
    if ptr:
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(h_mem)
    if user32.OpenClipboard(0):
        try:
            user32.EmptyClipboard()
            user32.SetClipboardData(CF_UNICODETEXT, h_mem)
        finally:
            user32.CloseClipboard()


def _inject_and_send(
    window: auto.Control,
    input_ctrl: auto.Control,
    send_btn: auto.Control | None,
    prompt: str,
) -> None:
    """Inject prompt via ValuePattern (or clipboard paste fallback) and trigger Send."""
    injected = False
    try:
        vp = input_ctrl.GetValuePattern()
        if vp is not None and not vp.IsReadOnly:
            vp.SetValue(prompt)
            injected = True
    except Exception:
        pass

    if not injected:
        try:
            input_ctrl.SetFocus()
            _set_clipboard_text(prompt)
            auto.SendKeys("{Ctrl}a{Ctrl}v")
            injected = True
        except Exception as exc:
            raise RuntimeError(f"Failed to inject prompt into chatbot input: {exc}") from exc

    if send_btn is not None:
        try:
            send_btn.GetInvokePattern().Invoke()
            return
        except Exception:
            pass

    try:
        input_ctrl.SetFocus()
    except Exception:
        window.SetFocus()
    auto.SendKeys("{Enter}")


def _restore_focus(hwnd: int | None) -> None:
    """Restore foreground focus to the user's original target window."""
    if not hwnd:
        return
    try:
        user32 = ctypes.windll.user32
        if user32.IsWindow(hwnd):
            user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


def _query_chatbot_in_uia_thread(
    app_name: str,
    safe_prompt: str,
    kill_switch: KillSwitch,
    timeout_s: float,
    stability_s: float,
    restore_hwnd: int | None,
    window_hwnd: int | None,
) -> str:
    """Execute the full automated UIA chatbot round-trip on a dedicated COM thread."""
    user32 = ctypes.windll.user32
    orig_hwnd = restore_hwnd or int(user32.GetForegroundWindow() or 0)

    with auto.UIAutomationInitializerInThread():
        target_hwnd = window_hwnd
        if target_hwnd is None:
            matches = [
                c
                for c in _discover_in_uia_thread({os.getpid()})
                if c.key == app_name.lower() or app_name.lower() in c.display_name.lower()
            ]
            if not matches:
                raise RuntimeError(f"No open desktop chatbot window found for '{app_name}'.")
            target_hwnd = matches[0].hwnd

        window = auto.ControlFromHandle(target_hwnd)
        if window is None:
            raise RuntimeError("Target chatbot window handle is no longer valid.")

        try:
            try:
                user32.SetForegroundWindow(target_hwnd)
            except Exception:
                pass

            input_ctrl, send_btn = _find_input_and_send(window)
            if input_ctrl is None:
                raise RuntimeError("Could not locate an editable input control in chatbot window.")

            baseline_msgs = set(_extract_chat_messages(window))
            _inject_and_send(window, input_ctrl, send_btn, safe_prompt)

            deadline = time.monotonic() + timeout_s
            last_candidate: str | None = None
            last_changed_at = time.monotonic()

            while time.monotonic() < deadline:
                if kill_switch.is_aborted():
                    _LOGGER.warning("Chatbot bridge polling aborted by Emergency Kill Switch.")
                    raise ChatbotAbortedError("Chatbot query aborted by Emergency Kill Switch.")

                current_msgs = _extract_chat_messages(window)
                new_msgs = [
                    m
                    for m in current_msgs
                    if m not in baseline_msgs and m != safe_prompt
                ]
                candidate = new_msgs[-1] if new_msgs else None

                now = time.monotonic()
                if candidate and candidate != last_candidate:
                    last_candidate = candidate
                    last_changed_at = now
                elif candidate and (now - last_changed_at) >= stability_s:
                    return candidate

                time.sleep(0.2)

            if last_candidate:
                return last_candidate
            raise TimeoutError(f"Timed out waiting for response from {app_name} after {timeout_s}s.")
        finally:
            _restore_focus(orig_hwnd)


def query_chatbot(
    app_name: str,
    prompt: str,
    routing: RoutingDecision,
    *,
    untrusted_context: str = "",
    kill_switch: KillSwitch = GLOBAL_KILL_SWITCH,
    timeout_s: float = 60.0,
    stability_s: float = 1.5,
    restore_hwnd: int | None = None,
    window_hwnd: int | None = None,
) -> str:
    """Query an open desktop cloud chatbot via UIA (strictly Tier 3 General only)."""
    if routing.tier != PrivacyTier.TIER_3_GENERAL or not routing.allow_cloud:
        raise ChatbotPrivacyError(
            f"Refused desktop chatbot '{app_name}' for {routing.tier.value} context."
        )

    safe_prompt = redact_for_cloud(prompt)
    if untrusted_context:
        safe_ctx = redact_for_cloud(untrusted_context)
        full_prompt = f"{safe_prompt}\n\n{wrap_untrusted_context(safe_ctx)}".strip()
    else:
        full_prompt = safe_prompt

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="uia-chatbot-query") as pool:
        future = pool.submit(
            _query_chatbot_in_uia_thread,
            app_name,
            full_prompt,
            kill_switch,
            timeout_s,
            stability_s,
            restore_hwnd,
            window_hwnd,
        )
        return future.result(timeout=timeout_s + 5.0)
