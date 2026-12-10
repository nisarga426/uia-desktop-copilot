"""Proactive task scheduler with two-mode safety policy and OS guards."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from apscheduler.schedulers.background import BackgroundScheduler

from core.safety import get_safe_logger
from db.storage import DatabaseStorage, ScheduledTaskRecord

_LOGGER = get_safe_logger("copilot.scheduler")


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.wintypes.UINT),
        ("dwTime", ctypes.wintypes.DWORD),
    ]


def is_workstation_locked() -> bool:
    """Detect Windows lock screen via OpenInputDesktop."""
    user32 = ctypes.windll.user32
    DESKTOP_READOBJECTS = 0x0001
    h_desktop = user32.OpenInputDesktop(0, False, DESKTOP_READOBJECTS)
    if not h_desktop:
        return True
    try:
        return False
    finally:
        user32.CloseDesktop(h_desktop)


def get_idle_seconds() -> float:
    """Return seconds since the last user keyboard/mouse input via GetLastInputInfo."""
    lii = _LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
        return 0.0
    tick_ms = ctypes.windll.kernel32.GetTickCount()
    elapsed_ms = (tick_ms - lii.dwTime) & 0xFFFFFFFF
    return elapsed_ms / 1000.0


@dataclass(frozen=True)
class TaskRunOutcome:
    """Result returned by a task execution callback."""

    success: bool
    is_high_risk: bool = False
    summary: str = ""
    error: str | None = None


TaskRunner = Callable[[ScheduledTaskRecord], TaskRunOutcome]
TaskCallback = Callable[[ScheduledTaskRecord], None]


class ProactiveScheduler:
    """APScheduler + SQLite state machine for scheduled desktop tasks."""

    def __init__(
        self,
        storage: DatabaseStorage,
        task_runner: TaskRunner | None = None,
        on_preflight: TaskCallback | None = None,
        on_waiting_approval: TaskCallback | None = None,
        on_pending_unlock: TaskCallback | None = None,
        min_idle_seconds: float = 3.0,
    ) -> None:
        self.storage = storage
        self.task_runner = task_runner
        self.on_preflight = on_preflight
        self.on_waiting_approval = on_waiting_approval
        self.on_pending_unlock = on_pending_unlock
        self.min_idle_seconds = min_idle_seconds
        self._scheduler = BackgroundScheduler(timezone="UTC")
        self._started = False

    def start(self) -> None:
        """Start the background scheduler and periodic stale-task expiry job."""
        if not self._started:
            self._scheduler.add_job(
                self.expire_stale_waiting_tasks,
                "interval",
                minutes=15,
                id="expire_stale_waiting_tasks",
                replace_existing=True,
            )
            self._scheduler.start()
            self._started = True

    def shutdown(self) -> None:
        """Stop the background scheduler cleanly."""
        if self._started:
            self._scheduler.shutdown(wait=False)
            self._started = False

    def schedule_task(
        self,
        instruction: str,
        target_app: str,
        scheduled_time: datetime,
        warn_before_minutes: int = 3,
        execution_mode: str = "wait_for_approval",
        privacy_override: str = "auto",
        expire_waiting_after_hours: int = 24,
    ) -> ScheduledTaskRecord:
        """Persist a new scheduled task and register its pre-flight & run triggers."""
        if scheduled_time.tzinfo is None:
            scheduled_time = scheduled_time.replace(tzinfo=timezone.utc)

        record = self.storage.create_task(
            instruction=instruction,
            target_app=target_app,
            scheduled_time=scheduled_time.isoformat(),
            warn_before_minutes=warn_before_minutes,
            execution_mode=execution_mode,
            privacy_override=privacy_override,
            expire_waiting_after_hours=expire_waiting_after_hours,
        )
        self._register_jobs(record, scheduled_time)
        return record

    def _register_jobs(self, record: ScheduledTaskRecord, run_at: datetime) -> None:
        if not self._started:
            return
        preflight_at = run_at - timedelta(minutes=record.warn_before_minutes)
        now = datetime.now(timezone.utc)
        if preflight_at > now:
            self._scheduler.add_job(
                self.trigger_preflight,
                "date",
                run_date=preflight_at,
                args=[record.id],
                id=f"preflight_{record.id}",
                replace_existing=True,
            )
        self._scheduler.add_job(
            self.handle_scheduled_due,
            "date",
            run_date=run_at,
            args=[record.id],
            id=f"run_{record.id}",
            replace_existing=True,
        )

    def trigger_preflight(self, task_id: int) -> ScheduledTaskRecord:
        """Transition task to pre_flight and notify UI popup."""
        task = self.storage.update_task_status(task_id, "pre_flight")
        self.storage.add_audit_log(task_id, "pre_flight_shown")
        if self.on_preflight:
            self.on_preflight(task)
        return task

    def handle_scheduled_due(self, task_id: int) -> ScheduledTaskRecord:
        """Handle countdown reaching 00:00 with no user response."""
        task = self.storage.get_task(task_id)
        if task is None:
            raise KeyError(f"Task {task_id} not found.")
        if task.status in {"cancelled", "completed", "expired"}:
            return task

        if task.execution_mode == "wait_for_approval":
            return self._move_to_waiting_approval(task_id, "wait_for_approval_mode")

        # auto_run mode: check lock screen first
        if is_workstation_locked():
            updated = self.storage.update_task_status(task_id, "pending_unlock")
            self.storage.add_audit_log(task_id, "pending_unlock", "Workstation locked")
            if self.on_pending_unlock:
                self.on_pending_unlock(updated)
            return updated

        # Active user interruption guard: avoid stealing focus mid-typing
        if get_idle_seconds() < self.min_idle_seconds:
            return self._move_to_waiting_approval(task_id, "deferred_active_user_input")

        return self._execute_task(task)

    def _move_to_waiting_approval(self, task_id: int, reason: str) -> ScheduledTaskRecord:
        now = datetime.now(timezone.utc).isoformat()
        updated = self.storage.update_task_status(
            task_id, "waiting_approval", waiting_since=now
        )
        self.storage.add_audit_log(task_id, "waiting_approval", reason)
        if self.on_waiting_approval:
            self.on_waiting_approval(updated)
        return updated

    def _execute_task(self, task: ScheduledTaskRecord) -> ScheduledTaskRecord:
        self.storage.update_task_status(task.id, "running")
        if self.task_runner is None:
            updated = self.storage.update_task_status(
                task.id, "completed", result_summary="No-op runner completed."
            )
            self.storage.add_audit_log(task.id, "completed")
            return updated

        try:
            outcome = self.task_runner(task)
        except Exception as exc:
            _LOGGER.error("Scheduled task %d failed: %s", task.id, type(exc).__name__)
            updated = self.storage.update_task_status(
                task.id, "failed", last_error=type(exc).__name__
            )
            self.storage.add_audit_log(task.id, "failed", type(exc).__name__)
            return updated

        # High-Risk Override: downgrade auto_run to waiting_approval
        if outcome.is_high_risk and task.execution_mode == "auto_run":
            return self._move_to_waiting_approval(task.id, "high_risk_downgrade")

        if outcome.success:
            updated = self.storage.update_task_status(
                task.id, "completed", result_summary=outcome.summary
            )
            self.storage.add_audit_log(task.id, "completed")
            return updated

        updated = self.storage.update_task_status(
            task.id, "failed", last_error=outcome.error or "Execution failed"
        )
        self.storage.add_audit_log(task.id, "failed", outcome.error or "")
        return updated

    def approve_waiting_task(self, task_id: int) -> ScheduledTaskRecord:
        """User explicitly approves a waiting_approval or pending_unlock task."""
        task = self.storage.get_task(task_id)
        if task is None:
            raise KeyError(f"Task {task_id} not found.")
        self.storage.update_task_status(task_id, "running")
        if self.task_runner is None:
            return self.storage.update_task_status(
                task_id, "completed", result_summary="Approved and completed."
            )
        outcome = self.task_runner(task)
        if outcome.success:
            self.storage.add_audit_log(task_id, "approved_and_completed")
            return self.storage.update_task_status(
                task_id, "completed", result_summary=outcome.summary
            )
        self.storage.add_audit_log(task_id, "approved_but_failed", outcome.error or "")
        return self.storage.update_task_status(
            task_id, "failed", last_error=outcome.error or "Failed"
        )

    def snooze_task(self, task_id: int, minutes: int = 10) -> ScheduledTaskRecord:
        """Reschedule a task forward by `minutes`."""
        new_time = datetime.now(timezone.utc) + timedelta(minutes=minutes)
        updated = self.storage.update_task_status(
            task_id, "scheduled", scheduled_time=new_time.isoformat()
        )
        self.storage.add_audit_log(task_id, "snoozed", f"minutes={minutes}")
        self._register_jobs(updated, new_time)
        return updated

    def cancel_task(self, task_id: int) -> ScheduledTaskRecord:
        """Cancel a scheduled or waiting task."""
        updated = self.storage.update_task_status(task_id, "cancelled")
        self.storage.add_audit_log(task_id, "cancelled")
        return updated

    def expire_stale_waiting_tasks(self, now: datetime | None = None) -> list[int]:
        """Expire waiting_approval tasks past expire_waiting_after_hours."""
        current = now or datetime.now(timezone.utc)
        expired_ids: list[int] = []
        for task in self.storage.list_tasks(status="waiting_approval"):
            ref_iso = task.waiting_since or task.updated_at
            ref_dt = datetime.fromisoformat(ref_iso)
            if ref_dt.tzinfo is None:
                ref_dt = ref_dt.replace(tzinfo=timezone.utc)
            if current - ref_dt >= timedelta(hours=task.expire_waiting_after_hours):
                self.storage.update_task_status(task.id, "expired")
                self.storage.add_audit_log(task.id, "expired")
                expired_ids.append(task.id)
        return expired_ids
