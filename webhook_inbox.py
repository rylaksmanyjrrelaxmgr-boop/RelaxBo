"""Durable storage primitives for Telegram webhook updates.

This module deliberately does not start a worker or alter webhook responses.
It provides the schema and atomic queue operations that are tested before
being connected to the live request path.
"""
from __future__ import annotations

import json
import logging
import secrets
import time
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

TABLE_NAME = "telegram_update_inbox"
INDEX_NAME = "idx_tg_update_inbox_ready"
DEFAULT_LEASE_SECONDS = 120.0
MAX_ERROR_LENGTH = 1000


def _schema_sql(db_type: str) -> str:
    if db_type == "postgres":
        return f"""
            CREATE TABLE IF NOT EXISTS {TABLE_NAME} (
                update_id BIGINT PRIMARY KEY,
                payload TEXT NOT NULL,
                status VARCHAR(16) NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                received_at DOUBLE PRECISION NOT NULL,
                available_at DOUBLE PRECISION NOT NULL,
                locked_until DOUBLE PRECISION NULL,
                lock_token VARCHAR(64) NULL,
                last_error TEXT NULL,
                processed_at DOUBLE PRECISION NULL
            )
        """
    if db_type == "mysql":
        return f"""
            CREATE TABLE IF NOT EXISTS {TABLE_NAME} (
                update_id BIGINT NOT NULL PRIMARY KEY,
                payload LONGTEXT NOT NULL,
                status VARCHAR(16) NOT NULL DEFAULT 'pending',
                attempts INT NOT NULL DEFAULT 0,
                received_at DOUBLE NOT NULL,
                available_at DOUBLE NOT NULL,
                locked_until DOUBLE NULL,
                lock_token VARCHAR(64) NULL,
                last_error TEXT NULL,
                processed_at DOUBLE NULL,
                KEY {INDEX_NAME} (status, available_at, locked_until)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """
    return f"""
        CREATE TABLE IF NOT EXISTS {TABLE_NAME} (
            update_id INTEGER PRIMARY KEY,
            payload TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            received_at REAL NOT NULL,
            available_at REAL NOT NULL,
            locked_until REAL NULL,
            lock_token TEXT NULL,
            last_error TEXT NULL,
            processed_at REAL NULL
        )
    """


async def ensure_webhook_inbox_table(db: Any, db_type: str) -> None:
    """Create the inbox and its ready-work index idempotently."""
    if db_type not in {"sqlite", "postgres", "mysql"}:
        raise ValueError(f"Unsupported database type: {db_type!r}")

    async with db.connection() as conn:
        await db._execute_with_conn(conn, _schema_sql(db_type))
        if db_type == "mysql":
            if not await db._index_exists(conn, TABLE_NAME, INDEX_NAME):
                try:
                    await db._execute_with_conn(
                        conn,
                        f"CREATE INDEX {INDEX_NAME} ON {TABLE_NAME} "
                        "(status, available_at, locked_until)",
                    )
                except Exception:
                    # Another process may have created the index after the
                    # existence check. Verify instead of hiding all failures.
                    if not await db._index_exists(conn, TABLE_NAME, INDEX_NAME):
                        raise
        else:
            await db._execute_with_conn(
                conn,
                f"CREATE INDEX IF NOT EXISTS {INDEX_NAME} "
                f"ON {TABLE_NAME} (status, available_at, locked_until)",
            )

        row = await db._fetchone_with_conn(
            conn,
            "SELECT update_id FROM " + TABLE_NAME + " LIMIT 1",
        )
        # The SELECT is intentional: it verifies that the table is readable
        # after DDL, not merely that the DDL call returned without exception.
        del row


async def enqueue_update(
    db: Any,
    update_id: int,
    payload: Dict[str, Any],
    *,
    now: Optional[float] = None,
) -> bool:
    """Persist one update; duplicate update IDs are harmless."""
    if isinstance(update_id, bool) or not isinstance(update_id, int):
        raise ValueError("update_id must be an integer")
    if not isinstance(payload, dict):
        raise ValueError("payload must be a JSON object")

    received_at = time.time() if now is None else float(now)
    serialized = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    async with db.transaction() as conn:
        changed = await db._execute_with_conn(
            conn,
            f"INSERT OR IGNORE INTO {TABLE_NAME} "
            "(update_id, payload, status, attempts, received_at, available_at) "
            "VALUES (?, ?, 'pending', 0, ?, ?)",
            update_id, serialized, received_at, received_at,
        )
    return changed == 1


async def claim_next_update(
    db: Any,
    *,
    now: Optional[float] = None,
    lease_seconds: float = DEFAULT_LEASE_SECONDS,
) -> Optional[Dict[str, Any]]:
    """Atomically claim the oldest ready row using a conditional update."""
    current = time.time() if now is None else float(now)
    lease = float(lease_seconds)
    if lease <= 0:
        raise ValueError("lease_seconds must be positive")

    token = secrets.token_hex(24)
    async with db.transaction() as conn:
        row = await db._fetchone_with_conn(
            conn,
            f"SELECT update_id, payload, attempts FROM {TABLE_NAME} "
            "WHERE (status = 'pending' AND available_at <= ?) "
            "OR (status = 'processing' AND "
            "(locked_until IS NULL OR locked_until <= ?)) "
            "ORDER BY received_at ASC LIMIT 1",
            current, current,
        )
        if not row:
            return None

        changed = await db._execute_with_conn(
            conn,
            f"UPDATE {TABLE_NAME} SET status = 'processing', "
            "attempts = attempts + 1, lock_token = ?, locked_until = ? "
            "WHERE update_id = ? AND ("
            "(status = 'pending' AND available_at <= ?) OR "
            "(status = 'processing' AND "
            "(locked_until IS NULL OR locked_until <= ?)))",
            token, current + lease, row["update_id"], current, current,
        )
        if changed != 1:
            return None

        return {
            "update_id": int(row["update_id"]),
            "payload": row["payload"],
            "attempts": int(row.get("attempts") or 0) + 1,
            "lock_token": token,
            "locked_until": current + lease,
        }


async def complete_update(
    db: Any, update_id: int, lock_token: str, *, now: Optional[float] = None
) -> bool:
    processed_at = time.time() if now is None else float(now)
    async with db.transaction() as conn:
        changed = await db._execute_with_conn(
            conn,
            f"UPDATE {TABLE_NAME} SET status = 'completed', "
            "processed_at = ?, locked_until = NULL, lock_token = NULL, "
            "last_error = NULL WHERE update_id = ? "
            "AND status = 'processing' AND lock_token = ?",
            processed_at, update_id, lock_token,
        )
    return changed == 1


async def retry_update(
    db: Any,
    update_id: int,
    lock_token: str,
    error: Any,
    *,
    attempts: int,
    max_attempts: int = 8,
    delay_seconds: float = 5.0,
    now: Optional[float] = None,
) -> bool:
    """Release a failed lease for retry, or park it as failed at the limit."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    current = time.time() if now is None else float(now)
    terminal = int(attempts) >= int(max_attempts)
    status = "failed" if terminal else "pending"
    available_at = current if terminal else current + max(0.0, float(delay_seconds))
    error_text = str(error)[:MAX_ERROR_LENGTH]

    async with db.transaction() as conn:
        changed = await db._execute_with_conn(
            conn,
            f"UPDATE {TABLE_NAME} SET status = ?, available_at = ?, "
            "locked_until = NULL, lock_token = NULL, last_error = ? "
            "WHERE update_id = ? AND status = 'processing' AND lock_token = ?",
            status, available_at, error_text, update_id, lock_token,
        )
    return changed == 1


async def renew_update_lease(
    db: Any,
    update_id: int,
    lock_token: str,
    *,
    now: Optional[float] = None,
    lease_seconds: float = DEFAULT_LEASE_SECONDS,
) -> bool:
    """Extend only the lease still owned by this worker token."""
    current = time.time() if now is None else float(now)
    lease = float(lease_seconds)
    if lease <= 0:
        raise ValueError("lease_seconds must be positive")
    async with db.transaction() as conn:
        changed = await db._execute_with_conn(
            conn,
            f"UPDATE {TABLE_NAME} SET locked_until = ? "
            "WHERE update_id = ? AND status = 'processing' "
            "AND lock_token = ?",
            current + lease, update_id, lock_token,
        )
    return changed == 1
