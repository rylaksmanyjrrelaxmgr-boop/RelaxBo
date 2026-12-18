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


async def payment_notification_outbox_loop(bot) -> None:
    """Deliver committed payment notifications with retry and lease recovery.

    The database row is the durable source of truth. A crash after Telegram
    accepts a message but before the sent marker commits can cause a duplicate
    delivery; Telegram does not expose an idempotency key for sendMessage.
    """
    logger.info("payment notification outbox worker started")
    while True:
        processed = 0
        for _ in range(_BATCH_SIZE):
            item = await DB.claim_payment_notification()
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
                sent = await safe_send(
                    bot, user_id, str(item["message"]), **kwargs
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
