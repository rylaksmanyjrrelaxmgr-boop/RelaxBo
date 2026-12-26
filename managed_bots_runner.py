#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
managed_bots_runner.py — دورة حياة البوتات المُدارة (v5.7.19)
=================================================================================
🆕 v5.7.19 (PRIVATE-TOGGLE):
    🟢 FEATURE-PRIVATE-TOGGLE: زر 💬 للتحكم بالردود في الخاص.
    • `set_respond_in_private(bid, value)` — hot-toggle.
    • `start_one` ينقل `respond_in_private` إلى bot_data.
    • `reload_messages` يحدّثها أيضاً.

✅ محفوظ من v5.7.18: HOT-TOGGLE (groups).
✅ محفوظ من v5.7.11: RETRY-WINDOW-EXTENDED.
=================================================================================
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Dict, List, Optional, Tuple

from telegram import Update
from telegram.error import (
    BadRequest,
    Conflict,
    Forbidden,
    InvalidToken,
    NetworkError,
    RetryAfter,
    TimedOut,
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    filters,
)

from config import CONFIG
from managed_bots_storage import (
    get_default_messages,
    load_managed_bots,
    load_managed_keywords,
)

logger = logging.getLogger(__name__)


_TIMEOUTS: Dict[str, float] = {
    "read_timeout": 30.0,
    "write_timeout": 30.0,
    "connect_timeout": 20.0,
    "pool_timeout": 20.0,
}

_RETRY_DELAYS: Tuple[int, ...] = (30, 60)
_INTER_START_DELAY = 0.3

_RELAX_TOKEN: str = (
    os.getenv("BOT_TOKEN", "").strip()
    or getattr(CONFIG, "TOKEN", "")
    or ""
).strip()


RUNNING: Dict[int, Application] = {}
_STOPPING_TASKS: Dict[int, asyncio.Task] = {}


def _managed_application_is_running(app: Optional[Application]) -> bool:
    """Return true only when both the PTB application and polling updater run."""
    if app is None or not bool(getattr(app, "running", False)):
        return False
    updater = getattr(app, "updater", None)
    return updater is not None and bool(getattr(updater, "running", False))


def _is_token_conflict(token: str) -> bool:
    if not _RELAX_TOKEN or not token:
        return False
    if token.strip() == _RELAX_TOKEN:
        logger.error(
            "❌ managed_bots: التوكن مطابق لتوكن Relax Manager! "
            "سيحدث Conflict — رفض التشغيل."
        )
        return True
    return False


async def _safe_cleanup(app: Optional[Application]) -> bool:
    """Best-effort cleanup; report incomplete shutdown so callers retain the handle."""
    if app is None:
        return True

    failures = []
    updater = getattr(app, "updater", None)
    if updater is not None and getattr(updater, "running", False):
        try:
            await updater.stop()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            failures.append(("updater.stop", error))
        if getattr(updater, "running", False):
            logger.error(
                "managed app cleanup incomplete: updater is still running; "
                "preserving application resources for a later stop attempt"
            )
            return False

    if getattr(app, "running", False):
        try:
            await app.stop()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            failures.append(("app.stop", error))
        if getattr(app, "running", False):
            logger.error(
                "managed app cleanup incomplete: application is still running; "
                "preserving application resources for a later stop attempt"
            )
            return False

    # PTB Application.shutdown() raises RuntimeError when initialize() never
    # completed. In that state there are no initialized PTB resources to close.
    if getattr(app, "_initialized", True) is not False:
        try:
            await app.shutdown()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            failures.append(("app.shutdown", error))

    updater_running = bool(
        updater is not None and getattr(updater, "running", False)
    )
    app_running = bool(getattr(app, "running", False))
    if failures or updater_running or app_running:
        for stage, error in failures:
            logger.error("managed app cleanup %s failed: %s", stage, error)
        logger.error(
            "managed app cleanup incomplete (updater_running=%s app_running=%s); "
            "application handle must be retained",
            updater_running, app_running,
        )
        return False
    return True


async def _retain_after_failed_cleanup(bid: int, app: Optional[Application]) -> bool:
    """Keep a partially started application reachable until cleanup is confirmed."""
    if app is None:
        return True

    existing = RUNNING.get(bid)
    if existing is not None and existing is not app:
        logger.error(
            "managed_bot #%s: refusing to replace an existing application "
            "while cleaning up a partial start",
            bid,
        )
        return False

    # Register before the first await: cancellation during cleanup must not
    # orphan a partially initialized application or its updater.
    RUNNING[bid] = app
    try:
        cleaned = await _safe_cleanup(app)
    except asyncio.CancelledError:
        logger.error(
            "managed_bot #%s: cleanup cancelled; partial application handle retained",
            bid,
        )
        raise

    if cleaned:
        if RUNNING.get(bid) is app:
            RUNNING.pop(bid, None)
        return True

    logger.error(
        "managed_bot #%s: partial application retained after failed cleanup",
        bid,
    )
    return False


async def _error_handler(update: Any, context: Any) -> None:
    err = context.error
    if isinstance(err, Conflict):
        logger.debug(
            "managed bot: Conflict (deploy in progress) — "
            "PTB retries automatically"
        )
        return
    if isinstance(err, RetryAfter):
        logger.debug("managed bot: RetryAfter %ss", err.retry_after)
    elif isinstance(err, BadRequest):
        logger.debug("managed bot: BadRequest — %s", err)
    elif isinstance(err, (TimedOut, NetworkError)):
        logger.debug("managed bot: network — %s", type(err).__name__)
    else:
        logger.warning(
            "managed bot error | %s: %s",
            type(err).__name__ if err else "?", err,
        )


def _build_application(token: str) -> Application:
    return (
        Application.builder()
        .token(token)
        .read_timeout(_TIMEOUTS["read_timeout"])
        .write_timeout(_TIMEOUTS["write_timeout"])
        .connect_timeout(_TIMEOUTS["connect_timeout"])
        .pool_timeout(_TIMEOUTS["pool_timeout"])
        .build()
    )


async def start_one(
    bid: int,
    token: str,
    *,
    max_retries: int = 3,
) -> bool:
    if not token or not token.strip():
        logger.error("start_one(#%s): token فارغ", bid)
        return False

    token = token.strip()

    if _is_token_conflict(token):
        return False

    stopping = _STOPPING_TASKS.get(bid)
    if stopping is not None:
        if not stopping.done():
            logger.warning("start_one(#%s): previous application is still stopping", bid)
            return False
        if not await stop_one(bid):
            logger.error(
                "start_one(#%s): previous application shutdown was incomplete",
                bid,
            )
            return False

    existing = RUNNING.get(bid)
    if existing is not None:
        try:
            existing_token = getattr(existing.bot, "token", "") or ""
        except Exception:
            existing_token = ""
        if existing_token == token and _managed_application_is_running(existing):
            logger.debug("start_one(#%s): يعمل مسبقاً بنفس التوكن", bid)
            return True
        if existing_token == token:
            logger.warning(
                "start_one(#%s): app is registered but application/updater "
                "is not running; attempting safe recovery",
                bid,
            )
        else:
            logger.warning("start_one(#%s): التوكن تغيّر — إعادة تشغيل", bid)
        if not await stop_one(bid):
            logger.error("start_one(#%s): refusing restart because previous app did not stop", bid)
            return False

    try:
        from handlers.handlers_managed_public import (
            make_managed_handlers,
            post_init_managed,
        )
    except ImportError as _ie:
        logger.error(
            "❌ start_one(#%s): handlers.handlers_managed_public مفقود — %s",
            bid, _ie,
        )
        return False

    stored = await load_managed_bots()
    stored_entry = stored.get(bid, {})
    messages = (
        stored_entry.get("messages")
        or get_default_messages()
    )
    name = stored_entry.get("name", "")
    respond_in_groups = bool(stored_entry.get("respond_in_groups", False))
    respond_in_private = bool(stored_entry.get("respond_in_private", True))  # 🆕
    keywords = await load_managed_keywords(bid)

    last_err: Optional[BaseException] = None

    for attempt in range(1, max_retries + 1):
        app: Optional[Application] = None
        try:
            app = _build_application(token)
            app.bot_data["managed_bid"] = bid
            app.bot_data["managed_messages"] = dict(messages)
            app.bot_data["managed_name"] = name
            app.bot_data["managed_keywords"] = dict(keywords)
            app.bot_data["respond_in_groups"] = respond_in_groups
            app.bot_data["respond_in_private"] = respond_in_private  # 🆕

            app.post_init = post_init_managed

            on_start, on_text = make_managed_handlers(bid)
            private = filters.ChatType.PRIVATE
            groups_filter = (
                filters.ChatType.GROUPS
                | filters.ChatType.SUPERGROUP
            )

            # استقبال الخاص دائماً
            app.add_handler(CommandHandler(
                "start", on_start, filters=private))
            app.add_handler(MessageHandler(
                filters.TEXT & ~filters.COMMAND & private, on_text,
            ))

            # استقبال المجموعات دائماً (Hot-toggle داخلي)
            app.add_handler(MessageHandler(
                filters.TEXT & ~filters.COMMAND & groups_filter,
                on_text,
            ))

            logger.info(
                "✅ managed_bot #%s: handlers registered | "
                "private=%s | groups=%s",
                bid, respond_in_private, respond_in_groups,
            )

            app.add_error_handler(_error_handler)

            await app.initialize()
            await app.start()
            await app.updater.start_polling(
                drop_pending_updates=True,
                allowed_updates=[Update.MESSAGE],
            )

            RUNNING[bid] = app
            logger.info(
                "✅ managed_bot #%s (@%s) started | keywords=%d | "
                "groups=%s | private=%s",
                bid, name or "?", len(keywords),
                respond_in_groups, respond_in_private,
            )
            return True

        except InvalidToken as _e:
            logger.error("❌ managed_bot #%s: توكن غير صالح — %s", bid, _e)
            if not await _retain_after_failed_cleanup(bid, app):
                return False
            return False

        except Forbidden as _e:
            logger.error("❌ managed_bot #%s: محظور — %s", bid, _e)
            if not await _retain_after_failed_cleanup(bid, app):
                return False
            return False

        except Conflict as _e:
            last_err = _e
            logger.warning(
                "⚠️ managed_bot #%s: Conflict (deploy) — retry in %ds (%d/%d)",
                bid,
                _RETRY_DELAYS[attempt - 1]
                if attempt - 1 < len(_RETRY_DELAYS)
                else _RETRY_DELAYS[-1],
                attempt, max_retries,
            )
            if not await _retain_after_failed_cleanup(bid, app):
                return False
            if attempt < max_retries:
                delay = (
                    _RETRY_DELAYS[attempt - 1]
                    if attempt - 1 < len(_RETRY_DELAYS)
                    else _RETRY_DELAYS[-1]
                )
                await asyncio.sleep(delay)
                continue

        except (NetworkError, TimedOut) as _e:
            last_err = _e
            logger.warning(
                "📡 managed_bot #%s: خطأ شبكة (%d/%d)",
                bid, attempt, max_retries,
            )
            if not await _retain_after_failed_cleanup(bid, app):
                return False
            if attempt < max_retries:
                delay = (
                    _RETRY_DELAYS[attempt - 1]
                    if attempt - 1 < len(_RETRY_DELAYS)
                    else _RETRY_DELAYS[-1]
                )
                await asyncio.sleep(delay)
                continue

        except asyncio.CancelledError:
            if not await _retain_after_failed_cleanup(bid, app):
                return False
            raise

        except Exception as _e:
            logger.error(
                "❌ managed_bot #%s: %s: %s",
                bid, type(_e).__name__, _e, exc_info=True,
            )
            if not await _retain_after_failed_cleanup(bid, app):
                return False
            return False

    logger.error(
        "❌ managed_bot #%s: فشل بعد %d محاولات — آخر خطأ: %s",
        bid, max_retries, last_err,
    )
    return False


async def stop_one(bid: int, timeout: float = 10.0) -> bool:
    """Stop a managed bot without losing its handle when shutdown is incomplete."""
    app = RUNNING.get(bid)
    task = _STOPPING_TASKS.get(bid)
    if app is None and task is None:
        return True

    if task is None:
        if app is None:
            return True

        async def _do() -> bool:
            failures = []
            updater = getattr(app, "updater", None)
            if updater is not None and getattr(updater, "running", False):
                try:
                    await updater.stop()
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    failures.append(("updater.stop", error))
                if getattr(updater, "running", False):
                    logger.error(
                        "managed_bot #%s updater remains active; "
                        "preserving application resources",
                        bid,
                    )
                    return False
            if getattr(app, "running", False):
                try:
                    await app.stop()
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    failures.append(("app.stop", error))
                if getattr(app, "running", False):
                    logger.error(
                        "managed_bot #%s application remains active; "
                        "preserving application resources",
                        bid,
                    )
                    return False
            # PTB shutdown is only valid after a successful initialize().
            if getattr(app, "_initialized", True) is not False:
                try:
                    await app.shutdown()
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    failures.append(("app.shutdown", error))

            updater_running = bool(
                updater is not None and getattr(updater, "running", False)
            )
            app_running = bool(getattr(app, "running", False))
            if failures or updater_running or app_running:
                for stage, error in failures:
                    logger.warning(
                        "stop_one(#%s) %s failed: %s", bid, stage, error
                    )
                logger.error(
                    "managed_bot #%s shutdown incomplete "
                    "(updater_running=%s app_running=%s)",
                    bid, updater_running, app_running,
                )
                return False
            return True

        task = asyncio.create_task(_do(), name=f"managed-bot-stop-{bid}")
        _STOPPING_TASKS[bid] = task

    try:
        done, pending = await asyncio.wait(
            {task}, timeout=max(0.1, float(timeout))
        )
    except asyncio.CancelledError:
        raise
    except Exception as error:
        logger.warning("stop_one(#%s) wait failed: %s", bid, error)
        return False

    if pending:
        logger.warning(
            "stop_one(#%s) still active after %.1fs; app reference retained",
            bid, timeout,
        )
        return False

    _STOPPING_TASKS.pop(bid, None)
    try:
        stopped = bool(task.result())
    except asyncio.CancelledError:
        stopped = False
    except Exception as error:
        logger.warning("stop_one(#%s) task failed: %s", bid, error)
        stopped = False

    if stopped:
        if RUNNING.get(bid) is app:
            RUNNING.pop(bid, None)
        logger.info("🛑 managed_bot #%s stopped", bid)
        return True

    logger.error("managed_bot #%s remains registered after incomplete shutdown", bid)
    return False


async def restart_one(
    bid: int,
    token: str,
    *,
    max_retries: int = 3,
) -> bool:
    if not await stop_one(bid):
        logger.error(
            "restart_one(#%s): refusing restart because previous app did not stop",
            bid,
        )
        return False
    return await start_one(bid, token, max_retries=max_retries)


async def reload_messages(bid: int) -> bool:
    app = RUNNING.get(bid)
    if app is None:
        return False

    bots = await load_managed_bots()
    entry = bots.get(bid)
    if entry is None:
        return False

    app.bot_data["managed_messages"] = dict(
        entry.get("messages") or get_default_messages()
    )
    app.bot_data["managed_name"] = entry.get("name", "")

    new_respond_groups = bool(entry.get("respond_in_groups", False))
    app.bot_data["respond_in_groups"] = new_respond_groups

    new_respond_private = bool(entry.get("respond_in_private", True))  # 🆕
    app.bot_data["respond_in_private"] = new_respond_private

    keywords = await load_managed_keywords(bid)
    app.bot_data["managed_keywords"] = dict(keywords)

    logger.debug(
        "managed_bot #%s: reloaded (messages + kw=%d + groups=%s + private=%s)",
        bid, len(keywords), new_respond_groups, new_respond_private,
    )
    return True


async def set_respond_in_groups(bid: int, value: bool) -> bool:
    app = RUNNING.get(bid)
    if app is None:
        logger.debug(
            "set_respond_in_groups(#%s): البوت غير مشغّل — "
            "الحالة ستُطبَّق عند التشغيل التالي", bid,
        )
        return False

    old = bool(app.bot_data.get("respond_in_groups", False))
    new = bool(value)
    app.bot_data["respond_in_groups"] = new

    logger.info(
        "🎛️ managed_bot #%s: respond_in_groups %s → %s (hot-toggle, no restart)",
        bid, old, new,
    )
    return True


# 🆕 v5.7.19
async def set_respond_in_private(bid: int, value: bool) -> bool:
    app = RUNNING.get(bid)
    if app is None:
        logger.debug(
            "set_respond_in_private(#%s): البوت غير مشغّل — "
            "الحالة ستُطبَّق عند التشغيل التالي", bid,
        )
        return False

    old = bool(app.bot_data.get("respond_in_private", True))
    new = bool(value)
    app.bot_data["respond_in_private"] = new

    logger.info(
        "🎛️ managed_bot #%s: respond_in_private %s → %s "
        "(hot-toggle, no restart)",
        bid, old, new,
    )
    return True


def is_running(bid: int) -> bool:
    return bid in RUNNING


def running_bids() -> List[int]:
    return sorted(RUNNING.keys())


def running_count() -> int:
    return len(RUNNING)


async def start_all_managed_bots() -> Dict[int, bool]:
    try:
        bots = await load_managed_bots()
    except Exception as _e:
        logger.error("❌ start_all_managed_bots: %s", _e)
        return {}

    if not bots:
        logger.info("ℹ️ managed_bots: لا توجد بوتات محفوظة — تخطي")
        return {}

    logger.info("🚀 managed_bots: بدء %d بوت مُدار...", len(bots))

    results: Dict[int, bool] = {}
    for bid, info in bots.items():
        ok = await start_one(bid, info.get("token", ""))
        results[bid] = ok
        await asyncio.sleep(_INTER_START_DELAY)

    started = sum(1 for v in results.values() if v)
    failed = [b for b, v in results.items() if not v]

    logger.info("✅ managed_bots: %d/%d يعمل الآن", started, len(results))
    if failed:
        logger.warning("⚠️ managed_bots: فشل تشغيل %s", failed)
    return results


async def stop_all_managed_bots(timeout: float = 15.0) -> bool:
    bids = sorted(set(RUNNING) | set(_STOPPING_TASKS))
    if not bids:
        return True
    logger.info("🛑 managed_bots: إيقاف %d بوت...", len(bids))
    try:
        results = await asyncio.gather(
            *(stop_one(bid, timeout=timeout) for bid in bids),
            return_exceptions=True,
        )
    except asyncio.CancelledError:
        raise
    except Exception as error:
        logger.warning("stop_all_managed_bots: %s", error, exc_info=True)
        return False

    failed = [
        bid for bid, result in zip(bids, results)
        if result is not True
    ]
    if failed or RUNNING or any(not task.done() for task in _STOPPING_TASKS.values()):
        logger.error(
            "managed_bots shutdown incomplete; retained=%s pending=%s",
            sorted(RUNNING), sorted(
                bid for bid, task in _STOPPING_TASKS.items() if not task.done()
            ),
        )
        return False
    logger.info("✅ managed_bots: أُوقفت كل البوتات")
    return True


__all__ = [
    "RUNNING",
    "start_one",
    "stop_one",
    "restart_one",
    "reload_messages",
    "set_respond_in_groups",
    "set_respond_in_private",  # 🆕
    "is_running",
    "running_bids",
    "running_count",
    "start_all_managed_bots",
    "stop_all_managed_bots",
]


try:
    _total_coverage = sum(
        _RETRY_DELAYS[i]
        if i < len(_RETRY_DELAYS)
        else _RETRY_DELAYS[-1]
        for i in range(2)
    )
    logger.debug(
        "🛡️ managed_bots_runner v5.7.19 "
        "(PRIVATE-TOGGLE) loaded | "
        "timeouts=%s | retry_delays=%s (coverage=%ds) | "
        "keywords_enabled=True | groups=hot(private=default_on) | "
        "private=hot(default_on) | toggle=hot(no_restart)",
        _TIMEOUTS, _RETRY_DELAYS, _total_coverage,
    )
except Exception:
    pass