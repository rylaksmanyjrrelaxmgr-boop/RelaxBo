#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Durable delivery worker for payment confirmation notifications."""

import asyncio
import logging

from database import DB
from utils import safe_send

logger = logging.getLogger(__name__)

_BATCH_SIZE = 10
_IDLE_SLEEP_SECONDS = 5
_MAX_ATTEMPTS = 20
_LEASE_SECONDS = 120
_LEASE_HEARTBEAT_SECONDS = 30


async def _send_with_lease_heartbeat(
    bot, user_id: int, message: str, kwargs: dict,
    row_id: int, claim_token: str,
):
    """Keep the DB lease alive while Telegram delivery is in progress.

    A lost/expired lease cancels the local send task and prevents this worker
    from acknowledging the row. Cancellation cannot retract a Telegram request
    already accepted by Telegram, so delivery remains at-least-once.
    """
    send_task = asyncio.create_task(
        safe_send(bot, user_id, message, **kwargs)
    )

    async def heartbeat():
        while True:
            await asyncio.sleep(_LEASE_HEARTBEAT_SECONDS)
            renewed = await DB.renew_payment_notification_lease(
                row_id, claim_token, lease_seconds=_LEASE_SECONDS,
            )
            if not renewed:
                raise RuntimeError(
                    f"payment notification lease lost for row {row_id}"
                )

    heartbeat_task = asyncio.create_task(heartbeat())
    try:
        done, _ = await asyncio.wait(
            {send_task, heartbeat_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        # If lease renewal failed at the same moment as send completion,
        # prefer fencing over acknowledging a row no longer owned.
        if heartbeat_task in done:
            heartbeat_task.result()
        return await send_task
    finally:
        for task in (send_task, heartbeat_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(
            send_task, heartbeat_task, return_exceptions=True
        )


async def payment_notification_outbox_loop(bot) -> None:
    """Deliver committed payment notifications with renewable leases.

    A crash after Telegram accepts a message but before the sent marker commits
    can cause duplicate delivery; Telegram has no sendMessage idempotency key.
    """
    logger.info("payment notification outbox worker started")
    while True:
        processed = 0
        for _ in range(_BATCH_SIZE):
            item = await DB.claim_payment_notification(
                lease_seconds=_LEASE_SECONDS
            )
            if not item:
                break
            processed += 1
            row_id = int(item["id"])
            claim_token = str(item["claim_token"])
            user_id = int(item["user_id"])
            try:
                kwargs = {}
                parse_mode = item.get("parse_mode")
                if parse_mode:
                    kwargs["parse_mode"] = parse_mode
                sent = await _send_with_lease_heartbeat(
                    bot, user_id, str(item["message"]), kwargs,
                    row_id, claim_token,
                )
                if sent is None:
                    raise RuntimeError("safe_send returned None")
                marked = await DB.mark_payment_notification_sent(
                    row_id, claim_token
                )
                if not marked:
                    logger.warning(
                        "payment outbox sent but claim was lost before ack: row=%s",
                        row_id,
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                attempt = int(item.get("attempts") or 0) + 1
                try:
                    await DB.retry_payment_notification(
                        row_id, claim_token, attempt, str(exc),
                        max_attempts=_MAX_ATTEMPTS,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception(
                        "Could not schedule payment notification retry row=%s",
                        row_id,
                    )
                logger.warning(
                    "payment notification delivery failed row=%s attempt=%s: %s",
                    row_id, attempt, str(exc)[:300],
                )
        await asyncio.sleep(1 if processed else _IDLE_SLEEP_SECONDS)
