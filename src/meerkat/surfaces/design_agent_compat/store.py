# -*- coding: utf-8 -*-
"""SQLite persistence for design-agent threads and tasks."""

import json
import sqlite3
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator

import asyncio


@dataclass(frozen=True)
class ThreadRecord:
    """A caller-owned mapping from a design thread to an AgentScope session."""

    thread_id: str
    session_id: str
    owner: str


@dataclass(frozen=True)
class TaskRecord:
    """A persisted A2A task."""

    task_id: str
    thread_id: str
    owner: str
    status: str
    payload: dict[str, Any]


class MeerkatStore:
    """Persist thread ownership and task state across process restarts."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, timeout=30)
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS threads (
                thread_id TEXT NOT NULL,
                owner TEXT NOT NULL,
                session_id TEXT NOT NULL,
                PRIMARY KEY (thread_id, owner)
            )
            """,
        )
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                task_id TEXT NOT NULL,
                owner TEXT NOT NULL,
                thread_id TEXT NOT NULL,
                status TEXT NOT NULL,
                payload TEXT NOT NULL,
                PRIMARY KEY (task_id, owner)
            )
            """,
        )
        self._db.commit()
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}

    @asynccontextmanager
    async def thread_lock(
        self,
        thread_id: str,
        owner: str,
    ) -> AsyncIterator[None]:
        """Serialize work for one thread while allowing other threads."""
        lock = self._locks.setdefault((thread_id, owner), asyncio.Lock())
        async with lock:
            yield

    async def create_thread(
        self,
        thread_id: str,
        session_id: str,
        owner: str,
    ) -> None:
        """Create a caller-owned thread mapping."""
        self._db.execute(
            "INSERT OR IGNORE INTO threads VALUES (?, ?, ?)",
            (thread_id, owner, session_id),
        )
        self._db.commit()

    async def get_thread(
        self,
        thread_id: str,
        owner: str,
    ) -> ThreadRecord | None:
        """Return one caller-owned thread mapping."""
        row = self._db.execute(
            "SELECT thread_id, owner, session_id FROM threads "
            "WHERE thread_id = ? AND owner = ?",
            (thread_id, owner),
        ).fetchone()
        if row is None:
            return None
        return ThreadRecord(thread_id=row[0], owner=row[1], session_id=row[2])

    async def save_task(self, task: TaskRecord) -> None:
        """Persist one A2A task record."""
        self._db.execute(
            "INSERT OR REPLACE INTO tasks VALUES (?, ?, ?, ?, ?)",
            (
                task.task_id,
                task.owner,
                task.thread_id,
                task.status,
                json.dumps(task.payload),
            ),
        )
        self._db.commit()

    async def get_task(self, task_id: str, owner: str) -> TaskRecord | None:
        """Return one caller-owned A2A task record."""
        row = self._db.execute(
            "SELECT task_id, owner, thread_id, status, payload FROM tasks "
            "WHERE task_id = ? AND owner = ?",
            (task_id, owner),
        ).fetchone()
        if row is None:
            return None
        return TaskRecord(
            task_id=row[0],
            owner=row[1],
            thread_id=row[2],
            status=row[3],
            payload=json.loads(row[4]),
        )

    def close(self) -> None:
        """Close the SQLite connection."""
        self._db.close()

    def list_tasks(self, owner: str) -> list[dict[str, Any]]:
        """Return all task payloads owned by ``owner``."""
        rows = self._db.execute(
            "SELECT payload FROM tasks WHERE owner = ? ORDER BY rowid",
            (owner,),
        ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def delete_task(self, task_id: str, owner: str) -> None:
        """Delete one caller-owned task."""
        self._db.execute(
            "DELETE FROM tasks WHERE task_id = ? AND owner = ?",
            (task_id, owner),
        )
        self._db.commit()
