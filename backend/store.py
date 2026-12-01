"""Minimal local persistence: one SQLite row per browser session (built-in sqlite3).

Stores validated session snapshots (parsed profile facts, alumni summaries, plan state, logs).
Never stores credentials or raw résumé files. Writes are atomic (one transaction per snapshot)
and guarded by a revision number. One server process owns the database file (an exclusive
lock file enforces it); this is a local demo store, not an account system.
"""

from __future__ import annotations

import fcntl
import json
import os
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path

SNAPSHOT_VERSION = 2


class StoreError(RuntimeError):
    pass


class Store:
    def __init__(self, path: str | os.PathLike | None):
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._lockfile = None
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lockfile = open(f"{self.path}.lock", "w")  # noqa: SIM115
        try:
            fcntl.flock(self._lockfile, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self._lockfile.close()
            raise StoreError(f"another Ascend server process is using {self.path.name}; run a single process") from exc
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=FULL")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS sessions (sid TEXT PRIMARY KEY, snapshot_version INTEGER NOT NULL, "
            "revision INTEGER NOT NULL, data TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )

    @property
    def enabled(self) -> bool:
        return self._conn is not None

    def load(self, sid: str) -> tuple[dict, int] | None:
        if not self._conn:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT snapshot_version, revision, data FROM sessions WHERE sid = ?", (sid,)
            ).fetchone()
        if row is None:
            return None
        version, revision, data = row
        if version > SNAPSHOT_VERSION:
            raise StoreError("saved progress was written by a newer version of Ascend")
        return migrate(json.loads(data), version), revision

    def save(self, sid: str, data: dict, expected_revision: int) -> int:
        if not self._conn:
            return expected_revision + 1
        payload = json.dumps(data, separators=(",", ":"), default=str)
        now = datetime.now(UTC).isoformat(timespec="seconds")
        with self._lock:
            cur = self._conn
            cur.execute("BEGIN IMMEDIATE")
            try:
                row = cur.execute("SELECT revision FROM sessions WHERE sid = ?", (sid,)).fetchone()
                current = row[0] if row else 0
                if current != expected_revision:
                    raise StoreError("session changed in another request; reload and retry")
                cur.execute(
                    "INSERT INTO sessions (sid, snapshot_version, revision, data, updated_at) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(sid) DO UPDATE SET snapshot_version=excluded.snapshot_version, "
                    "revision=excluded.revision, data=excluded.data, updated_at=excluded.updated_at",
                    (sid, SNAPSHOT_VERSION, current + 1, payload, now),
                )
                cur.execute("COMMIT")
            except BaseException:
                cur.execute("ROLLBACK")
                raise
        return current + 1

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None
        if self._lockfile:
            fcntl.flock(self._lockfile, fcntl.LOCK_UN)
            self._lockfile.close()
            self._lockfile = None


def migrate(data: dict, version: int) -> dict:
    """Upgrade older snapshots while preserving plans and logged work.

    PathFinder's benchmark/route policy changed in version 2.  Those values
    are derived and cheap to rebuild; retained plans, sessions, and ledgers
    are user work and must survive the upgrade.
    """
    if version < 2:
        for key in (
            "analysis",
            "plan_options",
            "benchmark",
            "benchmark_warnings",
            "alumni_patterns",
            "analysis_profile_version",
            "analysis_engine_version",
        ):
            if key.endswith("warnings"):
                data[key] = []
            else:
                data[key] = None
    return data
