"""SQLite-backed API key pool with rotation, cooldowns and request logging."""
from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS keys (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT UNIQUE NOT NULL,
  label TEXT DEFAULT '',
  enabled INTEGER DEFAULT 1,
  cooldown_until REAL DEFAULT 0,
  requests INTEGER DEFAULT 0,
  last_used REAL DEFAULT 0,
  last_status INTEGER DEFAULT 0,
  created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS request_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  path TEXT,
  model TEXT,
  key_id INTEGER,
  status INTEGER,
  ms INTEGER
);
"""

MAX_LOG_ROWS = 500


class KeyPool:
    """Thread-safe pool of upstream API keys stored in SQLite."""

    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._conn() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        c = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=30000")
        try:
            yield c
        finally:
            c.close()

    # ---------------------------------------------------------------- keys
    def add(self, keys: list[str], label: str = "") -> int:
        added = 0
        with self._lock, self._conn() as c:
            for k in keys:
                k = k.strip()
                if not k:
                    continue
                cur = c.execute("INSERT OR IGNORE INTO keys(key, label) VALUES(?, ?)", (k, label))
                added += cur.rowcount if cur.rowcount > 0 else 0
        return added

    def delete(self, key_id: int) -> None:
        with self._lock, self._conn() as c:
            c.execute("DELETE FROM keys WHERE id=?", (key_id,))

    def toggle(self, key_id: int) -> int:
        with self._lock, self._conn() as c:
            c.execute("UPDATE keys SET enabled = 1 - enabled WHERE id=?", (key_id,))
            row = c.execute("SELECT enabled FROM keys WHERE id=?", (key_id,)).fetchone()
        return int(row["enabled"]) if row else 0

    def all(self) -> list[sqlite3.Row]:
        with self._conn() as c:
            return list(c.execute("SELECT * FROM keys ORDER BY id"))

    def get(self, key_id: int) -> sqlite3.Row | None:
        with self._conn() as c:
            return c.execute("SELECT * FROM keys WHERE id=?", (key_id,)).fetchone()

    # ---------------------------------------------------------------- rotation
    def next_key(self) -> sqlite3.Row | None:
        """Atomically pick the least recently used available key."""
        now = time.time()
        with self._lock, self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                row = c.execute(
                    "SELECT * FROM keys WHERE enabled=1 AND cooldown_until <= ? "
                    "ORDER BY last_used ASC, id ASC LIMIT 1", (now,)).fetchone()
                if row is not None:
                    c.execute("UPDATE keys SET last_used=?, requests=requests+1 WHERE id=?",
                              (now, row["id"]))
                c.execute("COMMIT")
            except Exception:
                c.execute("ROLLBACK")
                raise
        return row

    def penalize(self, key_id: int, seconds: int, status: int = 0) -> None:
        with self._lock, self._conn() as c:
            c.execute("UPDATE keys SET cooldown_until=?, last_status=? WHERE id=?",
                      (time.time() + seconds, status, key_id))

    def mark_status(self, key_id: int, status: int) -> None:
        with self._lock, self._conn() as c:
            c.execute("UPDATE keys SET last_status=? WHERE id=?", (status, key_id))

    def clear_cooldown(self, key_id: int) -> None:
        with self._lock, self._conn() as c:
            c.execute("UPDATE keys SET cooldown_until=0, last_status=200 WHERE id=?", (key_id,))

    # ---------------------------------------------------------------- logging
    def log_request(self, path: str, model: str, key_id: int | None, status: int, ms: int) -> None:
        with self._lock, self._conn() as c:
            c.execute("INSERT INTO request_log(ts, path, model, key_id, status, ms) VALUES(?,?,?,?,?,?)",
                      (time.time(), path, model, key_id, status, ms))
            c.execute("DELETE FROM request_log WHERE id NOT IN "
                      "(SELECT id FROM request_log ORDER BY id DESC LIMIT ?)", (MAX_LOG_ROWS,))

    def recent_logs(self, limit: int = 50) -> list[sqlite3.Row]:
        with self._conn() as c:
            return list(c.execute(
                "SELECT r.*, k.key AS key_value FROM request_log r "
                "LEFT JOIN keys k ON k.id = r.key_id ORDER BY r.id DESC LIMIT ?", (limit,)))

    # ---------------------------------------------------------------- stats
    def stats(self) -> dict:
        now = time.time()
        with self._conn() as c:
            row = c.execute(
                "SELECT COUNT(*) total, "
                "SUM(enabled) enabled, "
                "SUM(CASE WHEN enabled=1 AND cooldown_until<=? THEN 1 ELSE 0 END) available, "
                "SUM(CASE WHEN enabled=1 AND cooldown_until>? THEN 1 ELSE 0 END) cooling "
                "FROM keys", (now, now)).fetchone()
            served = c.execute("SELECT COUNT(*) n FROM request_log").fetchone()["n"]
        return {"total": row["total"] or 0, "enabled": row["enabled"] or 0,
                "available": row["available"] or 0, "cooling": row["cooling"] or 0,
                "requests_logged": served}
