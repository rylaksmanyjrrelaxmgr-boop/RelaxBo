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
_LEASE_SECONDS = 120
_LEASE_HEARTBEAT_SECONDS = 30


async def _send_with_lease_heartbeat(
    bot, user_id: int, message: str, kwargs: dict,
    row_id: int, claim_token: str,
):
    """Keep the DB lease alive while Telegram delivery is in progress.

    Losing the lease cancels the local send and prevents acknowledgement.
    Telegram has no sendMessage idempotency key, so an accepted request whose
    response is lost can still be delivered again after the lease expires.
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
        # If the heartbeat failed at the same time as send completion, prefer
        # fencing over acknowledging a row that may no longer be ours.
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


def _payment_notification_admin_ids():
    """Return configured owner/developer IDs without duplicates."""
    from config import CONFIG

    ids = set()
    developers = getattr(CONFIG, "DEVELOPER_IDS", ()) or ()
    if isinstance(developers, (str, int)):
        developers = (developers,)
    else:
        try:
            developers = tuple(developers)
        except TypeError:
            developers = (developers,)
    for value in (
        getattr(CONFIG, "PRIMARY_OWNER_ID", 0),
        *developers,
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
    """Alert configured operators after the DB confirms terminal failure."""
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
    """Deliver committed payment notices using renewable, fenced leases."""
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
            attempt = max(1, int(item.get("attempts") or 1))
            if attempt > _MAX_ATTEMPTS:
                error = (
                    "delivery attempt budget exhausted after an expired worker lease"
                )
                try:
                    dead = await DB.retry_payment_notification(
                        row_id, claim_token, attempt, error,
                        max_attempts=_MAX_ATTEMPTS,
                    )
                    if dead:
                        await _alert_payment_notification_dead_letter(
                            bot, row_id, user_id, attempt, error,
                        )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception(
                        "Could not dead-letter expired payment notification row=%s",
                        row_id,
                    )
                continue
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
