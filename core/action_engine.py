"""Safe UIA Action Engine with schema validation, re-verification, and Kill Switch."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import uiautomation as auto

from core.privacy_router import PrivacyTier
from core.safety import (
    GLOBAL_KILL_SWITCH,
    KillSwitch,
    ValidatedActionPlan,
    get_safe_logger,
    validate_action_plan,
)
from core.uia_reader import UIAControlNode, WindowContext

_LOGGER = get_safe_logger("copilot.action")


@dataclass(frozen=True)
class ActionExecutionResult:
    """Outcome of executing (or refusing) a validated UIA action plan."""

    executed: bool
    steps_completed: int
    aborted_by_kill_switch: bool = False
    requires_confirmation: bool = False
    error: str | None = None
    step_logs: list[str] = field(default_factory=list)


def preview_action_plan(raw_llm_json: str, context: WindowContext) -> ValidatedActionPlan:
    """Validate LLM action JSON against the current WindowContext controls."""
    if context.blocked or (
        context.routing is not None and context.routing.tier == PrivacyTier.TIER_1_BLOCKED
    ):
        raise PermissionError("Cannot plan or execute actions on a Tier 1 Blocked window.")

    control_names = {c.el_id: c.name for c in context.controls}
    return validate_action_plan(raw_llm_json, control_names)


def _find_matching_uia_control(
    window: auto.Control,
    target: UIAControlNode,
    max_nodes: int = 160,
) -> auto.Control | None:
    """Re-verify that the target control still exists with matching ControlType and Name."""
    queue: list[auto.Control] = [window]
    visited = 0
    while queue and visited < max_nodes:
        node = queue.pop(0)
        visited += 1
        ctype = str(getattr(node, "ControlTypeName", "") or "").strip()
        name = str(getattr(node, "Name", "") or "").strip()
        if ctype == target.control_type and name == target.name:
            return node
        try:
            queue.extend(node.GetChildren())
        except Exception:
            pass
    return None


def _execute_in_uia_thread(
    validated: ValidatedActionPlan,
    context: WindowContext,
    kill_switch: KillSwitch,
) -> ActionExecutionResult:
    """Run UIA control actions inside a dedicated COM-initialized worker thread."""
    controls_by_id = {c.el_id: c for c in context.controls}
    logs: list[str] = []
    completed = 0

    with auto.UIAutomationInitializerInThread():
        window = auto.ControlFromHandle(context.hwnd)
        if window is None:
            return ActionExecutionResult(
                executed=False,
                steps_completed=0,
                error="Target window handle no longer exists.",
            )

        for step in validated.plan.steps:
            if kill_switch.is_triggered():
                _LOGGER.warning("UIA action loop aborted by Emergency Kill Switch.")
                return ActionExecutionResult(
                    executed=False,
                    steps_completed=completed,
                    aborted_by_kill_switch=True,
                    error="Aborted by Emergency Kill Switch.",
                    step_logs=logs,
                )

            target_meta = controls_by_id.get(step.el_id)
            if target_meta is None:
                return ActionExecutionResult(
                    executed=False,
                    steps_completed=completed,
                    error=f"Element {step.el_id} missing from context.",
                    step_logs=logs,
                )

            if target_meta.is_password:
                return ActionExecutionResult(
                    executed=False,
                    steps_completed=completed,
                    error=f"Refused action on password field {step.el_id}.",
                    step_logs=logs,
                )

            ctrl = _find_matching_uia_control(window, target_meta)
            if ctrl is None:
                return ActionExecutionResult(
                    executed=False,
                    steps_completed=completed,
                    error=f"Re-verification failed for {step.el_id} ({target_meta.control_type}).",
                    step_logs=logs,
                )

            if step.action == "invoke":
                ctrl.GetInvokePattern().Invoke()
            elif step.action == "set_value":
                ctrl.GetValuePattern().SetValue(step.value or "")
            elif step.action == "toggle":
                ctrl.GetTogglePattern().Toggle()

            completed += 1
            logs.append(f"{step.action}({step.el_id})")

    return ActionExecutionResult(
        executed=True,
        steps_completed=completed,
        step_logs=logs,
    )


def execute_action_plan(
    validated: ValidatedActionPlan,
    context: WindowContext,
    confirmed: bool = False,
    allow_auto_safe: bool = False,
    kill_switch: KillSwitch = GLOBAL_KILL_SWITCH,
) -> ActionExecutionResult:
    """Execute a validated UIA action plan enforcing confirmation & high-risk rules."""
    if context.blocked or (
        context.routing is not None and context.routing.tier == PrivacyTier.TIER_1_BLOCKED
    ):
        raise PermissionError("Cannot execute actions on a Tier 1 Blocked window.")

    # High-risk actions ALWAYS require explicit human confirmation
    if validated.is_high_risk and not confirmed:
        return ActionExecutionResult(
            executed=False,
            steps_completed=0,
            requires_confirmation=True,
            error="High-risk action requires explicit human confirmation.",
        )

    if not confirmed and not allow_auto_safe:
        return ActionExecutionResult(
            executed=False,
            steps_completed=0,
            requires_confirmation=True,
            error="Action plan requires user confirmation.",
        )

    if kill_switch.is_triggered():
        return ActionExecutionResult(
            executed=False,
            steps_completed=0,
            aborted_by_kill_switch=True,
            error="Aborted by Emergency Kill Switch.",
        )

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="uia-action") as pool:
        future = pool.submit(_execute_in_uia_thread, validated, context, kill_switch)
        return future.result(timeout=15.0)
