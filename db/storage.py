"""SQLite storage with JSON backup/import and automatic corruption recovery."""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from config.settings import BASE_DIR
from core.safety import get_safe_logger

_LOGGER = get_safe_logger("copilot.storage")
DEFAULT_DB_PATH: Path = BASE_DIR / "copilot_data.db"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class ScheduledTaskRecord:
    """Persistent representation of a proactive scheduled task."""

    id: int
    instruction: str
    target_app: str
    scheduled_time: str
    warn_before_minutes: int
    execution_mode: str  # "auto_run" | "wait_for_approval"
    privacy_override: str  # "auto" | "force_local"
    expire_waiting_after_hours: int
    status: str
    created_at: str
    updated_at: str
    waiting_since: str | None = None
    last_error: str | None = None
    result_summary: str | None = None


@dataclass
class SummaryTemplateRecord:
    """User-saved custom summary format template."""

    id: int
    name: str
    instruction: str
    created_at: str


@dataclass
class AuditLogRecord:
    """Metadata-only audit log entry (never stores raw window text)."""

    id: int
    task_id: int | None
    event: str
    details: str
    created_at: str


class DatabaseStorage:
    """Thread-safe SQLite storage with automatic corruption recovery & backups."""

    def __init__(self, db_path: Path = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._ensure_healthy_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._connect()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _ensure_healthy_schema(self) -> None:
        """Verify DB integrity; quarantine corrupt files and re-initialize cleanly."""
        if self.db_path.exists():
            try:
                conn = self._connect()
                try:
                    row = conn.execute("PRAGMA integrity_check;").fetchone()
                    if not row or str(row[0]).lower() != "ok":
                        raise sqlite3.DatabaseError("SQLite integrity_check failed.")
                finally:
                    conn.close()
            except sqlite3.DatabaseError:
                stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
                backup = self.db_path.with_suffix(f".corrupt.{stamp}.db")
                shutil.move(str(self.db_path), str(backup))
                _LOGGER.error("Corrupted database quarantined to %s; recreating.", backup.name)

        with self._transaction() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS scheduled_tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    instruction TEXT NOT NULL,
                    target_app TEXT NOT NULL,
                    scheduled_time TEXT NOT NULL,
                    warn_before_minutes INTEGER NOT NULL DEFAULT 3,
                    execution_mode TEXT NOT NULL DEFAULT 'wait_for_approval',
                    privacy_override TEXT NOT NULL DEFAULT 'auto',
                    expire_waiting_after_hours INTEGER NOT NULL DEFAULT 24,
                    status TEXT NOT NULL DEFAULT 'scheduled',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    waiting_since TEXT,
                    last_error TEXT,
                    result_summary TEXT
                );

                CREATE TABLE IF NOT EXISTS summary_templates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    instruction TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id INTEGER,
                    event TEXT NOT NULL,
                    details TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                """
            )

    def create_task(
        self,
        instruction: str,
        target_app: str,
        scheduled_time: str,
        warn_before_minutes: int = 3,
        execution_mode: str = "wait_for_approval",
        privacy_override: str = "auto",
        expire_waiting_after_hours: int = 24,
        status: str = "scheduled",
    ) -> ScheduledTaskRecord:
        """Insert a new scheduled task and return its record."""
        if execution_mode not in {"auto_run", "wait_for_approval"}:
            raise ValueError(f"Invalid execution_mode: {execution_mode}")
        if privacy_override not in {"auto", "force_local"}:
            raise ValueError(f"Invalid privacy_override: {privacy_override}")

        now = _utc_now_iso()
        with self._transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO scheduled_tasks (
                    instruction, target_app, scheduled_time, warn_before_minutes,
                    execution_mode, privacy_override, expire_waiting_after_hours,
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    instruction,
                    target_app,
                    scheduled_time,
                    warn_before_minutes,
                    execution_mode,
                    privacy_override,
                    expire_waiting_after_hours,
                    status,
                    now,
                    now,
                ),
            )
            task_id = int(cur.lastrowid)
        task = self.get_task(task_id)
        assert task is not None
        self.add_audit_log(task_id, "task_created", f"mode={execution_mode}")
        return task

    def get_task(self, task_id: int) -> ScheduledTaskRecord | None:
        """Fetch a single scheduled task by ID."""
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT * FROM scheduled_tasks WHERE id = ?", (task_id,)
            ).fetchone()
        return ScheduledTaskRecord(**dict(row)) if row else None

    def list_tasks(self, status: str | None = None) -> list[ScheduledTaskRecord]:
        """List scheduled tasks, optionally filtered by status."""
        with self._transaction() as conn:
            if status is not None:
                rows = conn.execute(
                    "SELECT * FROM scheduled_tasks WHERE status = ? ORDER BY scheduled_time ASC",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM scheduled_tasks ORDER BY scheduled_time ASC"
                ).fetchall()
        return [ScheduledTaskRecord(**dict(r)) for r in rows]

    def update_task_status(
        self,
        task_id: int,
        status: str,
        *,
        waiting_since: str | None = None,
        last_error: str | None = None,
        result_summary: str | None = None,
        scheduled_time: str | None = None,
    ) -> ScheduledTaskRecord:
        """Update a task's status and optional metadata."""
        now = _utc_now_iso()
        with self._transaction() as conn:
            conn.execute(
                """
                UPDATE scheduled_tasks
                SET status = ?,
                    updated_at = ?,
                    waiting_since = COALESCE(?, waiting_since),
                    last_error = COALESCE(?, last_error),
                    result_summary = COALESCE(?, result_summary),
                    scheduled_time = COALESCE(?, scheduled_time)
                WHERE id = ?
                """,
                (status, now, waiting_since, last_error, result_summary, scheduled_time, task_id),
            )
        task = self.get_task(task_id)
        if task is None:
            raise KeyError(f"Task {task_id} not found.")
        return task

    def save_summary_template(self, name: str, instruction: str) -> SummaryTemplateRecord:
        """Insert or update a named summary template."""
        now = _utc_now_iso()
        with self._transaction() as conn:
            conn.execute(
                """
                INSERT INTO summary_templates (name, instruction, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET instruction = excluded.instruction
                """,
                (name.strip(), instruction.strip(), now),
            )
            row = conn.execute(
                "SELECT * FROM summary_templates WHERE name = ?", (name.strip(),)
            ).fetchone()
        return SummaryTemplateRecord(**dict(row))

    def list_summary_templates(self) -> list[SummaryTemplateRecord]:
        """Return all saved custom summary templates."""
        with self._transaction() as conn:
            rows = conn.execute("SELECT * FROM summary_templates ORDER BY name ASC").fetchall()
        return [SummaryTemplateRecord(**dict(r)) for r in rows]

    def add_audit_log(self, task_id: int | None, event: str, details: str = "") -> None:
        """Record a metadata-only audit event (no raw window text)."""
        now = _utc_now_iso()
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO audit_logs (task_id, event, details, created_at) VALUES (?, ?, ?, ?)",
                (task_id, event, details[:500], now),
            )

    def list_audit_logs(self, task_id: int | None = None) -> list[AuditLogRecord]:
        """List audit log records."""
        with self._transaction() as conn:
            if task_id is not None:
                rows = conn.execute(
                    "SELECT * FROM audit_logs WHERE task_id = ? ORDER BY id ASC", (task_id,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM audit_logs ORDER BY id ASC").fetchall()
        return [AuditLogRecord(**dict(r)) for r in rows]

    def export_backup(self, export_path: str | Path) -> Path:
        """Export scheduled tasks and summary templates to a JSON backup file."""
        out = Path(export_path)
        payload = {
            "exported_at": _utc_now_iso(),
            "scheduled_tasks": [asdict(t) for t in self.list_tasks()],
            "summary_templates": [asdict(tpl) for tpl in self.list_summary_templates()],
        }
        out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return out

    def import_backup(self, import_path: str | Path) -> tuple[int, int]:
        """Import scheduled tasks and summary templates from a JSON backup file."""
        src = Path(import_path)
        data = json.loads(src.read_text(encoding="utf-8"))
        tasks_imported = 0
        templates_imported = 0

        for tpl in data.get("summary_templates", []):
            self.save_summary_template(tpl["name"], tpl["instruction"])
            templates_imported += 1

        for task in data.get("scheduled_tasks", []):
            self.create_task(
                instruction=task["instruction"],
                target_app=task["target_app"],
                scheduled_time=task["scheduled_time"],
                warn_before_minutes=int(task.get("warn_before_minutes", 3)),
                execution_mode=task.get("execution_mode", "wait_for_approval"),
                privacy_override=task.get("privacy_override", "auto"),
                expire_waiting_after_hours=int(task.get("expire_waiting_after_hours", 24)),
                status=task.get("status", "scheduled"),
            )
            tasks_imported += 1

        return tasks_imported, templates_imported
