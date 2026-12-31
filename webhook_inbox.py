"""Durable storage and worker lifecycle for Telegram webhook updates.

Updates are persisted before Telegram is acknowledged, then processed by a
lease-based worker with retry handling and database-backed deduplication.
"""
from __future__ import annotations

import asyncio
import contextvars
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
    max_attempts: Optional[int] = 8,
    delay_seconds: float = 5.0,
    now: Optional[float] = None,
) -> bool:
    """Release a failed lease for retry, or park it as failed at the limit."""
    if max_attempts is not None and max_attempts < 1:
        raise ValueError("max_attempts must be at least 1 when configured")
    current = time.time() if now is None else float(now)
    terminal = (
        max_attempts is not None
        and int(attempts) >= int(max_attempts)
    )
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


async def prune_completed_updates(
    db: Any,
    *,
    older_than_seconds: float = 7 * 24 * 60 * 60,
    now: Optional[float] = None,
) -> int:
    """Remove completed deduplication records older than the retention window."""
    cutoff = (time.time() if now is None else float(now)) - max(
        0.0, float(older_than_seconds)
    )
    async with db.transaction() as conn:
        return await db._execute_with_conn(
            conn,
            f"DELETE FROM {TABLE_NAME} "
            "WHERE status = 'completed' AND processed_at IS NOT NULL "
            "AND processed_at < ?",
            cutoff,
        )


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


# The PTB error handler marks failures in the context of the worker task.
# ContextVar keeps concurrent webhook updates isolated from one another.
_CURRENT_UPDATE_FAILURE = contextvars.ContextVar(
    "relaxbo_webhook_update_failure", default=None
)


def mark_current_update_failed(update: Any, error: Any) -> bool:
    """Record a PTB handler error for the update currently being processed."""
    state = _CURRENT_UPDATE_FAILURE.get()
    update_id = getattr(update, "update_id", None) if update is not None else None
    if not isinstance(state, dict) or update_id != state.get("update_id"):
        return False
    if state.get("error") is None:
        state["error"] = error or RuntimeError("Unknown Telegram handler error")
    return True


def _is_successful_payment_update(payload: Any) -> bool:
    """Return True for Telegram updates carrying a successful payment."""
    if not isinstance(payload, dict):
        return False
    message = payload.get("message")
    if not isinstance(message, dict):
        return False
    payment = message.get("successful_payment")
    return isinstance(payment, dict) and bool(payment)


def _is_invoice_purchase_callback_update(payload: Any) -> bool:
    """Keep purchase callbacks retryable until invoice delivery is resolved."""
    if not isinstance(payload, dict):
        return False
    callback = payload.get("callback_query")
    if not isinstance(callback, dict):
        return False
    data = callback.get("data")
    return isinstance(data, str) and data.startswith(("buy_sub_", "buy_gift:"))


def _retry_alert_milestone(attempts: int) -> bool:
    """Bound alert volume while making long-running retries visible."""
    count = int(attempts)
    return count in {5, 10, 25, 50} or (count >= 100 and count % 100 == 0)


def _retry_alert_chat_ids() -> set:
    """Resolve configured owner/developer recipients without requiring secrets."""
    try:
        from config import CONFIG
        recipients = {int(CONFIG.PRIMARY_OWNER_ID)} if CONFIG.PRIMARY_OWNER_ID > 0 else set()
        recipients.update(int(uid) for uid in CONFIG.DEVELOPER_IDS if int(uid) > 0)
        return recipients
    except Exception:
        logger.exception("Could not load webhook retry alert recipients")
        return set()


async def _notify_retry_escalation(app: Any, update_id: int, attempts: int, error: Any, payload: Any) -> None:
    """Notify configured developers at sparse milestones; never block retries."""
    if not _retry_alert_milestone(attempts):
        return
    bot = getattr(app, "bot", None)
    send_message = getattr(bot, "send_message", None)
    recipients = _retry_alert_chat_ids()
    if not callable(send_message) or not recipients:
        logger.error(
            "Webhook retry escalation has no Telegram alert route "
            "(update_id=%s attempts=%s recipients=%s)",
            update_id, attempts, len(recipients),
        )
        return
    if _is_successful_payment_update(payload):
        update_kind = "successful payment"
    elif _is_invoice_purchase_callback_update(payload):
        update_kind = "invoice purchase callback"
    else:
        update_kind = "webhook update"
    error_text = str(error).replace("\n", " ")[:300]
    message = (
        "⚠️ RelaxBo webhook update still failing and will retry automatically.\n"
        f"Update ID: {update_id}\n"
        f"Type: {update_kind}\n"
        f"Attempts: {attempts}\n"
        f"Last error: {error_text}"
    )
    for chat_id in sorted(recipients):
        try:
            await send_message(chat_id=chat_id, text=message)
        except Exception:
            logger.exception(
                "Could not send webhook retry alert to developer chat_id=%s",
                chat_id,
            )

class WebhookInboxWorker:
    """Single-task polling worker for durable Telegram webhook updates."""

    def __init__(
        self,
        app: Any,
        db: Any,
        db_type: str,
        *,
        poll_interval: float = 0.5,
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
        max_attempts: int = 8,
        update_factory: Any = None,
    ) -> None:
        self.app = app
        self.db = db
        self.db_type = db_type
        self.poll_interval = max(0.1, float(poll_interval))
        self.lease_seconds = max(30.0, float(lease_seconds))
        self.max_attempts = max(1, int(max_attempts))
        self.update_factory = update_factory
        self._task = None
        self._inflight_tasks = set()
        self._stopping = False
        self._last_cleanup_at = 0.0

    def _track_inflight(self, task: asyncio.Task) -> None:
        self._inflight_tasks.add(task)
        task.add_done_callback(self._inflight_tasks.discard)

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        if self._inflight_tasks:
            raise RuntimeError(
                "Webhook inbox cannot restart while previous update tasks remain active"
            )
        if self._task is not None and self._task.done():
            self._task = None
        await ensure_webhook_inbox_table(self.db, self.db_type)
        self._stopping = False
        self._task = asyncio.create_task(
            self._run(), name="relaxbo-webhook-inbox"
        )
        logger.info("Webhook inbox worker started")

    async def stop(self, timeout: Optional[float] = 10.0) -> bool:
        """Stop claiming work and drain active updates without cancelling them."""
        self._stopping = True
        worker_task = self._task
        tasks = set(self._inflight_tasks)
        if worker_task is not None:
            tasks.add(worker_task)
        if not tasks:
            self._task = None
            return True

        # _run processes one claimed update inline. Let it finish the handler,
        # persist completed/retry status, and stop its lease heartbeat normally.
        # Cancelling it here can replay side effects after the 120s lease expires.
        if timeout is None:
            logger.warning(
                "Webhook inbox waiting for active update(s) to finish before restart"
            )
            done, pending = await asyncio.wait(tasks)
        else:
            done, pending = await asyncio.wait(
                tasks, timeout=max(0.1, float(timeout))
            )
        self._inflight_tasks.difference_update(done)
        if pending:
            logger.error(
                "Webhook inbox graceful drain incomplete: %d task(s) still active; "
                "references retained and DB close must remain blocked",
                len(pending),
            )
            return False

        if worker_task is not None and worker_task in done:
            self._task = None
        return not self._inflight_tasks

    async def _run(self) -> None:
        while not self._stopping:
            try:
                monotonic_now = time.monotonic()
                if monotonic_now - self._last_cleanup_at >= 3600.0:
                    self._last_cleanup_at = monotonic_now
                    try:
                        await prune_completed_updates(self.db)
                    except Exception:
                        logger.exception("Webhook inbox retention cleanup failed")
                claim = await claim_next_update(
                    self.db, lease_seconds=self.lease_seconds
                )
                if claim is None:
                    await asyncio.sleep(self.poll_interval)
                    continue
                await self._process_claim(claim)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Webhook inbox worker iteration failed")
                await asyncio.sleep(min(5.0, self.poll_interval * 4))

    async def _renew_lease(self, claim: Dict[str, Any], lost_lease: asyncio.Event) -> None:
        interval = max(5.0, self.lease_seconds / 3.0)
        while not lost_lease.is_set():
            await asyncio.sleep(interval)
            try:
                renewed = await renew_update_lease(
                    self.db,
                    claim["update_id"],
                    claim["lock_token"],
                    lease_seconds=self.lease_seconds,
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Could not renew webhook lease for update_id=%s",
                    claim["update_id"],
                )
                # We cannot prove ownership after a renewal failure. Stop this
                # attempt; the durable row becomes claimable after lease expiry.
                lost_lease.set()
                return
            if not renewed:
                logger.error(
                    "Webhook lease lost for update_id=%s",
                    claim["update_id"],
                )
                lost_lease.set()
                return

    async def _process_claim(self, claim: Dict[str, Any]) -> None:
        update_id = claim["update_id"]
        payload = None
        processing_task = None
        heartbeat_task = None
        lost_lease = asyncio.Event()
        lost_waiter = asyncio.create_task(lost_lease.wait())
        state = {"update_id": update_id, "error": None}
        token = _CURRENT_UPDATE_FAILURE.set(state)
        try:
            payload = json.loads(claim["payload"])
            if self.update_factory is None:
                from telegram import Update
                update = Update.de_json(payload, self.app.bot)
            else:
                update = self.update_factory(payload, self.app.bot)
            if update is None:
                raise ValueError("Stored Telegram update could not be decoded")

            processing_task = asyncio.create_task(
                self.app.process_update(update),
                name=f"wh-inbox-{update_id}",
            )
            self._track_inflight(processing_task)
            heartbeat_task = asyncio.create_task(
                self._renew_lease(claim, lost_lease),
                name=f"wh-lease-{update_id}",
            )
            self._track_inflight(heartbeat_task)
            self._track_inflight(lost_waiter)
            done, _ = await asyncio.wait(
                (processing_task, lost_waiter),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if lost_waiter in done and lost_lease.is_set():
                if not processing_task.done() and not getattr(processing_task, "cancelling", lambda: 0)():
                    processing_task.cancel()
                done, pending = await asyncio.wait(
                    {processing_task}, timeout=2.0
                )
                if pending:
                    logger.error(
                        "Webhook update handler %s remains active after lease loss; "
                        "worker will not claim another update until it exits",
                        update_id,
                    )
                    # Do not let this worker process another update while the
                    # previous handler may still be applying side effects.
                    await processing_task
                return

            await processing_task
            if state["error"] is not None:
                raise RuntimeError(
                    f"Telegram handler failed: {state['error']}"
                ) from state["error"]

            if not await complete_update(
                self.db, update_id, claim["lock_token"]
            ):
                logger.warning(
                    "Webhook update completion rejected (lease no longer owned): %s",
                    update_id,
                )
        except asyncio.CancelledError:
            if processing_task is not None and not processing_task.done():
                if not processing_task.cancelling():
                    processing_task.cancel()
                done, pending = await asyncio.wait(
                    {processing_task}, timeout=2.0
                )
                if pending:
                    logger.error(
                        "Webhook update handler %s is still stopping; "
                        "task reference retained",
                        update_id,
                    )
            raise
        except Exception as error:
            logger.exception("Webhook update %s failed", update_id)
            try:
                retry_scheduled = await retry_update(
                    self.db,
                    update_id,
                    claim["lock_token"],
                    error,
                    attempts=claim["attempts"],
                    # A successful-payment update represents money already
                    # charged. A purchase callback also owns a durable invoice
                    # request: keep retrying it until Telegram delivery is
                    # resolved, rather than requiring an operator to replay it.
                    max_attempts=(
                        None
                        if (
                            _is_successful_payment_update(payload)
                            or _is_invoice_purchase_callback_update(payload)
                        )
                        else self.max_attempts
                    ),
                    delay_seconds=min(60.0, 2.0 ** max(0, claim["attempts"] - 1)),
                )
                if retry_scheduled:
                    await _notify_retry_escalation(
                        self.app, update_id, claim["attempts"], error, payload
                    )
            except Exception:
                logger.exception("Could not schedule retry for update_id=%s", update_id)
        finally:
            _CURRENT_UPDATE_FAILURE.reset(token)
            if not lost_waiter.done():
                lost_waiter.cancel()
            if heartbeat_task is not None and not heartbeat_task.done():
                if not getattr(heartbeat_task, "cancelling", lambda: 0)():
                    heartbeat_task.cancel()
                done, pending = await asyncio.wait(
                    {heartbeat_task}, timeout=1.0
                )
                if pending:
                    logger.error(
                        "Webhook lease task for update %s is still stopping",
                        update_id,
                    )
            await asyncio.wait({lost_waiter}, timeout=0.1)


_WEBHOOK_INBOX_WORKER = None


async def start_webhook_inbox_worker(app: Any, db: Any, db_type: str) -> None:
    """Start only after any previous worker and child tasks have stopped."""
    global _WEBHOOK_INBOX_WORKER
    if _WEBHOOK_INBOX_WORKER is not None:
        stopped = await _WEBHOOK_INBOX_WORKER.stop()
        if not stopped:
            raise RuntimeError(
                "Previous webhook inbox worker is still active; refusing duplicate start"
            )
        _WEBHOOK_INBOX_WORKER = None
    worker = WebhookInboxWorker(app, db, db_type)
    await worker.start()
    _WEBHOOK_INBOX_WORKER = worker


async def stop_webhook_inbox_worker(timeout: Optional[float] = 10.0) -> bool:
    """Stop the worker before closing application/database resources."""
    global _WEBHOOK_INBOX_WORKER
    worker = _WEBHOOK_INBOX_WORKER
    if worker is None:
        return True
    stopped = await worker.stop(timeout=timeout)
    if stopped and _WEBHOOK_INBOX_WORKER is worker:
        _WEBHOOK_INBOX_WORKER = None
    return stopped
