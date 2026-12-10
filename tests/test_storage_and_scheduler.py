"""Unit tests for db/storage.py and core/scheduler.py."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import core.scheduler as sched_mod
from core.scheduler import ProactiveScheduler, TaskRunOutcome
from db.storage import DatabaseStorage


def test_storage_crud_backup_and_corrupt_recovery(tmp_path: Path) -> None:
    db_path = tmp_path / "copilot.db"
    storage = DatabaseStorage(db_path)

    tpl = storage.save_summary_template("3-Col Table", "Summarize in a 3-column Markdown table.")
    assert tpl.name == "3-Col Table"

    run_at = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    task = storage.create_task(
        instruction="Check inbox summary",
        target_app="outlook.exe",
        scheduled_time=run_at,
        execution_mode="wait_for_approval",
    )
    assert task.status == "scheduled"
    assert len(storage.list_audit_logs(task.id)) == 1

    # Export backup and restore into a brand-new DB
    backup_file = tmp_path / "backup.json"
    storage.export_backup(backup_file)

    restored_storage = DatabaseStorage(tmp_path / "restored.db")
    t_cnt, tpl_cnt = restored_storage.import_backup(backup_file)
    assert t_cnt == 1
    assert tpl_cnt == 1
    assert restored_storage.list_summary_templates()[0].name == "3-Col Table"

    # Simulate DB corruption and verify automatic recovery
    corrupt_db = tmp_path / "corrupt.db"
    corrupt_db.write_bytes(b"NOT A VALID SQLITE DATABASE HEADER" * 10)
    recovered = DatabaseStorage(corrupt_db)
    assert recovered.list_tasks() == []
    quarantined = list(tmp_path.glob("corrupt.corrupt.*.db"))
    assert len(quarantined) == 1


def test_scheduler_wait_for_approval_and_expiry(tmp_path: Path) -> None:
    storage = DatabaseStorage(tmp_path / "sched.db")
    waiting_events: list[int] = []

    scheduler = ProactiveScheduler(
        storage=storage,
        on_waiting_approval=lambda t: waiting_events.append(t.id),
    )

    due_time = datetime.now(timezone.utc) + timedelta(minutes=5)
    task = scheduler.schedule_task(
        instruction="Draft daily report",
        target_app="notepad.exe",
        scheduled_time=due_time,
        execution_mode="wait_for_approval",
        expire_waiting_after_hours=24,
    )

    pre = scheduler.trigger_preflight(task.id)
    assert pre.status == "pre_flight"

    waiting = scheduler.handle_scheduled_due(task.id)
    assert waiting.status == "waiting_approval"
    assert waiting.id in waiting_events

    # Not expired after 2 hours
    assert scheduler.expire_stale_waiting_tasks(
        now=datetime.now(timezone.utc) + timedelta(hours=2)
    ) == []

    # Expired after 25 hours
    expired = scheduler.expire_stale_waiting_tasks(
        now=datetime.now(timezone.utc) + timedelta(hours=25)
    )
    assert expired == [task.id]
    assert storage.get_task(task.id).status == "expired"  # type: ignore[union-attr]


def test_scheduler_auto_run_high_risk_downgrade_and_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = DatabaseStorage(tmp_path / "auto.db")
    monkeypatch.setattr(sched_mod, "is_workstation_locked", lambda: False)
    monkeypatch.setattr(sched_mod, "get_idle_seconds", lambda: 10.0)

    # 1. Safe auto_run completes
    safe_sched = ProactiveScheduler(
        storage=storage,
        task_runner=lambda _t: TaskRunOutcome(success=True, is_high_risk=False, summary="Done"),
    )
    t1 = safe_sched.schedule_task(
        instruction="Read status",
        target_app="notepad.exe",
        scheduled_time=datetime.now(timezone.utc),
        execution_mode="auto_run",
    )
    res1 = safe_sched.handle_scheduled_due(t1.id)
    assert res1.status == "completed"

    # 2. High-risk auto_run downgrades to waiting_approval
    risky_sched = ProactiveScheduler(
        storage=storage,
        task_runner=lambda _t: TaskRunOutcome(success=False, is_high_risk=True, summary="Send email"),
    )
    t2 = risky_sched.schedule_task(
        instruction="Send email",
        target_app="outlook.exe",
        scheduled_time=datetime.now(timezone.utc),
        execution_mode="auto_run",
    )
    res2 = risky_sched.handle_scheduled_due(t2.id)
    assert res2.status == "waiting_approval"

    # 3. Lock-screen guard moves auto_run to pending_unlock
    monkeypatch.setattr(sched_mod, "is_workstation_locked", lambda: True)
    t3 = safe_sched.schedule_task(
        instruction="Run while locked",
        target_app="notepad.exe",
        scheduled_time=datetime.now(timezone.utc),
        execution_mode="auto_run",
    )
    res3 = safe_sched.handle_scheduled_due(t3.id)
    assert res3.status == "pending_unlock"

    # 4. Active user input guard defers to waiting_approval
    monkeypatch.setattr(sched_mod, "is_workstation_locked", lambda: False)
    monkeypatch.setattr(sched_mod, "get_idle_seconds", lambda: 0.2)
    t4 = safe_sched.schedule_task(
        instruction="Run while typing",
        target_app="notepad.exe",
        scheduled_time=datetime.now(timezone.utc),
        execution_mode="auto_run",
    )
    res4 = safe_sched.handle_scheduled_due(t4.id)
    assert res4.status == "waiting_approval"

    # 5. Snooze and cancel
    snoozed = safe_sched.snooze_task(t4.id, minutes=10)
    assert snoozed.status == "scheduled"
    cancelled = safe_sched.cancel_task(t4.id)
    assert cancelled.status == "cancelled"
