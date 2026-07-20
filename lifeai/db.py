"""Local SQLite storage for the life hub: fridge, cleaning, and work items."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

SCHEMA = """
CREATE TABLE IF NOT EXISTS fridge_items (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    quantity REAL NOT NULL DEFAULT 1,
    unit TEXT NOT NULL DEFAULT '',
    expires_on TEXT,
    added_at TEXT NOT NULL,
    consumed_at TEXT,
    notes TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_fridge_items_expires ON fridge_items(expires_on);

CREATE TABLE IF NOT EXISTS cleaning_tasks (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    area TEXT NOT NULL DEFAULT '',
    frequency_days INTEGER NOT NULL CHECK (frequency_days > 0),
    last_done_at TEXT,
    next_due_at TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cleaning_tasks_due ON cleaning_tasks(next_due_at);

CREATE TABLE IF NOT EXISTS work_items (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    due_at TEXT,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done')),
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_work_items_status ON work_items(status, due_at);
"""


class LifeHubError(RuntimeError):
    """Raised when a life-hub operation is given invalid input."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def connect(path: Path | str) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_database(connection: sqlite3.Connection) -> None:
    with connection:
        connection.executescript(SCHEMA)


# --- Fridge -----------------------------------------------------------------


def add_fridge_item(
    connection: sqlite3.Connection,
    *,
    name: str,
    quantity: float = 1,
    unit: str = "",
    expires_on: str | None = None,
    notes: str = "",
) -> str:
    if not name.strip():
        raise LifeHubError("fridge item name is required")
    item_id = str(uuid4())
    with connection:
        connection.execute(
            """
            INSERT INTO fridge_items(id, name, quantity, unit, expires_on, added_at, notes)
            VALUES (?,?,?,?,?,?,?)
            """,
            (item_id, name.strip(), float(quantity), unit.strip(), expires_on, utc_now(), notes.strip()),
        )
    return item_id


def list_fridge_items(
    connection: sqlite3.Connection,
    *,
    expiring_within_days: int | None = None,
    include_consumed: bool = False,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if not include_consumed:
        clauses.append("consumed_at IS NULL")
    if expiring_within_days is not None:
        cutoff = (datetime.now(timezone.utc).date() + timedelta(days=expiring_within_days)).isoformat()
        clauses.append("expires_on IS NOT NULL AND expires_on <= ?")
        params.append(cutoff)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = connection.execute(
        f"SELECT * FROM fridge_items {where} ORDER BY expires_on IS NULL, expires_on, name",
        params,
    ).fetchall()
    return [dict(row) for row in rows]


def consume_fridge_item(connection: sqlite3.Connection, item_id: str) -> None:
    with connection:
        cursor = connection.execute(
            "UPDATE fridge_items SET consumed_at=? WHERE id=? AND consumed_at IS NULL",
            (utc_now(), item_id),
        )
    if cursor.rowcount == 0:
        raise LifeHubError(f"fridge item {item_id} not found or already consumed")


# --- Cleaning -----------------------------------------------------------------


def add_cleaning_task(
    connection: sqlite3.Connection,
    *,
    name: str,
    area: str = "",
    frequency_days: int,
    notes: str = "",
    start_due_today: bool = True,
) -> str:
    if not name.strip():
        raise LifeHubError("cleaning task name is required")
    if frequency_days <= 0:
        raise LifeHubError("frequency_days must be positive")
    task_id = str(uuid4())
    next_due = _today() if start_due_today else (
        datetime.now(timezone.utc).date() + timedelta(days=frequency_days)
    ).isoformat()
    with connection:
        connection.execute(
            """
            INSERT INTO cleaning_tasks(id, name, area, frequency_days, next_due_at, notes, created_at)
            VALUES (?,?,?,?,?,?,?)
            """,
            (task_id, name.strip(), area.strip(), int(frequency_days), next_due, notes.strip(), utc_now()),
        )
    return task_id


def list_cleaning_tasks(
    connection: sqlite3.Connection,
    *,
    overdue_only: bool = False,
) -> list[dict[str, Any]]:
    where = "WHERE next_due_at <= ?" if overdue_only else ""
    params = [_today()] if overdue_only else []
    rows = connection.execute(
        f"SELECT * FROM cleaning_tasks {where} ORDER BY next_due_at, name",
        params,
    ).fetchall()
    return [dict(row) for row in rows]


def mark_cleaning_done(connection: sqlite3.Connection, task_id: str) -> None:
    row = connection.execute(
        "SELECT frequency_days FROM cleaning_tasks WHERE id=?", (task_id,)
    ).fetchone()
    if row is None:
        raise LifeHubError(f"cleaning task {task_id} not found")
    next_due = (
        datetime.now(timezone.utc).date() + timedelta(days=int(row["frequency_days"]))
    ).isoformat()
    with connection:
        connection.execute(
            "UPDATE cleaning_tasks SET last_done_at=?, next_due_at=? WHERE id=?",
            (utc_now(), next_due, task_id),
        )


# --- Work ---------------------------------------------------------------------


def add_work_item(
    connection: sqlite3.Connection,
    *,
    title: str,
    due_at: str | None = None,
    notes: str = "",
) -> str:
    if not title.strip():
        raise LifeHubError("work item title is required")
    item_id = str(uuid4())
    now = utc_now()
    with connection:
        connection.execute(
            """
            INSERT INTO work_items(id, title, due_at, notes, created_at, updated_at)
            VALUES (?,?,?,?,?,?)
            """,
            (item_id, title.strip(), due_at, notes.strip(), now, now),
        )
    return item_id


def list_work_items(
    connection: sqlite3.Connection,
    *,
    status: str | None = None,
) -> list[dict[str, Any]]:
    if status is not None and status not in {"open", "done"}:
        raise LifeHubError("status must be 'open' or 'done'")
    where = "WHERE status=?" if status else ""
    params = [status] if status else []
    rows = connection.execute(
        f"SELECT * FROM work_items {where} ORDER BY due_at IS NULL, due_at, title",
        params,
    ).fetchall()
    return [dict(row) for row in rows]


def mark_work_done(connection: sqlite3.Connection, item_id: str) -> None:
    with connection:
        cursor = connection.execute(
            "UPDATE work_items SET status='done', updated_at=? WHERE id=?",
            (utc_now(), item_id),
        )
    if cursor.rowcount == 0:
        raise LifeHubError(f"work item {item_id} not found")


# --- Briefing -------------------------------------------------------------------


def build_briefing(connection: sqlite3.Connection, *, horizon_days: int = 3) -> dict[str, Any]:
    """A single, plain-English-ready summary of what needs attention soon."""

    return {
        "generated_at": utc_now(),
        "horizon_days": horizon_days,
        "expiring_soon": list_fridge_items(connection, expiring_within_days=horizon_days),
        "cleaning_overdue": list_cleaning_tasks(connection, overdue_only=True),
        "work_due_soon": [
            item
            for item in list_work_items(connection, status="open")
            if item["due_at"] is not None
            and item["due_at"] <= (datetime.now(timezone.utc).date() + timedelta(days=horizon_days)).isoformat()
        ],
    }
