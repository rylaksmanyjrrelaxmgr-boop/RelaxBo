#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Durable delivery worker for payment confirmation notifications."""

import asyncio
import html
import logging

from database import DB
from utils import safe_send

logger = logging.getLogger(__name__)

_BATCH_SIZE = 10
_IDLE_SLEEP_SECONDS = 5
_MAX_ATTEMPTS = 20


def _payment_notification_admin_ids():
    """Return configured owner/developer IDs without duplicates."""
    # Keep the worker importable in lightweight test/tools contexts where the
    # optional environment loader used by config.py is not installed.
    from config import CONFIG

    ids = set()
    for value in (
        getattr(CONFIG, "PRIMARY_OWNER_ID", 0),
        *(getattr(CONFIG, "DEVELOPER_IDS", ()) or ()),
    ):
        try:
            user_id = int(value or 0)
        except (TypeError, ValueError):
            continue
        if user_id > 0:
            ids.add(user_id)
    return sorted(ids)


async def _alert_payment_notification_dead_letter(
    bot, row_id: int, user_id: int, attempt: int, error: str,
) -> None:
    """Notify configured operators once when a row permanently enters dead."""
    admin_ids = _payment_notification_admin_ids()
    if not admin_ids:
        logger.critical(
            "payment notification dead-letter has no configured alert recipients: row=%s",
            row_id,
        )
        return

    message = (
        "🚨 <b>تعذّر تسليم إشعار دفع نهائياً</b>\n"
        f"رقم السجل: <code>{row_id}</code>\n"
        f"معرّف المستخدم: <code>{user_id}</code>\n"
        f"عدد المحاولات: <code>{attempt}</code>\n"
        f"الخطأ: <code>{html.escape(str(error)[:500])}</code>\n"
        "يرجى مراجعة السجل ومعالجة الإشعار يدوياً عند الحاجة."
    )
    for admin_id in admin_ids:
        try:
            sent = await safe_send(bot, admin_id, message, parse_mode="HTML")
            if sent is None:
                logger.warning(
                    "payment dead-letter alert was not delivered to admin=%s row=%s",
                    admin_id, row_id,
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "payment dead-letter alert failed admin=%s row=%s",
                admin_id, row_id,
            )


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
                    retry_scheduled = await DB.retry_payment_notification(
                        row_id, claim_token, attempt, str(exc),
                        max_attempts=_MAX_ATTEMPTS,
                    )
                    if retry_scheduled and attempt >= _MAX_ATTEMPTS:
                        try:
                            await _alert_payment_notification_dead_letter(
                                bot, row_id, user_id, attempt, str(exc),
                            )
                        except asyncio.CancelledError:
                            raise
                        except Exception:
                            # The database transition already succeeded. Keep
                            # alert failures distinct from retry scheduling.
                            logger.exception(
                                "Could not alert operators for payment notification dead-letter row=%s",
                                row_id,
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
