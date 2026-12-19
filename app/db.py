"""SQLite storage. Small on purpose: the integration logic is the point, not the database."""
from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

_SCHEMA = (Path(__file__).parent / "schema.sql").read_text()
_lock = threading.RLock()


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


class Database:
    def __init__(self, path: str):
        self.path = path
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.executescript(_SCHEMA)

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """One write transaction. Webhook handlers do all their writes inside one of these."""
        with _lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    def one(self, sql: str, *args) -> sqlite3.Row | None:
        with _lock:
            return self._conn.execute(sql, args).fetchone()

    def all(self, sql: str, *args) -> list[sqlite3.Row]:
        with _lock:
            return self._conn.execute(sql, args).fetchall()

    def run(self, sql: str, *args) -> sqlite3.Cursor:
        with _lock:
            return self._conn.execute(sql, args)

    def log(self, provider: str, kind: str, detail: str, ok: bool = True) -> None:
        self.run("INSERT INTO activity(provider, kind, detail, ok) VALUES (?,?,?,?)",
                 provider, kind, detail, int(ok))

    def close(self) -> None:
        self._conn.close()


def claim_event(conn: sqlite3.Connection, provider: str, event_id: str, event_type: str) -> bool:
    """Record a webhook event id. Returns False if we have already processed it."""
    cur = conn.execute(
        "INSERT INTO webhook_events(provider, event_id, event_type, verified) VALUES (?,?,?,1) "
        "ON CONFLICT DO NOTHING",
        (provider, event_id, event_type),
    )
    return cur.rowcount == 1


def set_outcome(conn: sqlite3.Connection, provider: str, event_id: str, outcome: str) -> None:
    conn.execute("UPDATE webhook_events SET outcome=? WHERE provider=? AND event_id=?",
                 (outcome, provider, event_id))
