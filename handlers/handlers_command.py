#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
handlers_command.py - معالجات الأوامر (CommandHandlers) - v7.7.10
===================================================================================
🆕 v7.7.10 (INTEGRATION-ALIGNED):
    🟢 ALIGN-1: توثيق التوافق مع bot.py v5.6.32 + handlers_analytics v1.3.2
        + db_diagnostics v7.2.20 (لا تغييرات منطقية — الملف سليم).

    🟢 AUDIT-1: فحص كامل للمنطق (13 نقطة) — لا أخطاء قاتلة.

    🟢 BEACON: تحسين Load Beacon ليعكس التكامل الحالي.

🆕 v7.7.9 (COUNT-USER-GROUPS):
    🟢 FIX-GC-10: start() — استخدام DB.count_user_groups(user_id)
        بدل len(DB.get_user_groups(user_id)).

🆕 v7.7.8 (GROUPS-COUNT-SOURCE-FIX):
    🔴 FIX-GC-9: start() — قراءة groups_count عبر DB.get_user_groups()
        بدل SELECT COUNT(*) FROM user_groups_link.

🆕 v7.7.7 (UNIFIED-INVALIDATOR):
    🟡 FIX-GC-5: _invalidate_groups_caches → _invalidate_user_caches.
    🟡 FIX-GC-6: alias للتوافق الخلفي.
    🟡 FIX-GC-7: استيرادات محمية لـ user_cache.
    🟡 FIX-GC-8: تحديث Header + Beacon.

🆕 v7.7.6 (GROUPS-COUNT-FIX):
    🔴 FIX-GC-1: start() — قراءة groups_count مباشرة (استُبدلت).
    🔴 FIX-GC-2: syncgroup() — إبطال user_cache.
    🟡 FIX-GC-3: _invalidate_user_caches موحّدة.

🆕 v7.7.5 (UNDEFINED-REF-FIX + CONTEST-CLEANUP-FIX):
    🔴 FIX-10..FIX-14.

🆕 v7.7.4 (FSM-HANDLERS-POLISH): FIX-1..FIX-9.
🆕 v7.7.3 (FIX-C1 — LARGE): CommandHandlers.handle_text fallback.
🆕 v7.7.2 (PERF-FIXES): PERF-1..4.
🆕 v7.7.1 (L1 REVIEW FIXES): L1..L6.
🆕 v7.7.0 (POST-REVIEW POLISH): K1-K13.
🆕 v7.6.9 (DEEP REVIEW FIXES): J1..J13.
===================================================================================
"""

import asyncio
import re
import time
import inspect
import logging
from datetime import timedelta
from typing import Optional, List, Set, Tuple, Any
from html import escape, unescape

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes
from telegram.error import BadRequest, TimedOut

try:
    from telegram import LinkPreviewOptions
    _HAS_LINK_PREVIEW_OPTIONS = True
except ImportError:
    LinkPreviewOptions = None
    _HAS_LINK_PREVIEW_OPTIONS = False

from config import CONFIG, PATHS
from database import DB, TimeUtils
from utils import (
    is_authorized_in_group,
    check_bot_permissions, invalidate_auth_cache, apply_penalty,
    get_text, StateManager, UserState,
    KeyboardFactory, TranslationManager, CB,
    export_auto_replies,
    safe_send,
    invalidate_banned_words_cache_async,
    invalidate_publish_channels_cache,
)

try:
    from cache import user_cache
except ImportError:
    try:
        from cache import user_cache as _uc_alias  # noqa: F401
        user_cache = _uc_alias
    except Exception:
        user_cache = None

try:
    from cache import invalidate_user_cache as _invalidate_user_cache_async
except ImportError:
    _invalidate_user_cache_async = None

logger = logging.getLogger(__name__)

# ═══════════════════════════════════════════════════════════════════
# ثوابت
# ═══════════════════════════════════════════════════════════════════

ANONYMOUS_BOT_ID = 1087968824
CHANNEL_BOT_ID = 136817688

_BOT_SENDER_IDS = frozenset({ANONYMOUS_BOT_ID, CHANNEL_BOT_ID})

TELEGRAM_MESSAGE_LIMIT = 4096
TELEGRAM_BUTTON_TEXT_LIMIT = 64
DB_DIAG_SPLIT_DELAY = 0.35

SEND_READ_TIMEOUT = 20.0
SEND_WRITE_TIMEOUT = 20.0
SEND_CONNECT_TIMEOUT = 15.0
SEND_POOL_TIMEOUT = 10.0
SEND_MAX_RETRIES = 2
SEND_RETRY_DELAY = 1.5

_SEND_TIMEOUT_KWARGS = {
    "read_timeout": SEND_READ_TIMEOUT,
    "write_timeout": SEND_WRITE_TIMEOUT,
    "connect_timeout": SEND_CONNECT_TIMEOUT,
    "pool_timeout": SEND_POOL_TIMEOUT,
}

_SEND_FALLBACK_TIMEOUT_KWARGS = {
    "read_timeout": 10.0,
    "write_timeout": 10.0,
    "connect_timeout": 8.0,
    "pool_timeout": 5.0,
}

CONTEST_DESC_DISPLAY_MAX = 80
CONTEST_QUESTION_DISPLAY_MAX = 60

_FORCE_SUB_FAILS_OPEN = True

_FORCE_SUB_UD_KEY = '_force_sub_check'
_FORCE_SUB_UD_TTL = 3600

_HTML_TAG_RE = re.compile(r'</?[a-zA-Z][a-zA-Z0-9]*(\s[^<>]*)?/?>')
_HTML_STRIP_RE = re.compile(r'<[^>]+>')
_HTML_OPEN_NAME_RE = re.compile(r'<([a-zA-Z][a-zA-Z0-9]*)')
_HTML_CLOSE_NAME_RE = re.compile(r'</([a-zA-Z][a-zA-Z0-9]*)')

_VOID_HTML_TAGS = frozenset({
    'br', 'hr', 'img', 'input', 'meta', 'link', 'area', 'base',
    'col', 'embed', 'source', 'track', 'wbr',
})

_TME_INVALID_SEGMENTS = frozenset({
    'c', 'joinchat', 'addstickers', 'addemoji',
})

_PARSE_ERROR_KEYWORDS = (
    "can't parse",
    "can't find end tag",
    "unsupported start tag",
    "unclosed tag",
    "invalid entity",
)

_SECURITY_LANG_SUPPORT: Optional[bool] = None

_CONTEST_UD_KEYS = (
    'contest_title', 'contest_desc', 'contest_prize',
    'contest_end_date', 'contest_type',
    'contest_question', 'contest_correct_answer',
)


def _is_parse_error(err_str: str) -> bool:
    low = (err_str or "").lower()
    return any(k in low for k in _PARSE_ERROR_KEYWORDS)


def _strip_html_tags(s: str) -> str:
    if not s:
        return s
    try:
        return unescape(_HTML_STRIP_RE.sub('', s))
    except Exception:
        return s


def _find_last_unclosed_lt(s: str) -> int:
    if not s:
        return -1

    stack: List[Tuple[int, str]] = []
    try:
        for m in _HTML_TAG_RE.finditer(s):
            tag = m.group(0)

            if tag.startswith('</'):
                close_match = _HTML_CLOSE_NAME_RE.match(tag)
                if not close_match:
                    continue
                close_name = close_match.group(1).lower()
                for i in range(len(stack) - 1, -1, -1):
                    if stack[i][1] == close_name:
                        del stack[i:]
                        break

            elif tag.endswith('/>'):
                continue

            else:
                open_match = _HTML_OPEN_NAME_RE.match(tag)
                if open_match:
                    name = open_match.group(1).lower()
                    if name in _VOID_HTML_TAGS:
                        continue
                    stack.append((m.start(), name))
    except Exception:
        return -1

    if stack:
        return stack[-1][0]

    last_lt = s.rfind('<')
    if last_lt >= 0 and s.find('>', last_lt) < 0:
        frag = s[last_lt:last_lt + 30]
        if re.match(r'</?[a-zA-Z]', frag):
            return last_lt

    return -1


def _no_preview_kwargs() -> dict:
    if _HAS_LINK_PREVIEW_OPTIONS:
        try:
            return {"link_preview_options": LinkPreviewOptions(is_disabled=True)}
        except Exception:
            pass
    return {"disable_web_page_preview": True}


def _is_chat_id(s: str) -> bool:
    if not s:
        return False
    if s.startswith('-'):
        return s[1:].isdigit()
    return s.isdigit()


def _pct(v, default: float = 0.0) -> float:
    if v is None:
        return default
    try:
        result = float(v)
    except (TypeError, ValueError):
        return default
    if result < 0:
        logger.debug(f"_pct: negative value clamped | raw={v!r}")
        return 0.0
    return result


async def _safe_fetchall(query: str, params: tuple = ()) -> list:
    try:
        result = await DB.fetchall(query, params)
        return list(result) if result else []
    except Exception as e:
        logger.debug(f"_safe_fetchall failed: {type(e).__name__}")
        return []


def _security_supports_lang() -> bool:
    global _SECURITY_LANG_SUPPORT
    if _SECURITY_LANG_SUPPORT is None:
        try:
            sig = inspect.signature(KeyboardFactory._format_security_text)
            _SECURITY_LANG_SUPPORT = 'lang' in sig.parameters
        except (TypeError, ValueError):
            _SECURITY_LANG_SUPPORT = False
    return _SECURITY_LANG_SUPPORT


try:
    from handlers.handlers_message import analyze_sentiment
    _MOOD_AVAILABLE = True
except ImportError:
    try:
        from handlers_message import analyze_sentiment
        _MOOD_AVAILABLE = True
    except ImportError:
        analyze_sentiment = None
        _MOOD_AVAILABLE = False

_STALE_KEYS_ON_START = (
    'sec_chat', 'security_chat_id', 'adv_chat', 'auto_chat',
    'schedule_ch', 'ban_chat', 'contest_join', 'log_group_id',
    'pin_msg_id', 'channel_page', 'post_page', 'adm_ch_page',
    'adm_gr_page', 'auto_keyword', 'contest_id', 'contest_title',
    'contest_desc', 'contest_prize', 'pending_action', 'sched_ch',
)


def _clear_stale_state(user_id: int, context) -> None:
    try:
        StateManager.clear(user_id)
    except Exception as e:
        logger.debug(f"StateManager.clear({user_id}) failed: {e}")

    ud = getattr(context, 'user_data', None)
    if ud is None:
        return

    try:
        for k in _STALE_KEYS_ON_START:
            ud.pop(k, None)
        for k in list(ud.keys()):
            if isinstance(k, str) and k.startswith('last_cb_'):
                ud.pop(k, None)
    except Exception as e:
        logger.debug(f"_clear_stale_state user_data failed: {e}")


# ═══════════════════════════════════════════════════════════════════
# إبطال موحّد للكاشات
# ═══════════════════════════════════════════════════════════════════
async def _invalidate_user_caches(
    user_ids: List[int],
    chat_id: Optional[int] = None,
) -> int:
    """إبطال موحّد: user_cache + auth_cache + force_sub."""
    if not user_ids:
        return 0

    seen = set()
    clean_ids: List[int] = []
    for uid in user_ids:
        try:
            iuid = int(uid)
        except (TypeError, ValueError):
            continue
        if iuid <= 0:
            continue
        if iuid in seen:
            continue
        seen.add(iuid)
        clean_ids.append(iuid)

    if not clean_ids:
        return 0

    success_count = 0

    for uid in clean_ids:
        invalidated = False

        if user_cache is not None:
            try:
                result = user_cache.invalidate(uid)
                if asyncio.iscoroutine(result):
                    await result
                invalidated = True
            except Exception as e:
                logger.debug(
                    f"_invalidate_user_caches user_cache({uid}): {e}")

        if not invalidated and _invalidate_user_cache_async is not None:
            try:
                result = _invalidate_user_cache_async(uid)
                if asyncio.iscoroutine(result):
                    await result
                invalidated = True
            except Exception as e:
                logger.debug(
                    f"_invalidate_user_caches async_direct({uid}): {e}")

        if invalidated:
            success_count += 1

    if chat_id is not None:
        for uid in clean_ids:
            try:
                invalidate_auth_cache(chat_id, uid)
            except Exception as e:
                logger.debug(
                    f"_invalidate_user_caches auth({chat_id},{uid}): {e}")

    try:
        for uid in clean_ids:
            try:
                _invalidate_force_sub_cache(uid)
            except Exception:
                pass
    except Exception:
        pass

    return success_count


_invalidate_groups_caches = _invalidate_user_caches


class _Timed:
    __slots__ = ('_label', '_t0', '_prefix')

    def __init__(self, label: str, prefix: str = "⏱️ [START]"):
        self._label = label
        self._prefix = prefix
        self._t0 = 0.0

    def __enter__(self):
        self._t0 = time.monotonic()
        return self

    def __exit__(self, exc_type, exc, tb):
        elapsed_ms = (time.monotonic() - self._t0) * 1000
        if exc is None:
            logger.info(f"{self._prefix} {self._label}: {elapsed_ms:.0f}ms")
        else:
            logger.info(
                f"{self._prefix} {self._label}: {elapsed_ms:.0f}ms "
                f"(FAILED: {type(exc).__name__})"
            )
        return False


_NOTIFY_TASKS: Set[asyncio.Task] = set()
_AUTO_DELETE_TASKS: Set[asyncio.Task] = set()


def _spawn_notify_dev_log(context, text: str) -> None:
    try:
        task = asyncio.create_task(_notify_dev_log(context, text))
        _NOTIFY_TASKS.add(task)

        def _cleanup(t: asyncio.Task) -> None:
            _NOTIFY_TASKS.discard(t)
            try:
                if not t.cancelled() and t.exception():
                    logger.warning(
                        "notify_dev_log task failed: %s", t.exception()
                    )
            except Exception:
                pass

        task.add_done_callback(_cleanup)
    except Exception as _e:
        logger.warning("_spawn_notify_dev_log create_task failed: %s", _e)


def _safe_mtime(p):
    try:
        return p.stat().st_mtime
    except (OSError, FileNotFoundError):
        return 0


def _get_field(row, key, default=None):
    if row is None:
        return default
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        return row[key]
    except (KeyError, TypeError, IndexError):
        return default


def _row_to_dict(row) -> dict:
    if row is None:
        return {}
    if isinstance(row, dict):
        return row
    try:
        return dict(row)
    except (TypeError, ValueError):
        return {}


def _mask_id(id_value, prefix=3, suffix=2):
    if id_value is None:
        return "***"
    s = str(id_value)
    if len(s) <= prefix + suffix:
        return "***"
    return s[:prefix] + "***" + s[-suffix:]


def _is_anonymous_sender(update: Update) -> bool:
    if not update or not update.effective_user:
        return False
    return (
        update.effective_user.id == ANONYMOUS_BOT_ID
        and getattr(update.effective_user, 'is_bot', False)
    )


def _resolve_target_id(
    update, context, *, prefer_chat: bool = False
) -> Optional[int]:
    if not prefer_chat:
        try:
            q = getattr(update, 'callback_query', None) if update else None
            if q and getattr(q, 'message', None):
                msg_chat = q.message.chat
                if msg_chat and getattr(msg_chat, 'id', None):
                    return msg_chat.id
        except Exception:
            pass

    if prefer_chat:
        try:
            if update and update.effective_chat and update.effective_chat.id:
                return update.effective_chat.id
        except Exception:
            pass

    try:
        if update and update.effective_user and update.effective_user.id:
            uid = update.effective_user.id
            if uid not in _BOT_SENDER_IDS:
                return uid
    except Exception:
        pass

    try:
        if update and update.effective_chat and update.effective_chat.id:
            return update.effective_chat.id
    except Exception:
        pass

    return None


async def _safe_send_message(bot, chat_id, text, **extra):
    parse_mode = extra.get('parse_mode')

    for attempt in range(SEND_MAX_RETRIES + 1):
        try:
            kwargs = dict(_SEND_TIMEOUT_KWARGS)
            kwargs.update(extra)
            return await bot.send_message(
                chat_id=chat_id, text=text, **kwargs
            )
        except BadRequest as e:
            if parse_mode and _is_parse_error(str(e)):
                plain = _strip_html_tags(text)
                fallback_kwargs_base = {
                    k: v for k, v in extra.items()
                    if k != 'parse_mode'
                }
                for fb_attempt in range(SEND_MAX_RETRIES + 1):
                    try:
                        kwargs = dict(_SEND_FALLBACK_TIMEOUT_KWARGS)
                        kwargs.update(fallback_kwargs_base)
                        return await bot.send_message(
                            chat_id=chat_id, text=plain, **kwargs
                        )
                    except TimedOut as fb_e:
                        if fb_attempt < SEND_MAX_RETRIES:
                            wait = SEND_RETRY_DELAY * (fb_attempt + 1)
                            logger.warning(
                                f"⏱️ send_message parse-fallback timed out "
                                f"(attempt {fb_attempt+1}/"
                                f"{SEND_MAX_RETRIES+1}), retry in {wait:.1f}s"
                            )
                            await asyncio.sleep(wait)
                            continue
                        logger.error(
                            f"❌ parse-fallback FAILED after retries: {fb_e}"
                        )
                        return None
                    except Exception as inner_e:
                        logger.error(
                            f"❌ send_message parse fallback failed: {inner_e}"
                        )
                        return None
                return None
            logger.error(f"❌ send_message BadRequest (non-parse): {e}")
            return None
        except TimedOut as e:
            if attempt < SEND_MAX_RETRIES:
                wait = SEND_RETRY_DELAY * (attempt + 1)
                logger.warning(
                    f"⏱️ send_message timed out "
                    f"(attempt {attempt+1}/{SEND_MAX_RETRIES+1}), "
                    f"retrying in {wait:.1f}s..."
                )
                await asyncio.sleep(wait)
                continue
            logger.error(
                f"❌ send_message FAILED after "
                f"{SEND_MAX_RETRIES+1} attempts: {e}"
            )
            return None
        except Exception as e:
            logger.error(f"❌ send_message error (non-timeout): {e}")
            return None
    return None


async def _notify_dev_log(context, text: str) -> None:
    try:
        log_ch = ''
        try:
            if hasattr(DB, 'get_dev_log_channel'):
                log_ch = await DB.get_dev_log_channel()
        except Exception as e:
            logger.debug(f"get_dev_log_channel failed: {e}")

        if not log_ch:
            try:
                log_ch = await DB.get_log_channel()
            except Exception as e:
                logger.debug(f"get_log_channel failed: {e}")

        if not log_ch:
            return

        ch_str = str(log_ch).strip()
        if not ch_str:
            return

        if _is_chat_id(ch_str):
            target = int(ch_str)
        elif ch_str.startswith('@'):
            target = ch_str
        elif ch_str.startswith(('https://', 'http://')):
            cleaned = ch_str.split('?', 1)[0].split('#', 1)[0].rstrip('/')
            parts = cleaned.split('/')

            if len(parts) < 4:
                logger.debug(
                    "notify_dev_log: URL قصير جداً | %s", ch_str
                )
                return

            host = parts[2].lower()
            if host not in ('t.me', 'telegram.me'):
                logger.debug(
                    "notify_dev_log: host غير مدعوم (%s) | %s",
                    host, ch_str,
                )
                return

            seg = parts[3].lower()

            if seg in _TME_INVALID_SEGMENTS:
                logger.debug(
                    "notify_dev_log: مسار داخلي (%s) | %s",
                    seg, ch_str,
                )
                return

            if seg == 's':
                if len(parts) < 5 or not parts[4]:
                    logger.debug(
                        "notify_dev_log: t.me/s بدون قناة | %s",
                        ch_str,
                    )
                    return
                tail = parts[4]
            else:
                tail = parts[3]

            if not tail or tail.startswith('+'):
                logger.debug(
                    "notify_dev_log: invite أو فارغ | %s", ch_str
                )
                return

            if tail.startswith('@'):
                tail = tail[1:]

            target = (
                f"@{tail}"
                if not _is_chat_id(tail)
                else int(tail)
            )
        else:
            target = f"@{ch_str}"

        kwargs = {"parse_mode": 'HTML'}
        kwargs.update(_no_preview_kwargs())

        await _safe_send_message(context.bot, target, text, **kwargs)
    except Exception as e:
        logger.warning(f"notify_dev_log FAILED: {e}", exc_info=True)


async def _trans(key: str, lang: str, default: str = "") -> str:
    if not key:
        return default or ""

    try:
        if lang and lang != 'off':
            text = TranslationManager.get_text(lang, key)
            if text and text != key:
                return text
    except Exception as e:
        logger.debug(f"_trans({key}, {lang}) TranslationManager: {e}")

    try:
        if lang and lang != 'off':
            text = await get_text(lang, key)
            if text and text != key:
                return text
    except Exception as e:
        logger.debug(f"_trans({key}, {lang}) get_text: {e}")

    return default or key


async def _get_lang(user_id: int) -> str:
    try:
        if user_cache is not None:
            data = await user_cache.get_or_load(user_id, DB)
            if data and isinstance(data, dict):
                lang = data.get('language')
                if lang:
                    return lang
    except Exception as e:
        logger.debug(f"user_cache.get_or_load({user_id}): {e}")

    try:
        return await DB.get_user_language(user_id) or 'ar'
    except Exception as e:
        logger.debug(f"get_user_language({user_id}): {e}")
        return 'ar'


async def _delete_message_after(bot, chat_id: int, message_id: int, delay: int = 10):
    try:
        safe_delay = max(0, int(delay))
        if safe_delay > 0:
            await asyncio.sleep(safe_delay)
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception as e:
        logger.debug(f"حذف تلقائي فشل: {e}")


def _spawn_auto_delete(bot, chat_id: int, message_id: int, delay: int) -> None:
    try:
        task = asyncio.create_task(
            _delete_message_after(bot, chat_id, message_id, delay)
        )
        _AUTO_DELETE_TASKS.add(task)

        def _cleanup(t):
            _AUTO_DELETE_TASKS.discard(t)
            try:
                if not t.cancelled() and t.exception():
                    logger.warning("auto_delete task failed: %s", t.exception())
            except Exception:
                pass

        task.add_done_callback(_cleanup)
    except Exception as e:
        logger.warning(f"_spawn_auto_delete create_task failed: {e}")


async def _send_and_auto_delete(
    context, chat_id: int, text: str,
    reply_markup=None, parse_mode=None, delay: int = 10,
):
    msg = await _safe_send_message(
        context.bot, chat_id, text,
        reply_markup=reply_markup, parse_mode=parse_mode,
    )

    if msg is None:
        logger.error(
            f"❌ _send_and_auto_delete: فشل كامل "
            f"(chat={chat_id}, parse_mode={parse_mode})"
        )
        return None

    _spawn_auto_delete(context.bot, chat_id, msg.message_id, delay)
    return msg


async def _safe_edit_or_send(update, context, text, reply_markup=None, parse_mode=None):
    query = update.callback_query
    prefer_chat = query is None
    target = _resolve_target_id(
        update, context, prefer_chat=prefer_chat
    )

    if target is None:
        logger.error("❌ _safe_edit_or_send: لا يمكن تحديد chat_id")
        return False

    if query and query.message:
        for attempt in range(SEND_MAX_RETRIES + 1):
            try:
                kwargs = dict(_SEND_TIMEOUT_KWARGS)
                await query.edit_message_text(
                    text, reply_markup=reply_markup,
                    parse_mode=parse_mode, **kwargs
                )
                return True
            except BadRequest as e:
                err = str(e).lower()
                if "message is not modified" in err:
                    return True
                if _is_parse_error(err):
                    try:
                        plain_text = _strip_html_tags(text)
                        await query.edit_message_text(
                            plain_text, reply_markup=reply_markup,
                            parse_mode=None,
                            **dict(_SEND_TIMEOUT_KWARGS)
                        )
                        return True
                    except Exception:
                        pass
                logger.debug(f"edit فشل: {e}")
                break
            except TimedOut:
                if attempt < SEND_MAX_RETRIES:
                    wait = SEND_RETRY_DELAY * (attempt + 1)
                    logger.warning(
                        f"⏱️ edit_message_text timed out "
                        f"(attempt {attempt+1}/{SEND_MAX_RETRIES+1}), "
                        f"retry in {wait:.1f}s"
                    )
                    await asyncio.sleep(wait)
                    continue
                logger.warning("⏱️ edit timed out — fallback to send")
                break
            except Exception as e:
                logger.debug(f"edit error: {e}")
                break

    msg = await _safe_send_message(
        context.bot, target, text,
        reply_markup=reply_markup, parse_mode=parse_mode,
    )
    if msg:
        return True

    logger.error(f"❌ _safe_edit_or_send: فشل كامل target={target}")
    return False


_force_sub_cache: dict = {}
_FORCE_SUB_CACHE_TTL = 180
_FORCE_SUB_CACHE_MAX = 10_000

_force_channel_cache: dict = {}
_FORCE_CHANNEL_CACHE_TTL = 1800
_FORCE_CHANNEL_CACHE_MAX = 500


def _normalize_force_ch(force_ch: str) -> str:
    if not force_ch:
        return ""
    return str(force_ch).strip().removeprefix('@')


def _force_sub_cache_set(key, value):
    if (
        key not in _force_sub_cache
        and len(_force_sub_cache) >= _FORCE_SUB_CACHE_MAX
    ):
        try:
            oldest = sorted(
                _force_sub_cache.items(),
                key=lambda x: x[1][0]
            )
            remove_n = max(1, len(oldest) // 4)
            for k, _ in oldest[:remove_n]:
                _force_sub_cache.pop(k, None)
        except Exception:
            _force_sub_cache.clear()
    _force_sub_cache[key] = value


def _force_channel_cache_set(key, value):
    if (
        key not in _force_channel_cache
        and len(_force_channel_cache) >= _FORCE_CHANNEL_CACHE_MAX
    ):
        try:
            oldest = sorted(
                _force_channel_cache.items(),
                key=lambda x: x[1][0]
            )
            remove_n = max(1, len(oldest) // 4)
            for k, _ in oldest[:remove_n]:
                _force_channel_cache.pop(k, None)
        except Exception:
            _force_channel_cache.clear()
    _force_channel_cache[key] = value


async def _get_force_channel_cached(bot, force_ch: str):
    norm = _normalize_force_ch(force_ch)
    if not norm:
        return None

    now = time.time()
    cached = _force_channel_cache.get(norm)
    if cached:
        ts, chat = cached
        if now - ts < _FORCE_CHANNEL_CACHE_TTL:
            return chat

    try:
        if _is_chat_id(norm):
            chat = await bot.get_chat(int(norm))
        else:
            chat = await bot.get_chat(f"@{norm}")
        _force_channel_cache_set(norm, (now, chat))
        return chat
    except Exception as e:
        logger.debug(f"⚠️ get_chat فشل ({norm}): {e}")
        if cached:
            return cached[1]
        return None


async def _check_force_subscription_cached(bot, user_id: int, force_ch: str) -> bool:
    norm = _normalize_force_ch(force_ch)
    if not norm:
        return _FORCE_SUB_FAILS_OPEN

    now = time.time()
    cache_key = (user_id, norm)
    cached = _force_sub_cache.get(cache_key)
    if cached:
        ts, is_subscribed = cached
        if now - ts < _FORCE_SUB_CACHE_TTL:
            return is_subscribed

    try:
        if _is_chat_id(norm):
            target = int(norm)
        else:
            target = f"@{norm}"
        member = await bot.get_chat_member(target, user_id)
        is_subscribed = member.status in ('member', 'administrator', 'creator')
        _force_sub_cache_set(cache_key, (now, is_subscribed))
        return is_subscribed
    except Exception as e:
        logger.debug(f"⚠️ get_chat_member فشل ({norm}): {e}")
        return _FORCE_SUB_FAILS_OPEN


def _invalidate_force_sub_cache(user_id: int = None):
    if user_id is None:
        _force_sub_cache.clear()
        _force_channel_cache.clear()
    else:
        keys_to_del = [k for k in _force_sub_cache if k[0] == user_id]
        for k in keys_to_del:
            _force_sub_cache.pop(k, None)


async def _check_force_sub_via_ud(
    context, user_id: int, force_ch: str
) -> bool:
    ud = getattr(context, 'user_data', None)
    if ud is None:
        return await _check_force_subscription_cached(
            context.bot, user_id, force_ch
        )

    now_ts = time.time()
    cached = ud.get(_FORCE_SUB_UD_KEY)
    if isinstance(cached, tuple) and len(cached) == 2:
        ts, is_sub = cached
        try:
            if now_ts - float(ts) < _FORCE_SUB_UD_TTL:
                return bool(is_sub)
        except (TypeError, ValueError):
            pass

    is_sub = await _check_force_subscription_cached(
        context.bot, user_id, force_ch
    )
    try:
        ud[_FORCE_SUB_UD_KEY] = (now_ts, bool(is_sub))
    except Exception:
        pass
    return is_sub


async def _send_long_report(
    context,
    chat_id: int,
    text: str,
    parse_mode: Optional[str] = 'HTML',
    limit: int = TELEGRAM_MESSAGE_LIMIT,
    split_delay: float = DB_DIAG_SPLIT_DELAY,
) -> int:
    if not text:
        return 0

    safe_limit = max(1, limit - 200)

    if len(text) <= safe_limit:
        msg = await _safe_send_message(
            context.bot, chat_id, text, parse_mode=parse_mode,
        )
        if msg:
            return 1
        return 0

    parts = _split_text_for_telegram(text, limit=limit)
    total = len(parts)
    sent = 0

    for i, part in enumerate(parts, 1):
        html_header = f"<i>({i}/{total})</i>\n"
        plain_header = f"({i}/{total})\n"

        body = part
        max_body_len = limit - len(html_header) - 10
        if len(body) > max_body_len:
            cut = max_body_len
            unclosed = _find_last_unclosed_lt(body[:cut])
            if unclosed > 0:
                cut = unclosed
            body = body[:cut].rstrip()

        html_full = f"{html_header}{body}"
        plain_body = _strip_html_tags(body)
        plain_full = f"{plain_header}{plain_body}"

        msg = await _safe_send_message(
            context.bot, chat_id, html_full, parse_mode=parse_mode,
        )
        if msg:
            sent += 1
        elif parse_mode:
            msg = await _safe_send_message(
                context.bot, chat_id, plain_full, parse_mode=None,
            )
            if msg:
                sent += 1

        if i < total:
            await asyncio.sleep(split_delay)

    return sent


def _split_text_for_telegram(
    text: str,
    limit: int = TELEGRAM_MESSAGE_LIMIT,
) -> List[str]:
    if not text:
        return [""]

    if len(text) <= limit:
        return [text]

    safe_limit = max(1, limit - 200)

    parts: List[str] = []
    remaining = text

    while len(remaining) > safe_limit:
        cut = remaining.rfind("\n", 0, safe_limit)
        if cut < safe_limit // 2:
            cut = remaining.rfind(" ", 0, safe_limit)
        if cut < safe_limit // 2:
            cut = safe_limit

        head = remaining[:cut]
        last_unclosed = _find_last_unclosed_lt(head)
        if last_unclosed > 0:
            min_acceptable = max(200, safe_limit // 4)
            if last_unclosed >= min_acceptable:
                cut = last_unclosed

        part = remaining[:cut].rstrip()
        if part:
            parts.append(part)
        remaining = remaining[cut:].lstrip("\n")

    if remaining:
        parts.append(remaining.rstrip())

    return parts or [text]


_ZWJ = '\u200d'
_EMOJI_MODIFIERS = frozenset((
    '\ufe0f', '\ufe0e',
    '\U0001f3fb', '\U0001f3fc', '\U0001f3fd',
    '\U0001f3fe', '\U0001f3ff',
))


def _truncate_grapheme_safe(text: str, max_len: int) -> str:
    if not text or max_len <= 0:
        return ""
    if len(text) <= max_len:
        return text

    for candidate in range(max_len, 0, -1):
        ch = text[candidate - 1]
        nxt = text[candidate] if candidate < len(text) else ''
        if (ch == _ZWJ
                or ch in _EMOJI_MODIFIERS
                or nxt == _ZWJ
                or nxt in _EMOJI_MODIFIERS):
            continue
        return text[:candidate].rstrip()

    return ""


def _safe_truncate_button_title(
    raw_title: str,
    join_text: str,
    max_len: int = TELEGRAM_BUTTON_TEXT_LIMIT,
) -> str:
    if not raw_title:
        return ""

    reserved = len(join_text) + 1
    available = max_len - reserved

    if available <= 0:
        return ""

    return _truncate_grapheme_safe(raw_title, available)


# ═══════════════════════════════════════════════════════════════════
# CommandHandlers
# ═══════════════════════════════════════════════════════════════════

async def _persist_group_security_text_setting(
    update, context, user_id: int, lang, chat_id, column: str, raw_text: str
) -> bool:
    """Validate, authorize and persist one text-entered group security setting."""
    if not chat_id:
        StateManager.clear(user_id)
        return False

    if not await is_authorized_in_group(context.bot, chat_id, user_id):
        StateManager.clear(user_id)
        try:
            context.user_data.pop("security_chat_id", None)
            context.user_data.pop("sec_chat", None)
        except Exception:
            pass
        await _safe_edit_or_send(
            update, context,
            await _trans('no_permission', lang,
                         "❌ لم تعد تملك صلاحية إدارة إعدادات هذه المجموعة.")
        )
        logger.warning(
            "GROUP-SECURITY-SETTING-DENIED user=%s chat=%s column=%s",
            user_id, chat_id, column)
        return False

    value: Any = raw_text
    if column in (
        "max_message_length", "slow_mode_seconds",
        "antiflood_messages", "antiflood_seconds", "violation_strikes",
    ):
        try:
            value = int(raw_text)
        except (ValueError, TypeError):
            await _safe_edit_or_send(
                update, context,
                await _trans('invalid_number', lang, "❌ قيمة غير صالحة")
            )
            return False

        if value < 0:
            await _safe_edit_or_send(
                update, context,
                await _trans('invalid_number', lang, "❌ يجب أن تكون القيمة غير سالبة")
            )
            return False
        if column == "max_message_length" and not 1 <= value <= 4096:
            await _safe_edit_or_send(
                update, context, "❌ طول الرسالة يجب أن يكون بين 1 و4096."
            )
            return False
        if column == "antiflood_messages" and not 1 <= value <= 100:
            await _safe_edit_or_send(
                update, context, "❌ عدد الرسائل يجب أن يكون بين 1 و100."
            )
            return False
        if column == "antiflood_seconds" and not 1 <= value <= 3600:
            await _safe_edit_or_send(
                update, context, "❌ المدة يجب أن تكون بين 1 و3600 ثانية."
            )
            return False
        if column == "violation_strikes" and not 1 <= value <= 100:
            await _safe_edit_or_send(
                update, context, "❌ عدد المخالفات يجب أن يكون بين 1 و100."
            )
            return False

    if column in ("night_mode_start", "night_mode_end"):
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", raw_text):
            await _safe_edit_or_send(
                update, context,
                await _trans('invalid_time_format', lang, "❌ الصيغة الصحيحة HH:MM")
            )
            return False

    try:
        saved = await DB.update_security_settings(chat_id, **{column: value})
        if not saved:
            raise RuntimeError("update_security_settings returned false")
    except Exception as exc:
        logger.error(
            "GROUP-SECURITY-SETTING-SAVE-FAILED user=%s chat=%s column=%s: %s",
            user_id, chat_id, column, exc, exc_info=True)
        await _safe_edit_or_send(
            update, context, "❌ تعذّر حفظ الإعداد. أعد المحاولة."
        )
        return False

    try:
        from callback_security import SecurityCallbacks
        await SecurityCallbacks._invalidate_security_settings_cache(chat_id)
    except Exception as exc:
        logger.warning(
            "GROUP-SECURITY-SETTING-CACHE-INVALIDATION-FAILED chat=%s: %s",
            chat_id, exc, exc_info=True)

    StateManager.clear(user_id)
    try:
        context.user_data.pop("security_chat_id", None)
        context.user_data.pop("sec_chat", None)
    except Exception:
        pass
    await _safe_edit_or_send(
        update, context,
        await _trans('saved_success', lang, "✅ تم الحفظ")
    )
    return True


class CommandHandlers:

    @staticmethod
    async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        _t_start = time.monotonic()
        user_id = update.effective_user.id
        username = update.effective_user.username or ""
        first_name = update.effective_user.first_name or ""

        _t = time.monotonic()
        _clear_stale_state(user_id, context)
        logger.info(
            f"⏱️ [START] clear_stale: "
            f"{(time.monotonic() - _t) * 1000:.0f}ms"
        )

        _t = time.monotonic()
        try:
            await DB._ensure_user_exists(
                user_id, username, first_name, auto_register=True)
        except Exception as e:
            logger.warning(f"register_user check failed: {e}")
            try:
                await DB.register_user(user_id, username, first_name)
            except Exception:
                pass
        logger.info(
            f"⏱️ [START] user_check: "
            f"{(time.monotonic() - _t) * 1000:.0f}ms"
        )

        args = context.args or []
        if args and args[0].startswith('ref_'):
            ref_code = args[0][4:]
            if ref_code:
                referrer = await DB.get_user_by_referral_code(ref_code)
                if referrer and referrer != user_id and not await DB.is_user_banned(referrer):
                    existing = await DB.fetchone(
                        "SELECT 1 FROM referrals WHERE referred_id=?", (user_id,)
                    )
                    if not existing:
                        if await DB.add_referral(referrer, user_id):
                            reward = await DB.get_referral_stats(referrer)
                            try:
                                ref_lang = await _get_lang(referrer)
                                ref_msg = await _trans(
                                    'referral_notification', ref_lang,
                                    "🎁 تمت إحالة {referred}. لديك {available} يوم متاح للصرف."
                                )
                                try:
                                    ref_msg = ref_msg.format(
                                        referred=f"<code>{_mask_id(user_id)}</code>",
                                        available=reward.get('available', 0)
                                    )
                                except (KeyError, IndexError):
                                    pass
                                await _safe_send_message(
                                    context.bot, referrer, ref_msg,
                                    parse_mode='HTML',
                                )
                            except Exception as e:
                                logger.warning(f"⚠️ فشل إرسال إشعار الإحالة: {e}")

                            try:
                                username_display = (
                                    f"@{username}" if username else "❌ لا يوجد"
                                )
                                _spawn_notify_dev_log(
                                    context,
                                    f"🔗 <b>دخول بكود إحالة</b>\n"
                                    f"━━━━━━━━━━━━━━━━━━━━\n"
                                    f"👤 <b>الاسم:</b> {escape(str(first_name or '—'))}\n"
                                    f"🔗 <b>المعرف:</b> {escape(username_display)}\n"
                                    f"🆔 <b>الرقم التعريفي:</b> <code>{user_id}</code>\n"
                                    f"━━━━━━━━━━━━━━━━━━━━\n"
                                    f"🎟️ <b>الكود:</b> <code>{escape(ref_code)}</code>\n"
                                    f"👥 <b>المُحيل:</b> <code>{referrer}</code>\n"
                                    f"🎁 <b>مكافآت المُحيل:</b> {reward.get('available', 0)} يوم\n"
                                    f"📅 <b>الوقت:</b> {TimeUtils.mecca_iso()}",
                                )
                            except Exception as e:
                                logger.warning(
                                    f"spawn notify dev log (ref) raised: {e}",
                                    exc_info=True,
                                )

        _t = time.monotonic()
        force_ch = await DB.get_force_subscribe_channel()
        _t_force_ch = time.monotonic()
        logger.info(
            f"⏱️ [START] get_force_ch: "
            f"{(_t_force_ch - _t) * 1000:.0f}ms"
        )

        if force_ch and user_id != CONFIG.PRIMARY_OWNER_ID:
            _t_check = time.monotonic()
            try:
                is_subscribed = await _check_force_sub_via_ud(
                    context, user_id, force_ch
                )
            except Exception as e:
                logger.error(f"❌ خطأ في التحقق من الاشتراك الإجباري: {e}")
                is_subscribed = True
            logger.info(
                f"⏱️ [START] check_sub: "
                f"{(time.monotonic() - _t_check) * 1000:.0f}ms"
            )

            if not is_subscribed:
                chat = await _get_force_channel_cached(context.bot, force_ch)
                invite_link = None
                if chat:
                    try:
                        invite_link = await context.bot.export_chat_invite_link(chat.id)
                    except Exception:
                        pass

                lang = await _get_lang(user_id)
                subscribe_text = await _trans('subscribe_btn', lang, "📢 اشترك")
                check_text = await _trans('check_sub_btn', lang, "✅ تحقق")

                if invite_link:
                    kb = InlineKeyboardMarkup([[
                        InlineKeyboardButton(subscribe_text, url=invite_link),
                        InlineKeyboardButton(check_text, callback_data=CB.CHECK_SUB)
                    ]])
                else:
                    kb = InlineKeyboardMarkup([[
                        InlineKeyboardButton(check_text, callback_data=CB.CHECK_SUB)
                    ]])

                force_msg = await _trans(
                    'force_sub_message', lang,
                    "⚠️ اشترك في القناة أولاً"
                )
                await _safe_edit_or_send(
                    update, context, force_msg,
                    reply_markup=kb, parse_mode=None,
                )
                logger.info(
                    f"⏱️ [START] TOTAL: "
                    f"{(time.monotonic() - _t_start) * 1000:.0f}ms "
                    f"(force-sub blocked)"
                )
                return

        _t = time.monotonic()
        user_data = {}

        # Prefer the compact /start snapshot while retaining per-user
        # single-flight loading and invalidation safety in UserDataCache.
        if user_cache is not None:
            try:
                loaded = await user_cache.get_start_data_or_load(user_id, DB)
                if isinstance(loaded, dict) and loaded:
                    user_data = loaded
            except Exception as e:
                logger.debug(f"[START] user_cache.get_start_data_or_load: {e}")
        else:
            try:
                loaded = await DB.get_start_data(user_id)
                if isinstance(loaded, dict) and loaded:
                    user_data = loaded
            except Exception as e:
                logger.debug(f"[START] DB.get_start_data: {e}")

        # Preserve the previous full-loader fallback if the compact snapshot
        # is unavailable, so transient DB failures do not change behavior.
        if (not isinstance(user_data, dict) or not user_data) and user_cache is not None:
            try:
                loaded = await user_cache.get_or_load(user_id, DB)
                if isinstance(loaded, dict):
                    user_data = loaded
            except Exception as e:
                logger.debug(f"[START] user_cache.get_or_load fallback: {e}")

        if not isinstance(user_data, dict):
            user_data = {}
        logger.info(
            f"⏱️ [START] user_cache: "
            f"{(time.monotonic() - _t) * 1000:.0f}ms"
        )

        lang = user_data.get('language', 'ar') or 'ar'
        channel_info = user_data.get('channel_info')
        unpublished_posts = user_data.get('unpublished_posts', 0)

        # ═══════════════════════════════════════════════════════════
        # 🟢 v7.7.9 FIX-GC-10: count_user_groups — دالة عدّ سريعة
        # ═══════════════════════════════════════════════════════════
        cached_groups_count = user_data.get('groups_count', 0)
        groups_count = cached_groups_count
        _t = time.monotonic()
        try:
            live_count = await DB.count_user_groups(user_id)
            if isinstance(live_count, int) and live_count >= 0:
                groups_count = live_count
        except Exception as e:
            logger.debug(
                f"[START] count_user_groups failed: {e} "
                f"→ fallback to cache ({cached_groups_count})"
            )
            groups_count = cached_groups_count
        logger.info(
            f"⏱️ [START] groups_count_live: "
            f"{(time.monotonic() - _t) * 1000:.0f}ms "
            f"(value={groups_count}, cached={cached_groups_count})"
        )

        has_sub = user_data.get('has_subscription', False)
        auto = user_data.get('auto_publish', True)
        recycle = user_data.get('auto_recycle', True)

        ch_display = escape(str(
            await _trans('no_active_channel', lang, "لا توجد قنوات")
        ))
        if channel_info and isinstance(channel_info, dict):
            ch_name = channel_info.get('channel_name')
            if ch_name:
                ch_display = escape(str(ch_name))

        sub_text = await _trans('subscription_active', lang, "✅ مفعل") if has_sub \
            else await _trans('subscription_inactive', lang, "❌ غير مفعل")
        auto_text = await _trans('enabled', lang, "مفعل") if auto \
            else await _trans('disabled', lang, "معطل")
        recycle_text = await _trans('enabled', lang, "مفعل") if recycle \
            else await _trans('disabled', lang, "معطل")

        _t = time.monotonic()
        kb_rows = KeyboardFactory.get_menu("main_menu", lang) or []
        keyboard = []
        for row in kb_rows:
            btn_row = []
            for item in row:
                if item == "admin_panel_btn":
                    if CONFIG.is_developer(user_id):
                        text_btn = KeyboardFactory.get_text("admin_panel_btn", lang) or "👑"
                        btn_row.append(InlineKeyboardButton(text_btn, callback_data=CB.ADMIN))
                else:
                    text_btn = KeyboardFactory.get_text(item, lang) or item
                    if item.endswith("_url"):
                        url = f"https://t.me/{CONFIG.BOT_USERNAME}?startgroup"
                        btn_row.append(InlineKeyboardButton(text_btn, url=url))
                    else:
                        btn_row.append(InlineKeyboardButton(text_btn, callback_data=item))
            if btn_row:
                keyboard.append(btn_row)

        if CONFIG.is_developer(user_id):
            admin_text = KeyboardFactory.get_text("admin_panel_btn", lang) or "👑"
            if not any(btn.callback_data == CB.ADMIN for row in keyboard for btn in row):
                keyboard.append([InlineKeyboardButton(admin_text, callback_data=CB.ADMIN)])

        kb = InlineKeyboardMarkup(keyboard)
        logger.info(
            f"⏱️ [START] kb_build: "
            f"{(time.monotonic() - _t) * 1000:.0f}ms"
        )

        _t = time.monotonic()
        title = await get_text(
            lang, 'main_menu',
            user_name=f"<code>{user_id}</code>",
            groups_count=groups_count,
            active_channel=ch_display,
            unpublished_posts=unpublished_posts,
            auto_publish=auto_text,
            auto_recycle=recycle_text,
            subscription_status=sub_text
        )
        logger.info(
            f"⏱️ [START] get_text: "
            f"{(time.monotonic() - _t) * 1000:.0f}ms"
        )

        _t = time.monotonic()
        await _safe_edit_or_send(update, context, title, reply_markup=kb, parse_mode='HTML')
        logger.info(
            f"⏱️ [START] send: "
            f"{(time.monotonic() - _t) * 1000:.0f}ms"
        )

        logger.info(
            f"⏱️ [START] TOTAL: "
            f"{(time.monotonic() - _t_start) * 1000:.0f}ms"
        )

    @staticmethod
    async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        lang = await _get_lang(user_id)
        help_text = await _trans('help_text', lang, "❓ المساعدة")
        await _safe_edit_or_send(update, context, help_text, parse_mode='HTML')

    @staticmethod
    async def trial(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        username = update.effective_user.username or ""
        first_name = update.effective_user.first_name or ""
        lang = await _get_lang(user_id)

        if await DB.has_used_trial(user_id):
            await _safe_edit_or_send(
                update, context,
                await _trans('trial_used', lang, "❌ لقد استخدمت التجربة المجانية بالفعل."),
                parse_mode=None,
            )
            return

        days_raw = await DB.activate_trial(user_id)
        try:
            days = int(days_raw) if days_raw is not None else 0
        except (TypeError, ValueError):
            days = 0

        if days > 0:
            msg = await _trans('trial_activated', lang,
                               "🎉 تم تفعيل التجربة المجانية")
        else:
            msg = await _trans('trial_failed', lang, "❌ تعذر تفعيل التجربة")

        try:
            await DB.invalidate_subscription_cache(user_id)
        except Exception as e:
            logger.warning(f"⚠️ invalidate_subscription_cache: {e}")
        if user_cache is not None:
            try:
                await user_cache.invalidate(user_id)
            except Exception:
                pass

        await _safe_edit_or_send(update, context, msg, parse_mode=None)

        if days > 0:
            try:
                username_display = (
                    f"@{username}" if username else "❌ لا يوجد"
                )
                _spawn_notify_dev_log(
                    context,
                    f"🎁 <b>تفعيل تجربة مجانية</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"👤 <b>الاسم:</b> {escape(str(first_name or '—'))}\n"
                    f"🔗 <b>المعرف:</b> {escape(username_display)}\n"
                    f"🆔 <b>الرقم التعريفي:</b> <code>{user_id}</code>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"⏱️ <b>المدة:</b> {days} يوم\n"
                    f"📅 <b>الوقت:</b> {TimeUtils.mecca_iso()}",
                )
            except Exception as e:
                logger.warning(f"spawn notify dev log (trial): {e}", exc_info=True)

    @staticmethod
    async def subscribe(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        lang = await _get_lang(user_id)
        kb = KeyboardFactory.build("plans", lang=lang)
        await _safe_edit_or_send(
            update, context,
            await _trans('plan_selector', lang, "💎 اختر باقة:"),
            reply_markup=kb, parse_mode=None,
        )

    @staticmethod
    async def support(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        lang = await _get_lang(user_id)
        kb = KeyboardFactory.build("support", lang=lang)
        await _safe_edit_or_send(
            update, context,
            await _trans('send_support_message', lang, "📞 أرسل رسالة الدعم"),
            reply_markup=kb, parse_mode=None,
        )

    @staticmethod
    async def developer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        lang = await _get_lang(user_id)

        dev_name = getattr(CONFIG, 'DEVELOPER_NAME', "Relax") or "Relax"
        dev_contact = getattr(CONFIG, 'DEVELOPER_CONTACT', "@RelaxMggr") or "@RelaxMggr"
        if "Reelaaax" in dev_contact or "Reelaaaxbot" in dev_contact:
            dev_contact = "@RelaxMggr"
        if not dev_name or dev_name == "developer_info":
            dev_name = "Relax"

        title = escape(await _trans('dev_info_title', lang, "معلومات المطور"))
        name_label = escape(await _trans('dev_name_label', lang, "الاسم"))
        contact_label = escape(await _trans('dev_contact_label', lang, "التواصل"))
        bot_label = escape(await _trans('dev_bot_label', lang, "البوت"))
        home_label = await _trans('main', lang, "🏠 القائمة الرئيسية")

        text = (
            f"👨‍💻 <b>{title}</b>\n"
            f"━━━━━━━━━━━━━━━\n"
            f"👤 <b>{name_label}:</b> {escape(str(dev_name))}\n"
            f"📞 <b>{contact_label}:</b> {escape(str(dev_contact))}\n"
            f"━━━━━━━━━━━━━━━\n\n"
            f"💡 <b>{bot_label}:</b> @{escape(str(CONFIG.BOT_USERNAME))}"
        )

        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton(home_label, callback_data=CB.MAIN)
        ]])

        await _safe_edit_or_send(update, context, text, reply_markup=kb, parse_mode='HTML')

    @staticmethod
    async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        lang = await _get_lang(user_id)
        if not CONFIG.is_developer(user_id):
            await _safe_edit_or_send(
                update, context, await _trans('unauthorized', lang, "❌ غير مصرح"),
                parse_mode=None,
            )
            return
        try:
            stats_data = await DB.get_bot_stats()
            if not isinstance(stats_data, dict):
                stats_data = {}
        except Exception as e:
            logger.warning(f"get_bot_stats failed: {e}")
            stats_data = {}

        text = await _trans('stats_message', lang,
            "📊 <b>الإحصائيات</b>\n\n👥 المستخدمون: {users}\n"
            "📡 القنوات: {channels}\n👥 المجموعات: {groups}\n"
            "📝 المنشورات: {posts}\n✅ المنشورة: {published}\n"
            "💎 الاشتراكات النشطة: {active_subs}\n🎫 التذاكر: {tickets}"
        )
        try:
            text = text.format(
                users=int(stats_data.get('users', 0) or 0),
                channels=int(stats_data.get('channels', 0) or 0),
                groups=int(stats_data.get('groups', 0) or 0),
                posts=int(stats_data.get('posts', 0) or 0),
                published=int(stats_data.get('published', 0) or 0),
                active_subs=int(stats_data.get('active_subs', 0) or 0),
                tickets=int(stats_data.get('tickets', 0) or 0),
            )
        except (KeyError, IndexError, ValueError, TypeError):
            pass
        await _safe_edit_or_send(update, context, text, parse_mode='HTML')

    @staticmethod
    async def language(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        lang = await _get_lang(user_id)

        try:
            available = TranslationManager.get_available_languages() or {}
        except Exception as e:
            logger.warning(f"get_available_languages failed: {e}")
            available = {}

        if not isinstance(available, dict):
            available = {}

        buttons = []
        row = []
        for code, name in available.items():
            row.append(InlineKeyboardButton(name, callback_data=f"lang_{code}"))
            if len(row) == 2:
                buttons.append(row)
                row = []
        if row:
            buttons.append(row)
        back_text = KeyboardFactory.get_text("back", lang) or "🔙"
        buttons.append([InlineKeyboardButton(back_text, callback_data=CB.BACK)])
        kb = InlineKeyboardMarkup(buttons)
        current_lang = await _trans('current_language', lang, "الحالية")
        choose_lang = await _trans('choose_language', lang, "🌐 اختر اللغة:")
        await _safe_edit_or_send(
            update, context, f"{choose_lang}\n\n{current_lang}: {lang}",
            reply_markup=kb, parse_mode=None,
        )

    @staticmethod
    async def replies_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        lang = await _get_lang(user_id)
        await _safe_edit_or_send(
            update, context,
            await _trans('replies_work', lang, "📚 الردود التلقائية تعمل!"),
            parse_mode='HTML',
        )

    @staticmethod
    async def contests(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        lang = await _get_lang(user_id)
        contests = await DB.get_active_contests(10)
        if not contests:
            await _safe_edit_or_send(
                update, context,
                await _trans('no_contests', lang, "📭 لا توجد مسابقات نشطة"),
                parse_mode=None,
            )
            return

        active_label = await _trans('active_contests', lang, "المسابقات النشطة")
        participants_label = await _trans('participants', lang, "المشاركون")
        join_text = await _trans('join_contest', lang, "✍️ المشاركة")

        type_name_raffle = await _trans('contest_type_raffle_name', lang,
                                        "سحب عشوائي")
        type_name_quiz = await _trans('contest_type_quiz_name', lang,
                                      "سؤال وجواب")
        q_label = await _trans('contest_question_label', lang, "❓ السؤال:")

        text = f"🏆 <b>{active_label}</b>\n\n"
        kb = []

        for c in contests:
            c_d = _row_to_dict(c)
            if not c_d:
                continue

            c_id = c_d.get('id')
            if c_id is None:
                continue

            raw_title = str(c_d.get('title') or '—')
            title_display = escape(raw_title)
            title_btn = _safe_truncate_button_title(raw_title, join_text)

            prize = escape(str(c_d.get('prize') or '—'))
            description = str(c_d.get('description') or '').strip()
            question = str(c_d.get('question') or '').strip()
            contest_type = (str(c_d.get('contest_type') or 'raffle')).lower()
            end_date = str(c_d.get('end_date') or '')
            participants = c_d.get('participants', 0)

            if contest_type == 'quiz':
                type_icon = "❓"
                type_label = type_name_quiz
            else:
                type_icon = "🎲"
                type_label = type_name_raffle

            text += f"• <b>{title_display}</b>\n"

            if description:
                if len(description) > CONTEST_DESC_DISPLAY_MAX:
                    description = description[:CONTEST_DESC_DISPLAY_MAX].rstrip() + "…"
                text += f"  📝 {escape(description)}\n"

            if contest_type == 'quiz' and question:
                if len(question) > CONTEST_QUESTION_DISPLAY_MAX:
                    question_disp = question[:CONTEST_QUESTION_DISPLAY_MAX].rstrip() + "…"
                else:
                    question_disp = question
                text += f"  {q_label} {escape(question_disp)}\n"

            text += f"  🎁 {prize}  |  {type_icon} {type_label}\n"

            if end_date:
                text += f"  📅 {escape(end_date[:16])}\n"

            text += f"  👥 {participants_label}: {participants}\n\n"

            if title_btn:
                full_label = f"{join_text} {title_btn}"
            else:
                full_label = join_text
            button_label = _truncate_grapheme_safe(
                full_label, TELEGRAM_BUTTON_TEXT_LIMIT
            )

            kb.append([InlineKeyboardButton(
                button_label,
                callback_data=f"{CB.CONTEST_JOIN}:{c_id}"
            )])

        back_text = KeyboardFactory.get_text("back", lang) or "🔙"
        kb.append([InlineKeyboardButton(back_text, callback_data=CB.BACK)])

        await _safe_edit_or_send(
            update, context, text,
            reply_markup=InlineKeyboardMarkup(kb), parse_mode='HTML'
        )

    @staticmethod
    async def mood(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        lang = await _get_lang(user_id)
        args = context.args or []

        if not args:
            StateManager.set(user_id, UserState.WAIT_MOOD)
            await _safe_edit_or_send(
                update, context,
                await _trans('send_mood_text', lang, "📝 أرسل النص:"),
                parse_mode=None,
            )
            return

        text = " ".join(args)

        if analyze_sentiment is None:
            await _safe_edit_or_send(
                update, context,
                await _trans('mood_unavailable', lang,
                             "❌ خدمة تحليل المشاعر غير متاحة"),
                parse_mode=None,
            )
            return

        try:
            result = await asyncio.to_thread(analyze_sentiment, text)
        except Exception as e:
            logger.error(f"analyze_sentiment فشل: {e}", exc_info=True)
            await _safe_edit_or_send(
                update, context,
                await _trans('mood_unavailable', lang,
                             "❌ خدمة تحليل المشاعر غير متاحة"),
                parse_mode=None,
            )
            return

        if not isinstance(result, dict):
            await _safe_edit_or_send(
                update, context,
                await _trans('mood_unavailable', lang,
                             "❌ خدمة تحليل المشاعر غير متاحة"),
                parse_mode=None,
            )
            return

        mood_analysis = escape(await _trans('mood_analysis', lang, 'تحليل المشاعر'))
        mood_text_l = escape(await _trans('mood_text', lang, 'النص'))
        mood_result = escape(await _trans('mood_result', lang, 'النتيجة'))
        mood_positive = escape(await _trans('mood_positive', lang, 'إيجابي'))
        mood_negative = escape(await _trans('mood_negative', lang, 'سلبي'))
        mood_words = escape(await _trans('mood_words', lang, 'الكلمات'))

        emoji_val = escape(str(result.get('emoji', '🎭') or '🎭'))
        sentiment_val = escape(str(result.get('sentiment') or '?'))

        pos_pct = _pct(result.get('positive_percent'))
        neg_pct = _pct(result.get('negative_percent'))
        tot_words = round(_pct(result.get('total_words')))

        response = (
            f"{emoji_val} <b>{mood_analysis}</b>\n\n"
            f"📝 {mood_text_l}: <code>{escape(text[:100])}</code>\n"
            f"🎯 {mood_result}: <b>{sentiment_val}</b>\n\n"
            f"😊 {mood_positive}: {pos_pct:.0f}%\n"
            f"😔 {mood_negative}: {neg_pct:.0f}%\n"
            f"📊 {mood_words}: {tot_words}"
        )
        await _safe_edit_or_send(update, context, response, parse_mode='HTML')

    @staticmethod
    async def admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        lang = await _get_lang(user_id)
        if not CONFIG.is_developer(user_id):
            await _safe_edit_or_send(
                update, context, await _trans('unauthorized', lang, "❌ غير مصرح"),
                parse_mode=None,
            )
            return
        admin_btn = await _trans('admin_panel_btn', lang, "👑 لوحة الأدمن")
        open_text = await _trans('open_admin_panel', lang,
                                 "👑 لوحة الأدمن\n\nاضغط الزر أدناه:")
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton(admin_btn, callback_data=CB.ADMIN)
        ]])
        await _safe_edit_or_send(
            update, context, open_text,
            reply_markup=kb, parse_mode='HTML',
        )

    @staticmethod
    async def broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        lang = await _get_lang(user_id)
        if not CONFIG.is_developer(user_id):
            await _safe_edit_or_send(
                update, context, await _trans('unauthorized', lang, "❌ غير مصرح"),
                parse_mode=None,
            )
            return
        StateManager.set(user_id, UserState.WAIT_BROADCAST)
        await _safe_edit_or_send(
            update, context,
            await _trans('send_broadcast', lang, "📨 أرسل الرسالة التي تريد بثها:"),
            parse_mode=None,
        )

    @staticmethod
    async def _do_broadcast(update, context, text: str) -> None:
        """v5.7.36 v3: Broadcast with report."""
        admin_id = update.effective_user.id if update.effective_user else 0
        admin_chat = update.effective_chat.id if update.effective_chat else admin_id

        status_msg = None
        try:
            status_msg = await safe_send(
                context.bot, admin_chat,
                "⏳ <b>Broadcasting...</b>",
                parse_mode='HTML',
            )
        except Exception as e:
            logger.warning("_do_broadcast status: %s", e)

        sent_ok = 0
        sent_fail = 0
        skipped = 0
        total = 0
        batch_delay = 0.05
        batch_size = 30
        batch_count = 0
        progress_interval = 100

        try:
            async for user_row in DB.iter_all_users(batch_size=500):
                uid = user_row.get("user_id")
                banned = user_row.get("banned", 0)
                if not uid or banned:
                    skipped += 1
                    continue
                total += 1
                try:
                    await safe_send(
                        context.bot, uid, text,
                        parse_mode='HTML',
                    )
                    sent_ok += 1
                except Exception:
                    sent_fail += 1
                batch_count += 1
                if batch_count >= batch_size:
                    await asyncio.sleep(batch_delay)
                    batch_count = 0
                if total % progress_interval == 0:
                    try:
                        prog_text = (
                            "⏳ <b>Broadcasting...</b>\n"
                            f"📊 Processed: <b>{total}</b>\n"
                            f"✅ Sent: <b>{sent_ok}</b> | ❌ Failed: <b>{sent_fail}</b>"
                        )
                        if status_msg:
                            try:
                                await status_msg.edit_text(prog_text, parse_mode='HTML')
                            except Exception:
                                pass
                    except Exception:
                        pass
        except Exception as e:
            logger.error("_do_broadcast iter: %s", e, exc_info=True)

        report = (
            "✅ <b>Broadcast Complete</b>\n\n"
            f"📤 Sent: <b>{sent_ok}</b>\n"
            f"❌ Failed: <b>{sent_fail}</b>\n"
            f"⏭️ Skipped: <b>{skipped}</b>\n"
            f"📊 Total: <b>{total}</b>"
        )

        try:
            await safe_send(
                context.bot, admin_chat, report,
                parse_mode='HTML',
            )
        except Exception as e:
            logger.error("_do_broadcast report: %s", e)

        if status_msg:
            try:
                await status_msg.edit_text(report, parse_mode='HTML')
            except Exception:
                pass

        logger.info(
            "BROADCAST REPORT: ok=%d fail=%d skip=%d total=%d",
            sent_ok, sent_fail, skipped, total,
        )

    @staticmethod
    async def health(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """v5.7.37: Health report."""
        user_id = update.effective_user.id if update.effective_user else 0
        if not CONFIG.is_developer(user_id):
            return
        try:
            import psutil
            import time as _time
            proc = psutil.Process()
            mem_info = proc.memory_info()
            mem_mb = mem_info.rss / (1024 * 1024)
            cpu_pct = await asyncio.to_thread(
                proc.cpu_percent, interval=0.5
            )
            uptime_s = int(_time.monotonic() - _BOT_METRICS.get("started_at", _time.monotonic()))
            uptime_h = uptime_s // 3600
            uptime_m = (uptime_s % 3600) // 60
            pool_stats = {}
            try:
                pool = getattr(DB, "_pool", None)
                if pool:
                    pool_stats["size"] = getattr(pool, "get_size", lambda: "?")()
                    pool_stats["free"] = getattr(pool, "get_idle_size", lambda: "?")()
            except Exception:
                pool_stats = {"size": "?", "free": "?"}
            bg_count = 0
            try:
                bg_count = len([t for t in asyncio.all_tasks() if not t.done()])
            except Exception:
                pass
            posts_ok = _BOT_METRICS.get("posts_success", 0)
            posts_fail = _BOT_METRICS.get("posts_failed", 0)
            cmds = _BOT_METRICS.get("commands_total", 0)
            pings = _BOT_METRICS.get("pings_total", 0)
            ping_min = _BOT_METRICS.get("ping_min_ms", "?")
            ping_max = _BOT_METRICS.get("ping_max_ms", "?")
            report = (
                "📊 <b>Health Report</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"💾 Memory: <b>{mem_mb:.1f}MB</b>\n"
                f"⚙️ CPU: <b>{cpu_pct:.1f}%</b>\n"
                f"⏱ Uptime: <b>{uptime_h}h {uptime_m}m</b>\n"
                f"💾 DB Pool: <b>{pool_stats.get('free', '?')}/{pool_stats.get('size', '?')}</b>\n"
                f"⚙️ BG Tasks: <b>{bg_count}</b> active\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"✅ Posts OK: <b>{posts_ok}</b> | ❌ Fail: <b>{posts_fail}</b>\n"
                f"⏱ Commands: <b>{cmds}</b> | Pings: <b>{pings}</b>\n"
                f"📏 Ping: min=<b>{ping_min}ms</b> max=<b>{ping_max}ms</b>"
            )
            try:
                await safe_send(
                    context.bot, update.effective_chat.id, report,
                    parse_mode='HTML',
                )
            except Exception:
                pass
        except Exception as e:
            logger.error("health command: %s", e, exc_info=True)

    @staticmethod
    async def set_force(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        if not CONFIG.is_developer(user_id):
            return
        StateManager.set(user_id, UserState.WAIT_FORCE)
        lang = await _get_lang(user_id)
        await _safe_edit_or_send(
            update, context,
            await _trans('send_force_ch_prompt', lang, "🔒 أرسل معرف القناة:"),
            parse_mode=None,
        )

    @staticmethod
    async def set_update_ch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        if not CONFIG.is_developer(user_id):
            return
        StateManager.set(user_id, UserState.WAIT_UPDATE_CH)
        lang = await _get_lang(user_id)
        await _safe_edit_or_send(
            update, context,
            await _trans('send_update_ch_prompt', lang, "📢 أرسل معرف قناة التحديثات:"),
            parse_mode=None,
        )

    @staticmethod
    async def set_log_ch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        if not CONFIG.is_developer(user_id):
            return
        StateManager.set(user_id, UserState.WAIT_LOG_CH)
        lang = await _get_lang(user_id)
        await _safe_edit_or_send(
            update, context,
            await _trans('send_log_ch_prompt', lang, "📋 أرسل معرف قناة السجلات:"),
            parse_mode=None,
        )

    @staticmethod
    async def add_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        if not CONFIG.is_developer(user_id):
            return
        StateManager.set(user_id, UserState.WAIT_ADMIN_ADD)
        lang = await _get_lang(user_id)
        await _safe_edit_or_send(
            update, context,
            await _trans('add_admin_prompt', lang, "👑 أرسل معرف المشرف:"),
            parse_mode=None,
        )

    @staticmethod
    async def remove_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        if not CONFIG.is_developer(user_id):
            return
        StateManager.set(user_id, UserState.WAIT_ADMIN_REM)
        lang = await _get_lang(user_id)
        await _safe_edit_or_send(
            update, context,
            await _trans('remove_admin_prompt', lang, "🗑️ أرسل معرف المشرف:"),
            parse_mode=None,
        )

    @staticmethod
    async def export_replies(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        if not CONFIG.is_developer(user_id):
            return
        try:
            count = await export_auto_replies(-1)
        except Exception as e:
            logger.error(f"export_replies: {e}")
            count = 0
        lang = await _get_lang(user_id)
        msg = await _trans('export_success', lang, "✅ تم تصدير {count} رد")
        try:
            msg = msg.format(count=count)
        except (KeyError, IndexError):
            pass
        await _safe_edit_or_send(update, context, msg, parse_mode=None)

    @staticmethod
    async def import_replies(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        if not CONFIG.is_developer(user_id):
            return
        StateManager.set(user_id, UserState.WAIT_IMPORT_FILE)
        lang = await _get_lang(user_id)
        await _safe_edit_or_send(
            update, context,
            await _trans('send_json_prompt', lang, "📤 أرسل ملف JSON:"),
            parse_mode=None,
        )

    @staticmethod
    async def backup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        if not CONFIG.is_developer(user_id):
            return
        lang = await _get_lang(user_id)
        await _safe_edit_or_send(
            update, context,
            await _trans('backup_start', lang, "⏳ جارٍ النسخ الاحتياطي..."),
            parse_mode=None,
        )
        try:
            from utils import BackgroundTasks
            success = await BackgroundTasks._do_backup(force=True)
            if success:
                message = await _trans(
                    'backup_done', lang, "✅ تم أخذ نسخة احتياطية")
            else:
                message = await _trans(
                    'backup_failed', lang, "❌ فشل إنشاء النسخة الاحتياطية")
            await _safe_edit_or_send(
                update, context, message, parse_mode=None,
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error("Manual backup command failed: %s", e, exc_info=True)
            await _safe_edit_or_send(
                update, context, "❌ تعذر إنشاء النسخة الاحتياطية.",
                parse_mode=None,
            )

    @staticmethod
    async def restore(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        if not CONFIG.is_developer(user_id):
            return
        lang = await _get_lang(user_id)
        try:
            backups = sorted(PATHS.BACKUPS.glob("backup_*.db"),
                             key=_safe_mtime, reverse=True)
            if not backups:
                await _safe_edit_or_send(
                    update, context,
                    await _trans('no_backups_full', lang, "📭 لا توجد نسخ"),
                    parse_mode=None,
                )
                return
            back_label = KeyboardFactory.get_text("back", lang) or "🔙"
            kb = []
            for b in backups[:10]:
                fname = b.name
                if (
                    '/' in fname
                    or '\\' in fname
                    or '..' in fname
                    or fname.startswith('.')
                ):
                    logger.warning(
                        f"⚠️ restore: اسم ملف مشبوه مرفوض: {fname!r}"
                    )
                    continue
                try:
                    if not b.is_file() or b.is_symlink():
                        logger.warning(
                            f"⚠️ restore: تخطي ملف غير عادي: {fname!r} "
                            f"(is_file={b.is_file()}, "
                            f"is_symlink={b.is_symlink()})"
                        )
                        continue
                except OSError as ose:
                    logger.warning(
                        f"⚠️ restore: فشل فحص {fname!r}: {ose}"
                    )
                    continue

                kb.append([InlineKeyboardButton(
                    f"📁 {fname}",
                    callback_data=f"admin_restore_file:{fname}"
                )])
            if not kb:
                await _safe_edit_or_send(
                    update, context,
                    await _trans('no_backups_full', lang, "📭 لا توجد نسخ"),
                    parse_mode=None,
                )
                return
            kb.append([InlineKeyboardButton(back_label, callback_data=CB.ADMIN)])
            await _safe_edit_or_send(
                update, context,
                await _trans('choose_backup_restore_btn', lang,
                             "📂 اختر نسخة احتياطية للاستعادة:"),
                reply_markup=InlineKeyboardMarkup(kb), parse_mode=None,
            )
        except Exception as e:
            logger.error(f"restore: {e}", exc_info=True)
            await _safe_edit_or_send(
                update, context,
                await _trans('error_occurred', lang, "❌ حدث خطأ"),
                parse_mode=None,
            )

    @staticmethod
    async def auto_publish(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        lang = await _get_lang(user_id)
        cur = await DB.get_auto_publish_status(user_id)
        await DB.set_auto_publish(user_id, not cur)
        status = await _trans('enabled', lang, "مفعل") if not cur \
            else await _trans('disabled', lang, "معطل")
        msg = await _trans('auto_publish_toggle', lang, "✅ النشر التلقائي: {status}")
        try:
            msg = msg.format(status=status)
        except (KeyError, IndexError):
            pass
        await _safe_edit_or_send(update, context, msg, parse_mode=None)
        if user_cache is not None:
            try:
                await user_cache.invalidate(user_id)
            except Exception:
                pass

    @staticmethod
    async def auto_recycle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        lang = await _get_lang(user_id)
        cur = await DB.get_auto_recycle_status(user_id)
        await DB.set_auto_recycle(user_id, not cur)
        status = await _trans('enabled', lang, "مفعل") if not cur \
            else await _trans('disabled', lang, "معطل")
        msg = await _trans('auto_recycle_toggle', lang, "✅ التدوير التلقائي: {status}")
        try:
            msg = msg.format(status=status)
        except (KeyError, IndexError):
            pass
        await _safe_edit_or_send(update, context, msg, parse_mode=None)
        if user_cache is not None:
            try:
                await user_cache.invalidate(user_id)
            except Exception:
                pass

    @staticmethod
    async def channels(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        lang = await _get_lang(user_id)
        channels = await DB.get_user_channels(user_id)
        if not channels:
            await _safe_edit_or_send(
                update, context,
                await _trans('no_channels', lang, "📭 لا توجد قنوات"),
                parse_mode=None,
            )
            return
        title = await _trans('your_channels', lang, "📡 قنواتك:")
        text = f"{title}\n\n"
        for ch in channels:
            ch_d = _row_to_dict(ch)
            name = _get_field(ch_d, 'channel_name', '?')
            ch_id = _get_field(ch_d, 'channel_id', '?')
            text += f"• {escape(str(name))} (<code>{escape(str(ch_id))}</code>)\n"
        await _safe_edit_or_send(update, context, text, parse_mode='HTML')

    @staticmethod
    async def posts(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        lang = await _get_lang(user_id)
        active = await DB.get_active_channel(user_id)
        if not active:
            await _safe_edit_or_send(
                update, context,
                await _trans('no_active_channel', lang, "❌ لا توجد قناة نشطة"),
                parse_mode=None,
            )
            return
        posts = await DB.get_user_posts(user_id, active, 10)
        if not posts:
            await _safe_edit_or_send(
                update, context,
                await _trans('no_posts', lang, "📭 لا توجد منشورات"),
                parse_mode=None,
            )
            return
        title = await _trans('your_posts', lang, "📋 منشوراتك:")
        text = f"{title}\n\n"
        for p in posts:
            p_d = _row_to_dict(p)
            pid = _get_field(p_d, 'id', '?')
            ptext = _get_field(p_d, 'text', '') or ''
            text += f"• <code>{escape(str(pid))}</code>: {escape(str(ptext)[:30])}\n"
        await _safe_edit_or_send(update, context, text, parse_mode='HTML')

    @staticmethod
    async def security(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_chat or update.effective_chat.type not in ['group', 'supergroup']:
            return
        chat_id = update.effective_chat.id
        user_id = update.effective_user.id
        if not await is_authorized_in_group(context.bot, chat_id, user_id):
            lang = await _get_lang(user_id)
            await _safe_edit_or_send(
                update, context,
                await _trans('unauthorized', lang, "❌ غير مصرح"),
                parse_mode=None,
            )
            return

        if context.user_data is not None:
            context.user_data['security_chat_id'] = chat_id

        settings = await DB.get_security_settings(chat_id)
        if not isinstance(settings, dict):
            settings = _row_to_dict(settings)
        lang = await _get_lang(user_id)

        if _security_supports_lang():
            text = KeyboardFactory._format_security_text(settings, {}, lang=lang)
        else:
            text = KeyboardFactory._format_security_text(settings)

        kb = KeyboardFactory.build("security", chat_id=chat_id, lang=lang)
        await _safe_edit_or_send(update, context, text,
                                 reply_markup=kb, parse_mode='HTML')

    @staticmethod
    async def panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_chat or update.effective_chat.type not in ['group', 'supergroup']:
            return
        chat_id = update.effective_chat.id
        user_id = update.effective_user.id
        if not await is_authorized_in_group(context.bot, chat_id, user_id):
            lang = await _get_lang(user_id)
            await _safe_edit_or_send(
                update, context,
                await _trans('unauthorized', lang, "❌ غير مصرح"),
                parse_mode=None,
            )
            return
        lang = await _get_lang(user_id)
        kb = KeyboardFactory.build("panel", chat_id=chat_id, lang=lang)
        await _safe_edit_or_send(
            update, context,
            await _trans('group_panel', lang, "📋 لوحة تحكم المجموعة"),
            reply_markup=kb, parse_mode=None,
        )

    @staticmethod
    async def lock(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_chat or update.effective_chat.type not in ['group', 'supergroup']:
            return
        chat_id = update.effective_chat.id
        user_id = update.effective_user.id
        if not await is_authorized_in_group(context.bot, chat_id, user_id):
            return
        await DB.execute(
            "INSERT OR REPLACE INTO chat_locks "
            "(chat_id, locked, locked_at, locked_by) VALUES (?,1,?,?)",
            (chat_id, TimeUtils.sql_iso(), user_id),
        )
        lang = await _get_lang(user_id)
        await _safe_edit_or_send(
            update, context,
            await _trans('group_locked_full', lang, "🔒 تم القفل"),
            parse_mode=None,
        )

    @staticmethod
    async def unlock(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_chat or update.effective_chat.type not in ['group', 'supergroup']:
            return
        chat_id = update.effective_chat.id
        user_id = update.effective_user.id
        if not await is_authorized_in_group(context.bot, chat_id, user_id):
            return
        await DB.execute("DELETE FROM chat_locks WHERE chat_id=?", (chat_id,))
        lang = await _get_lang(user_id)
        await _safe_edit_or_send(
            update, context,
            await _trans('group_unlocked_full', lang, "🔓 تم الفتح"),
            parse_mode=None,
        )

    @staticmethod
    async def register_hidden_owner(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        if user_id != CONFIG.PRIMARY_OWNER_ID:
            return
        if not context.args:
            await _safe_edit_or_send(update, context,
                                     "📝 /register_hidden_owner <user_id>",
                                     parse_mode=None)
            return
        try:
            owner_id = int(context.args[0])
            if owner_id <= 0:
                raise ValueError
        except (ValueError, TypeError):
            await _safe_edit_or_send(update, context,
                                     "⚠️ معرف غير صالح", parse_mode=None)
            return
        chat_id = update.effective_chat.id
        await DB.execute(
            "INSERT OR IGNORE INTO hidden_owner_groups "
            "(chat_id, owner_id, is_hidden) VALUES (?,?,1)",
            (chat_id, owner_id),
        )
        invalidate_auth_cache(chat_id, owner_id)
        await _safe_edit_or_send(
            update, context,
            f"✅ تم تسجيل <code>{owner_id}</code> كمالك مخفي",
            parse_mode='HTML',
        )

    @staticmethod
    async def remove_hidden_owner(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        if user_id != CONFIG.PRIMARY_OWNER_ID:
            return
        if not context.args:
            return
        try:
            owner_id = int(context.args[0])
        except (ValueError, TypeError):
            return
        chat_id = update.effective_chat.id
        await DB.execute("DELETE FROM hidden_owner_groups WHERE chat_id=? AND owner_id=?",
                         (chat_id, owner_id))
        invalidate_auth_cache(chat_id, owner_id)
        await _safe_edit_or_send(update, context,
                                 f"✅ تم إزالة <code>{owner_id}</code>",
                                 parse_mode='HTML')

    @staticmethod
    async def add_hidden_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        chat_id = update.effective_chat.id
        is_owner = user_id == CONFIG.PRIMARY_OWNER_ID
        if not is_owner:
            row = await DB.fetchone(
                "SELECT 1 FROM hidden_owner_groups WHERE chat_id=? AND owner_id=?",
                (chat_id, user_id))
            is_owner = row is not None
        if not is_owner:
            return
        if not context.args:
            return
        try:
            admin_id = int(context.args[0])
            if admin_id <= 0:
                raise ValueError
        except (ValueError, TypeError):
            return
        await DB.add_hidden_admin(chat_id, admin_id, user_id)
        invalidate_auth_cache(chat_id, admin_id)
        await _safe_edit_or_send(
            update, context,
            f"✅ تم إضافة <code>{admin_id}</code> كمشرف مخفي",
            parse_mode='HTML',
        )

    @staticmethod
    async def remove_hidden_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        chat_id = update.effective_chat.id
        is_owner = user_id == CONFIG.PRIMARY_OWNER_ID
        if not is_owner:
            row = await DB.fetchone(
                "SELECT 1 FROM hidden_owner_groups WHERE chat_id=? AND owner_id=?",
                (chat_id, user_id))
            is_owner = row is not None
        if not is_owner:
            return
        if not context.args:
            return
        try:
            admin_id = int(context.args[0])
        except (ValueError, TypeError):
            return
        await DB.execute("DELETE FROM hidden_admins WHERE chat_id=? AND admin_id=?",
                         (chat_id, admin_id))
        invalidate_auth_cache(chat_id, admin_id)
        await _safe_edit_or_send(update, context,
                                 f"✅ تم إزالة <code>{admin_id}</code>",
                                 parse_mode='HTML')

    @staticmethod
    async def list_hidden_admins(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        chat_id = update.effective_chat.id
        is_owner = user_id == CONFIG.PRIMARY_OWNER_ID
        if not is_owner:
            row = await DB.fetchone(
                "SELECT 1 FROM hidden_owner_groups WHERE chat_id=? AND owner_id=?",
                (chat_id, user_id))
            is_owner = row is not None
        if not is_owner:
            return

        owners = await _safe_fetchall(
            "SELECT owner_id FROM hidden_owner_groups WHERE chat_id=?",
            (chat_id,)
        )
        admins = await _safe_fetchall(
            "SELECT admin_id FROM hidden_admins WHERE chat_id=?",
            (chat_id,)
        )
        anonymous_admins = await _safe_fetchall(
            "SELECT anonymous_id, user_id FROM anonymous_admins WHERE chat_id=?",
            (chat_id,)
        )

        text = "👤 <b>المخفيون</b>\n"
        for o in owners:
            o_d = _row_to_dict(o)
            text += f"👑 <code>{o_d.get('owner_id', '?')}</code>\n"
        for a in admins:
            a_d = _row_to_dict(a)
            text += f"🛡️ <code>{a_d.get('admin_id', '?')}</code>\n"
        for a in anonymous_admins:
            a_d = _row_to_dict(a)
            anon_id = a_d.get('anonymous_id')
            if anon_id in _BOT_SENDER_IDS:
                continue
            real = f"<code>{a_d.get('user_id')}</code>" if a_d.get('user_id') else "غير معروف"
            text += f"🕵️ مجهول: <code>{anon_id or '?'}</code> (حقيقي: {real})\n"
        if not (owners or admins or anonymous_admins):
            text = "📭 لا يوجد"
        await _safe_edit_or_send(update, context, text, parse_mode='HTML')

    @staticmethod
    async def syncgroup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_chat or update.effective_chat.type not in ['group', 'supergroup']:
            return

        chat_id = update.effective_chat.id
        chat_name = update.effective_chat.title or "بدون اسم"
        user_id = update.effective_user.id
        is_anon = _is_anonymous_sender(update)

        try:
            perms = await check_bot_permissions(context.bot, chat_id)
            if not perms.get('can_act', False):
                await _safe_edit_or_send(
                    update, context,
                    "❌ <b>البوت لا يملك الصلاحيات الكافية!</b>\n\n"
                    "يجب أن يكون البوت مشرفاً مع صلاحية حذف الرسائل وتقييد الأعضاء.",
                    parse_mode='HTML',
                )
                return
        except Exception as e:
            await _safe_edit_or_send(update, context, f"❌ {escape(str(e)[:50])}",
                                     parse_mode=None)
            return

        try:
            all_admins = await context.bot.get_chat_administrators(chat_id)
        except Exception:
            await _safe_edit_or_send(update, context, "❌ فشل جلب المشرفين",
                                     parse_mode=None)
            return

        creator_id = None
        for admin in all_admins:
            if admin.status == 'creator' and not admin.user.is_bot:
                creator_id = admin.user.id
                break

        is_admin = False
        real_user_id = user_id

        if (update.message and update.message.sender_chat
                and update.message.sender_chat.id == chat_id):
            is_admin = True
            real_user_id = creator_id if creator_id else user_id
        elif is_anon:
            is_admin = True
            real_user_id = creator_id if creator_id else user_id
        else:
            for admin in all_admins:
                if admin.user.id == user_id:
                    is_admin = True
                    real_user_id = admin.user.id
                    break

        if not is_admin:
            await _safe_edit_or_send(
                update, context,
                "❌ <b>أنت لست مشرفاً في هذه المجموعة!</b>",
                parse_mode='HTML',
            )
            return

        try:
            await DB.register_group(
                chat_id, chat_name, creator_id or real_user_id,
                update.effective_chat.username,
            )
        except Exception:
            await _safe_edit_or_send(update, context, "❌ فشل تسجيل المجموعة",
                                     parse_mode=None)
            return

        try:
            if creator_id:
                await DB.execute(
                    "INSERT OR REPLACE INTO hidden_owner_groups "
                    "(chat_id, owner_id, is_hidden) VALUES (?,?,0)",
                    (chat_id, creator_id),
                )
                await DB.execute(
                    "INSERT OR IGNORE INTO user_groups_link (user_id, chat_id) VALUES (?,?)",
                    (creator_id, chat_id),
                )
                invalidate_auth_cache(chat_id, creator_id)

            if real_user_id and real_user_id > 0:
                await DB.execute(
                    "INSERT OR IGNORE INTO user_groups_link (user_id, chat_id) VALUES (?,?)",
                    (real_user_id, chat_id),
                )
                invalidate_auth_cache(chat_id, real_user_id)
        except Exception as e:
            logger.error(f"❌ فشل ربط المستخدم: {e}")

        try:
            admin_ids = [
                a.user.id for a in all_admins
                if a.user and not a.user.is_bot and a.user.id != chat_id
            ]
            admin_count = await DB.sync_group_admins(chat_id, admin_ids)
        except Exception:
            admin_count = 0

        anonymous_ids = []
        user_id_map = {}
        for admin in all_admins:
            if admin.user.is_bot and admin.status == 'administrator':
                anon_id = admin.user.id
                if anon_id in _BOT_SENDER_IDS:
                    continue
                anonymous_ids.append(anon_id)
                row = await DB.fetchone(
                    "SELECT user_id FROM anonymous_admins "
                    "WHERE chat_id=? AND anonymous_id=?",
                    (chat_id, anon_id),
                )
                if row:
                    row_d = _row_to_dict(row)
                    if row_d.get('user_id'):
                        user_id_map[anon_id] = row_d['user_id']

        if anonymous_ids:
            try:
                await DB.sync_anonymous_admins(
                    chat_id, anonymous_ids,
                    added_by=real_user_id, user_id_map=user_id_map,
                )
                for anon_id, real_id in user_id_map.items():
                    if real_id and real_id > 0:
                        await DB.execute(
                            "INSERT OR IGNORE INTO user_groups_link "
                            "(user_id, chat_id) VALUES (?,?)",
                            (real_id, chat_id),
                        )
            except Exception as e:
                logger.error(f"❌ فشل sync_anonymous_admins: {e}")

        _users_to_invalidate: List[int] = []
        try:
            if real_user_id and real_user_id > 0:
                _users_to_invalidate.append(real_user_id)
            if creator_id and creator_id > 0 and creator_id != real_user_id:
                _users_to_invalidate.append(creator_id)
            for _aid, _real_id in user_id_map.items():
                if _real_id and _real_id > 0 and _real_id not in _users_to_invalidate:
                    _users_to_invalidate.append(_real_id)
        except Exception:
            pass

        try:
            invalidated = await _invalidate_user_caches(
                user_ids=_users_to_invalidate,
                chat_id=chat_id,
            )
            logger.info(
                f"✅ syncgroup: أُبطل كاش {invalidated} مستخدم "
                f"بعد إضافة المجموعة {chat_id}"
            )
        except Exception as e:
            logger.warning(f"⚠️ syncgroup invalidate caches: {e}")

        # v7.7.8 FIX-GC-9: إبطال groups_cache أيضاً
        try:
            from cache import groups_cache as _gc
            if _gc is not None:
                if hasattr(_gc, 'invalidate'):
                    result = _gc.invalidate()
                    if asyncio.iscoroutine(result):
                        await result
        except Exception:
            pass
        try:
            from database import internal_cache as _ic
            if _ic is not None:
                for _uid in _users_to_invalidate:
                    if _uid and _uid > 0:
                        try:
                            await _ic.invalidate(f"groups_{_uid}")
                        except Exception:
                            pass
        except Exception:
            pass

        msg = (
            f"🎉 <b>تم تفعيل المجموعة بنجاح!</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📌 <b>المجموعة:</b> {escape(chat_name)}\n"
            f"🆔 <b>المعرف:</b> <code>{chat_id}</code>\n"
        )
        if creator_id:
            msg += f"👑 <b>المالك:</b> <code>{creator_id}</code>\n"
        msg += f"👤 <b>مشرف:</b> <code>{real_user_id}</code>\n"
        msg += f"👥 <b>المشرفون:</b> {admin_count}\n"
        if anonymous_ids:
            msg += f"🕵️ <b>المشرفون المجهولون:</b> {len(anonymous_ids)}\n"
        msg += (
            f"━━━━━━━━━━━━━━━━━━\n"
            f"🛡️ <b>الحماية:</b> مفعّلة\n"
            f"💡 استخدم /security للإعدادات"
        )

        await _send_and_auto_delete(
            context, chat_id=chat_id, text=msg, parse_mode='HTML', delay=10,
        )

    @staticmethod
    async def ban(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await CommandHandlers._moderation_command(update, context, "ban")

    @staticmethod
    async def mute(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await CommandHandlers._moderation_command(update, context, "mute")

    @staticmethod
    async def warn(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await CommandHandlers._moderation_command(update, context, "warn")

    @staticmethod
    async def kick(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await CommandHandlers._moderation_command(update, context, "kick")

    @staticmethod
    async def restrict(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await CommandHandlers._moderation_command(update, context, "restrict")

    @staticmethod
    async def unban(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await CommandHandlers._moderation_command(update, context, "unban")

    @staticmethod
    async def pin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_chat or update.effective_chat.type not in ['group', 'supergroup']:
            return
        chat_id = update.effective_chat.id
        user_id = update.effective_user.id
        if not await is_authorized_in_group(context.bot, chat_id, user_id):
            return
        if update.message and update.message.reply_to_message:
            perms = await check_bot_permissions(context.bot, chat_id)
            if not perms.get('can_pin', False):
                await _safe_edit_or_send(
                    update, context,
                    "❌ البوت لا يملك صلاحية تثبيت الرسائل.",
                    parse_mode=None,
                )
                return
            try:
                await context.bot.pin_chat_message(
                    chat_id, update.message.reply_to_message.message_id)
                await _safe_edit_or_send(update, context,
                                         "📌 تم التثبيت", parse_mode=None)
            except Exception as e:
                logger.error(f"❌ فشل التثبيت: {e}")

    @staticmethod
    async def _moderation_command(update: Update, context: ContextTypes.DEFAULT_TYPE,
                                   action: str) -> None:
        if not update.effective_chat or update.effective_chat.type not in ['group', 'supergroup']:
            return
        chat_id = update.effective_chat.id
        user_id = update.effective_user.id

        if not await is_authorized_in_group(context.bot, chat_id, user_id):
            lang = await _get_lang(user_id)
            await _safe_edit_or_send(
                update, context,
                await _trans('unauthorized', lang, "❌ غير مصرح"),
                parse_mode=None,
            )
            return

        lang = await _get_lang(user_id)

        perms = await check_bot_permissions(context.bot, chat_id)
        if not perms.get('can_act', False):
            await _safe_edit_or_send(
                update, context,
                "❌ البوت لا يملك الصلاحيات الكافية.",
                parse_mode=None,
            )
            return
        args = context.args or []
        if not args:
            usage = await _trans('moderation_usage', lang,
                                 "📝 /{action} معرف_المستخدم [مدة_بالدقائق]")
            try:
                usage = usage.replace("{action}", action)
            except Exception:
                pass
            await _safe_edit_or_send(update, context, usage, parse_mode=None)
            return
        try:
            target = int(args[0])
            if target <= 0:
                raise ValueError
        except (ValueError, TypeError):
            await _safe_edit_or_send(
                update, context,
                await _trans('invalid_id', lang, "❌ معرف غير صالح"),
                parse_mode=None,
            )
            return
        if await is_authorized_in_group(context.bot, chat_id, target):
            await _safe_edit_or_send(
                update, context,
                await _trans('cant_moderate_admin', lang, "❌ لا يمكن معاملة مشرف"),
                parse_mode=None,
            )
            return

        default_durations = {'ban': 0, 'mute': 3600, 'restrict': 1800,
                             'warn': 0, 'kick': 0}
        duration_seconds = default_durations.get(action, 60)
        reason_parts = []
        if len(args) > 1:
            try:
                minutes = int(args[1])
                if minutes > 0:
                    duration_seconds = minutes * 60
                    reason_parts = args[2:]
                else:
                    reason_parts = args[1:]
            except ValueError:
                reason_parts = args[1:]
        reason = " ".join(reason_parts)

        if action == 'unban':
            try:
                await context.bot.unban_chat_member(chat_id, target)
                await DB.remove_penalties_for_user(target, chat_id, penalty_type='ban')
                await _safe_edit_or_send(
                    update, context,
                    await _trans('unbanned_success', lang, "✅ تم إلغاء الحظر"),
                    parse_mode=None,
                )
            except Exception as e:
                await _safe_edit_or_send(
                    update, context, f"❌ {escape(str(e)[:50])}",
                    parse_mode=None,
                )
            return

        success, msg = await apply_penalty(
            context.bot, chat_id, target, action,
            duration_seconds, reason, user_id,
            lang=lang,
        )
        await _safe_edit_or_send(update, context, msg, parse_mode='HTML')
        if success:
            try:
                invalidate_auth_cache(chat_id, target)
            except Exception as e:
                logger.debug(f"invalidate_auth_cache failed: {e}")

    @staticmethod
    async def _get_state_name(user_id: int) -> Optional[str]:
        try:
            state = StateManager.get(user_id)
            if state is None:
                return None
            name = getattr(state, "name", None)
            if name:
                return str(name)
            s = str(state)
            if "." in s:
                return s.split(".", 1)[1]
            return s
        except Exception:
            return None

    @staticmethod
    async def _refresh_admin_commands_safe(
        bot, user_id: int, is_admin: bool
    ) -> None:
        try:
            from bot import refresh_admin_commands
            await refresh_admin_commands(bot, user_id, is_admin)
        except (ImportError, AttributeError):
            pass
        except Exception as e:
            logger.debug(f"refresh_admin_commands: {e}")

    @staticmethod
    async def handle_text(
        update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        if not update.effective_user or not update.message:
            return
        user_id = update.effective_user.id

        state_name = await CommandHandlers._get_state_name(user_id)
        if not state_name or state_name == "NONE":
            return

        text = (update.message.text or "").strip()
        lang = await _get_lang(user_id)

        if text.lower() in ("إلغاء", "الغاء", "cancel", "/cancel"):
            StateManager.clear(user_id)
            try:
                await update.message.reply_text(
                    await _trans('action_cancelled', lang,
                                 "✅ تم إلغاء العملية.")
                )
            except Exception:
                pass
            return

        _MOD_MAP = {
            "WAIT_BAN":      "ban",
            "WAIT_MUTE":     "mute",
            "WAIT_WARN":     "warn",
            "WAIT_KICK":     "kick",
            "WAIT_RESTRICT": "restrict",
            "WAIT_UNBAN":    "unban",
        }
        action = _MOD_MAP.get(state_name)
        if action:
            context.args = text.split()
            StateManager.clear(user_id)
            try:
                await CommandHandlers._moderation_command(
                    update, context, action
                )
            except Exception as e:
                logger.warning(
                    "handle_text/moderation %s: %s", action, e
                )
            return

        if state_name == "WAIT_PIN":
            adv_chat = (context.user_data or {}).get("adv_chat") \
                or (context.user_data or {}).get("pin_chat")
            StateManager.clear(user_id)
            if not adv_chat:
                return
            try:
                msg_id = int(text)
            except (ValueError, TypeError):
                await _safe_edit_or_send(
                    update, context,
                    await _trans('invalid_id', lang, "❌ معرف غير صالح")
                )
                return
            try:
                perms = await check_bot_permissions(
                    context.bot, adv_chat)
                if not perms.get('can_pin', False):
                    await _safe_edit_or_send(
                        update, context,
                        "❌ البوت لا يملك صلاحية تثبيت الرسائل.",
                        parse_mode=None,
                    )
                    return
                await context.bot.pin_chat_message(adv_chat, msg_id)
                await _safe_edit_or_send(
                    update, context,
                    await _trans('pinned_success', lang, "📌 تم التثبيت")
                )
            except Exception as e:
                await _safe_edit_or_send(
                    update, context, f"❌ {str(e)[:100]}"
                )
            return

        _SEC_MAP = {
            "WAIT_MAX_LEN":              "max_message_length",
            "WAIT_SLOW_MODE_SECONDS":    "slow_mode_seconds",
            "WAIT_ANTIFLOOD_MESSAGES":   "antiflood_messages",
            "WAIT_ANTIFLOOD_SECONDS":    "antiflood_seconds",
            "WAIT_NIGHT_START":          "night_mode_start",
            "WAIT_NIGHT_END":            "night_mode_end",
            "WAIT_VIOLATION_STRIKES":    "violation_strikes",
            "WAIT_WELCOME_TEXT":         "welcome_text",
            "WAIT_GOODBYE_TEXT":         "goodbye_text",
        }
        col = _SEC_MAP.get(state_name)
        if col:
            chat_id = (
                (context.user_data or {}).get("security_chat_id")
                or (context.user_data or {}).get("sec_chat")
            )
            await _persist_group_security_text_setting(
                update, context, user_id, lang, chat_id, col, text
            )
            return

        _SCHED_MAP = {
            "WAIT_MIN":      "interval_minutes",
            "WAIT_HOUR":     "interval_hours",
            "WAIT_DAY":      "interval_days",
        }
        sched_col = _SCHED_MAP.get(state_name)
        if sched_col:
            ch_id = (context.user_data or {}).get("schedule_ch") \
                or (context.user_data or {}).get("sched_ch")
            StateManager.clear(user_id)
            if not ch_id:
                return
            try:
                value = int(text)
                if value <= 0:
                    raise ValueError
            except (ValueError, TypeError):
                await _safe_edit_or_send(
                    update, context,
                    await _trans('invalid_number', lang, "❌ قيمة غير صالحة")
                )
                return
            try:
                if hasattr(DB, "is_channel_owner"):
                    owns = await DB.is_channel_owner(user_id, ch_id)
                    if not owns:
                        return
                schedule_updated = await DB.update_schedule(ch_id, **{
                    sched_col: value,
                    "schedule_type": f"interval_{sched_col.split('_')[1]}",
                })
                if not schedule_updated:
                    raise RuntimeError("update_schedule returned false")
                next_publish_updated = await DB.update_next_publish(ch_id)
                if not next_publish_updated:
                    raise RuntimeError("update_next_publish returned false")
                invalidate_publish_channels_cache("text_schedule_updated")
                await _safe_edit_or_send(
                    update, context,
                    await _trans('schedule_saved', lang, "✅ تم الحفظ")
                )
            except Exception as e:
                logger.warning("handle_text/schedule: %s", e, exc_info=True)
                await _safe_edit_or_send(
                    update, context,
                    "⚠️ تعذر إكمال تحديث الجدولة. تحقق من الإعداد ثم أعد المحاولة."
                )
            return

        if state_name == "WAIT_PUB_TIME":
            ch_id = (context.user_data or {}).get("schedule_ch") \
                or (context.user_data or {}).get("sched_ch")
            StateManager.clear(user_id)
            if not ch_id:
                return
            if not re.match(r"^(?:[01]?\d|2[0-3]):[0-5]\d$", text):
                await _safe_edit_or_send(
                    update, context,
                    await _trans('invalid_time_format', lang,
                                 "❌ الصيغة: HH:MM")
                )
                return
            try:
                schedule_updated = await DB.update_schedule(
                    ch_id, publish_time=text,
                    schedule_type="specific_dates",
                )
                if not schedule_updated:
                    raise RuntimeError("update_schedule returned false")
                next_publish_updated = await DB.update_next_publish(ch_id)
                if not next_publish_updated:
                    raise RuntimeError("update_next_publish returned false")
                invalidate_publish_channels_cache("text_publish_time_updated")
                await _safe_edit_or_send(
                    update, context,
                    await _trans('schedule_saved', lang, "✅ تم الحفظ")
                )
            except Exception as e:
                logger.warning("handle_text/pub_time: %s", e, exc_info=True)
                await _safe_edit_or_send(
                    update, context,
                    "⚠️ تعذر إكمال تحديث موعد النشر. تحقق من الوقت ثم أعد المحاولة."
                )
            return

        if state_name == "WAIT_BROADCAST":
            if not CONFIG.is_developer(user_id):
                StateManager.clear(user_id)
                return
            StateManager.clear(user_id)
            try:
                do_broadcast = getattr(CommandHandlers, "_do_broadcast", None)
                if callable(do_broadcast):
                    await do_broadcast(update, context, text)
                else:
                    owner_id = int(getattr(
                        CONFIG, 'PRIMARY_OWNER_ID', 0) or 0)
                    if owner_id:
                        try:
                            await safe_send(
                                context.bot, owner_id,
                                f"📨 <b>بث (fallback غير مُنفَّذ)</b>\n\n"
                                f"{escape(text[:3900])}",
                                parse_mode='HTML',
                            )
                        except Exception as _oe:
                            logger.warning(
                                "handle_text/broadcast owner notify: %s",
                                _oe)
                    await _safe_edit_or_send(
                        update, context,
                        "⚠️ <b>البث لم يُنفَّذ فعلياً</b>\n\n"
                        "دالة <code>_do_broadcast</code> غير متاحة. "
                        "تم إرسال النص للمالك فقط.",
                        parse_mode='HTML',
                    )
            except Exception as e:
                logger.error("handle_text/broadcast: %s", e, exc_info=True)
            return

        if state_name == "WAIT_FORCE":
            if not CONFIG.is_developer(user_id):
                StateManager.clear(user_id)
                return
            StateManager.clear(user_id)
            try:
                if text.lower() in ("none", "off", "تعطيل", "بدون"):
                    await DB.set_setting('force_subscribe_channel', '')
                else:
                    await DB.set_setting(
                        'force_subscribe_channel', text.strip())
                try:
                    _invalidate_force_sub_cache()
                except Exception:
                    pass
                await _safe_edit_or_send(
                    update, context,
                    await _trans('saved_success', lang, "✅ تم الحفظ")
                )
            except Exception as e:
                logger.warning("handle_text/force: %s", e)
            return

        if state_name in ("WAIT_ADMIN_ADD", "WAIT_ADMIN_REM"):
            if not CONFIG.is_developer(user_id):
                StateManager.clear(user_id)
                return
            StateManager.clear(user_id)
            try:
                target = int(text)
                if target <= 0:
                    raise ValueError
            except (ValueError, TypeError):
                await _safe_edit_or_send(
                    update, context,
                    await _trans('invalid_id', lang, "❌ معرف غير صالح")
                )
                return
            try:
                if state_name == "WAIT_ADMIN_ADD":
                    if hasattr(DB, "add_admin"):
                        await DB.add_admin(target, user_id)
                    await CommandHandlers._refresh_admin_commands_safe(
                        context.bot, target, True
                    )
                else:
                    if hasattr(DB, "remove_admin"):
                        await DB.remove_admin(target)
                    await CommandHandlers._refresh_admin_commands_safe(
                        context.bot, target, False
                    )
                await _safe_edit_or_send(
                    update, context,
                    await _trans('saved_success', lang, "✅ تم")
                )
            except Exception as e:
                logger.warning("handle_text/admin: %s", e)
            return

        if state_name == "WAIT_GRANT_FREE":
            if not CONFIG.is_developer(user_id):
                StateManager.clear(user_id)
                return
            StateManager.clear(user_id)
            parts = text.split()
            try:
                target = int(parts[0])
                days = int(parts[1]) if len(parts) > 1 else 30
                if target <= 0 or days <= 0 or days > 365:
                    raise ValueError
            except (ValueError, IndexError, TypeError):
                await _safe_edit_or_send(
                    update, context,
                    "📝 الاستخدام: <code>user_id [days]</code>"
                )
                return
            try:
                plan = await DB.fetchone(
                    "SELECT id FROM plans "
                    "WHERE is_active = 1 "
                    "ORDER BY price DESC LIMIT 1"
                )
                plan_d = _row_to_dict(plan)
                plan_id = plan_d.get('id') if plan_d else None
                if not plan_id:
                    await _safe_edit_or_send(
                        update, context, "❌ لا توجد خطط"
                    )
                    return
                ok = await DB.grant_subscription_days(
                    target, days, plan_id=plan_id, provider='manual'
                )
                if ok:
                    try:
                        await DB.invalidate_subscription_cache(target)
                    except Exception:
                        pass
                    if user_cache is not None:
                        try:
                            await user_cache.invalidate(target)
                        except Exception:
                            pass
                msg = (
                    f"✅ تم منح {days} يوم للمستخدم "
                    f"<code>{target}</code>"
                )
                await _safe_edit_or_send(update, context, msg)
            except Exception as e:
                logger.warning("handle_text/grant_free: %s", e)
            return

        if state_name in ("WAIT_BAN_USER_ID", "WAIT_UNBAN_USER_ID"):
            if not CONFIG.is_developer(user_id):
                StateManager.clear(user_id)
                return
            StateManager.clear(user_id)
            try:
                target = int(text)
                if target <= 0:
                    raise ValueError
            except (ValueError, TypeError):
                await _safe_edit_or_send(
                    update, context,
                    await _trans('invalid_id', lang, "❌ معرف غير صالح")
                )
                return
            try:
                if state_name == "WAIT_BAN_USER_ID":
                    await DB.execute(
                        "UPDATE users SET banned = 1 WHERE user_id = ?",
                        (target,))
                    msg = f"🚫 تم حظر <code>{target}</code>"
                else:
                    await DB.execute(
                        "UPDATE users SET banned = 0 WHERE user_id = ?",
                        (target,))
                    msg = f"✅ تم فك الحظر عن <code>{target}</code>"
                try:
                    from cache import invalidate_user_cache as _iuc
                    await _iuc(target)
                except Exception:
                    pass
                await _safe_edit_or_send(update, context, msg)
            except Exception as e:
                logger.warning("handle_text/ban_user: %s", e)
            return

        if state_name == "WAIT_UPDATE_CH":
            if not CONFIG.is_developer(user_id):
                StateManager.clear(user_id)
                return
            StateManager.clear(user_id)
            try:
                await DB.set_setting('updates_channel', text.strip())
                try:
                    from handlers_callback import (
                        _invalidate_updates_channel_health_cache,
                    )
                    _invalidate_updates_channel_health_cache()
                except Exception:
                    pass
                await _safe_edit_or_send(
                    update, context,
                    await _trans('saved_success', lang, "✅ تم الحفظ")
                )
            except Exception as e:
                logger.warning("handle_text/update_ch: %s", e)
            return

        if state_name == "WAIT_UPDATE":
            if not CONFIG.is_developer(user_id):
                StateManager.clear(user_id)
                return
            StateManager.clear(user_id)
            try:
                updates_ch = await DB.get_updates_channel()
                if not updates_ch:
                    await _safe_edit_or_send(
                        update, context, "❌ لا توجد قناة تحديثات"
                    )
                    return
                await safe_send(
                    context.bot, updates_ch, text, parse_mode='HTML'
                )
                await _safe_edit_or_send(
                    update, context,
                    await _trans('saved_success', lang, "✅ تم النشر")
                )
            except Exception as e:
                logger.warning("handle_text/update: %s", e)
            return

        if state_name == "WAIT_KEYWORD":
            if not CONFIG.is_developer(user_id):
                StateManager.clear(user_id)
                return
            chat_id = (context.user_data or {}).get("auto_chat", -1)
            action_kind = (context.user_data or {}).get(
                "keyword_action", "auto_reply")
            StateManager.clear(user_id)
            try:
                if action_kind == "banned_word":
                    if hasattr(DB, "add_banned_word"):
                        try:
                            await DB.add_banned_word(chat_id, text, user_id)
                        except Exception as _be:
                            logger.debug(
                                "handle_text/keyword banned: %s", _be)
                        try:
                            await invalidate_banned_words_cache_async(chat_id)
                        except Exception as _ce:
                            logger.debug(
                                "handle_text/keyword invalidate cache: %s",
                                _ce)
                    await _safe_edit_or_send(
                        update, context,
                        await _trans('saved_success', lang, "✅ تم")
                    )
                else:
                    try:
                        StateManager.set(
                            user_id, UserState.WAIT_REPLY_RESPONSE)
                    except Exception as _se:
                        logger.debug(
                            "handle_text/keyword set state: %s", _se)
                    if context.user_data is None:
                        context.user_data = {}
                    context.user_data['reply_trigger_pending'] = text
                    context.user_data['reply_chat'] = chat_id
                    context.user_data['auto_chat'] = chat_id
                    await _safe_edit_or_send(
                        update, context,
                        "📝 أرسل الآن نص الرد:",
                    )
            except Exception as e:
                logger.warning("handle_text/keyword: %s", e)
            return

        if state_name == "WAIT_MOOD":
            StateManager.clear(user_id)
            context.args = [text]
            try:
                await CommandHandlers.mood(update, context)
            except Exception as e:
                logger.warning("handle_text/mood: %s", e)
            return

        if state_name == "WAIT_REM_DAYS":
            StateManager.clear(user_id)
            try:
                days = int(text)
                if days < 1 or days > 30:
                    raise ValueError
                if hasattr(DB, "update_reminder_settings"):
                    await DB.update_reminder_settings(
                        user_id, reminder_days_before=days
                    )
                await _safe_edit_or_send(
                    update, context,
                    await _trans('saved_success', lang, "✅ تم")
                )
            except (ValueError, TypeError):
                await _safe_edit_or_send(
                    update, context,
                    "❌ يجب أن يكون بين 1 و 30"
                )
            except Exception as e:
                logger.warning("handle_text/rem_days: %s", e)
            return

        if state_name == "WAIT_REM_LANG":
            StateManager.clear(user_id)
            try:
                lang_val = text.lower()[:8]
                if hasattr(DB, "update_reminder_settings"):
                    await DB.update_reminder_settings(
                        user_id, notification_lang=lang_val
                    )
                await _safe_edit_or_send(
                    update, context,
                    await _trans('saved_success', lang, "✅ تم")
                )
            except Exception as e:
                logger.warning("handle_text/rem_lang: %s", e)
            return

        if state_name.startswith("WAIT_CONTEST_"):
            await CommandHandlers._handle_contest_text(
                update, context, state_name, text, lang
            )
            return

        logger.warning(
            "🚨 handle_text: حالة غير مُعالَجة: %s (user=%s)",
            state_name, user_id
        )
        StateManager.clear(user_id)
        await _safe_edit_or_send(
            update, context,
            f"⚠️ حالة غير مدعومة: <code>{state_name}</code>\n"
            f"تم إلغاء العملية."
        )

    @staticmethod
    async def _handle_contest_text(
        update, context, state_name: str, text: str, lang: str
    ) -> None:
        user_id = update.effective_user.id
        if not CONFIG.is_developer(user_id):
            StateManager.clear(user_id)
            return

        if context.user_data is None:
            context.user_data = {}
        ud = context.user_data

        if not text or not text.strip():
            await _safe_edit_or_send(
                update, context,
                "❌ لا يمكن قبول قيمة فارغة. أرسل نصاً صحيحاً."
            )
            return

        if state_name == "WAIT_CONTEST_TITLE":
            ud['contest_title'] = text[:200]
            StateManager.set(user_id, UserState.WAIT_CONTEST_DESC)
            await _safe_edit_or_send(
                update, context,
                await _trans('contest_desc_prompt', lang,
                             "📝 أرسل وصف المسابقة:")
            )
            return

        if state_name == "WAIT_CONTEST_DESC":
            ud['contest_desc'] = text[:2000]
            StateManager.set(user_id, UserState.WAIT_CONTEST_PRIZE)
            await _safe_edit_or_send(
                update, context,
                await _trans('contest_prize_prompt', lang,
                             "🎁 أرسل الجائزة:")
            )
            return

        if state_name == "WAIT_CONTEST_PRIZE":
            ud['contest_prize'] = text[:200]
            StateManager.set(user_id, UserState.WAIT_CONTEST_DURATION)
            await _safe_edit_or_send(
                update, context,
                await _trans('contest_duration_prompt', lang,
                             "⏱️ أرسل المدة (ساعات):")
            )
            return

        if state_name == "WAIT_CONTEST_DURATION":
            try:
                hours_raw = float(text)
                hours = max(1, int(round(hours_raw)))
                if hours > 24 * 30:
                    raise ValueError
            except (ValueError, TypeError):
                await _safe_edit_or_send(
                    update, context, "❌ قيمة غير صالحة"
                )
                return
            end_dt = TimeUtils.utc_now() + timedelta(hours=hours)
            ud['contest_end_date'] = end_dt.isoformat()
            StateManager.set(user_id, UserState.WAIT_CONTEST_TYPE)
            await _safe_edit_or_send(
                update, context,
                "🎯 اختر النوع:\n"
                "<code>raffle</code> (سحب عشوائي)\n"
                "<code>quiz</code> (سؤال وجواب)"
            )
            return

        if state_name == "WAIT_CONTEST_TYPE":
            ctype = text.lower().strip()
            if ctype not in ("raffle", "quiz"):
                await _safe_edit_or_send(
                    update, context, "❌ raffle أو quiz فقط"
                )
                return
            ud['contest_type'] = ctype
            if ctype == "quiz":
                StateManager.set(user_id, UserState.WAIT_CONTEST_QUESTION)
                await _safe_edit_or_send(
                    update, context, "❓ أرسل السؤال:"
                )
            else:
                await CommandHandlers._finalize_contest(
                    update, context, lang
                )
            return

        if state_name == "WAIT_CONTEST_QUESTION":
            ud['contest_question'] = text[:1000]
            StateManager.set(user_id, UserState.WAIT_CONTEST_CORRECT_ANSWER)
            await _safe_edit_or_send(
                update, context, "✅ أرسل الإجابة الصحيحة:"
            )
            return

        if state_name == "WAIT_CONTEST_CORRECT_ANSWER":
            ud['contest_correct_answer'] = text[:500]
            await CommandHandlers._finalize_contest(
                update, context, lang
            )
            return

    @staticmethod
    async def _finalize_contest(update, context, lang: str) -> None:
        user_id = update.effective_user.id
        if context.user_data is None:
            context.user_data = {}
        ud = context.user_data

        def _cleanup_contest_state() -> None:
            try:
                StateManager.clear(user_id)
            except Exception:
                pass
            try:
                for _k in _CONTEST_UD_KEYS:
                    ud.pop(_k, None)
            except Exception:
                pass

        try:
            kwargs = {
                "creator_id": user_id,
                "title": ud.get('contest_title', ''),
                "description": ud.get('contest_desc', ''),
                "prize": ud.get('contest_prize', ''),
                "end_date": ud.get('contest_end_date', ''),
                "contest_type": ud.get('contest_type', 'raffle'),
            }

            extra = {}
            try:
                sig = inspect.signature(DB.create_contest)
                params = sig.parameters
                if 'question' in params:
                    extra['question'] = ud.get('contest_question', '')
                if 'correct_answer' in params:
                    extra['correct_answer'] = ud.get(
                        'contest_correct_answer', '')
            except (TypeError, ValueError):
                pass

            cid = await DB.create_contest(**kwargs, **extra)

            _cleanup_contest_state()

            if cid:
                await _safe_edit_or_send(
                    update, context,
                    f"✅ تم إنشاء المسابقة <code>#{cid}</code>"
                )
            else:
                await _safe_edit_or_send(
                    update, context,
                    await _trans('contest_create_failed', lang,
                                 "❌ فشل الإنشاء")
                )
        except TypeError as te:
            logger.warning("_finalize_contest TypeError: %s", te)
            try:
                cid = await DB.create_contest(**kwargs)
                _cleanup_contest_state()
                if cid:
                    await _safe_edit_or_send(
                        update, context,
                        f"✅ تم إنشاء المسابقة <code>#{cid}</code>"
                    )
                else:
                    await _safe_edit_or_send(
                        update, context,
                        await _trans('contest_create_failed', lang,
                                     "❌ فشل الإنشاء")
                    )
            except Exception as e2:
                logger.error("_finalize_contest fallback: %s", e2)
                _cleanup_contest_state()
                try:
                    await _safe_edit_or_send(
                        update, context,
                        await _trans('contest_create_failed', lang,
                                     "❌ فشل الإنشاء")
                    )
                except Exception:
                    pass
        except Exception as e:
            logger.error("_finalize_contest: %s", e, exc_info=True)
            _cleanup_contest_state()
            try:
                await _safe_edit_or_send(
                    update, context,
                    await _trans('contest_create_failed', lang,
                                 "❌ فشل الإنشاء")
                )
            except Exception:
                pass

    @staticmethod
    async def set_min_interval(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        if not CONFIG.is_developer(user_id):
            lang = await _get_lang(user_id)
            await _safe_edit_or_send(
                update, context,
                await _trans('unauthorized', lang, "❌ غير مصرح"),
                parse_mode=None,
            )
            return
        args = context.args or []
        if not args:
            await _safe_edit_or_send(
                update, context,
                "📝 /set_min_interval <دقائق>",
                parse_mode=None,
            )
            return
        try:
            val = int(args[0])
            if val < 1:
                await _safe_edit_or_send(
                    update, context,
                    "❌ الحد الأدنى يجب أن يكون 1 دقيقة",
                    parse_mode=None,
                )
                return
            await DB.set_setting('min_publish_interval', str(val))
            await _safe_edit_or_send(
                update, context,
                f"✅ تم تعيين الحد الأدنى إلى {val} دقيقة",
                parse_mode=None,
            )
        except ValueError:
            await _safe_edit_or_send(update, context,
                                     "❌ قيمة غير صالحة", parse_mode=None)

    @staticmethod
    async def grant(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        if not CONFIG.is_developer(user_id):
            lang = await _get_lang(user_id)
            await _safe_edit_or_send(
                update, context,
                await _trans('unauthorized', lang, "❌ غير مصرح"),
                parse_mode=None,
            )
            return
        args = context.args or []
        if len(args) < 2:
            await _safe_edit_or_send(
                update, context,
                "📝 /grant <user_id> <days>",
                parse_mode=None,
            )
            return
        try:
            target_id = int(args[0])
            days = int(args[1])
            if target_id <= 0 or days < 1 or days > 365:
                raise ValueError
        except (ValueError, TypeError):
            await _safe_edit_or_send(update, context,
                                     "❌ قيم غير صالحة", parse_mode=None)
            return
        user_row = await DB.fetchone(
            "SELECT user_id FROM users WHERE user_id=?", (target_id,))
        if not user_row:
            await _safe_edit_or_send(
                update, context,
                "❌ المستخدم غير موجود",
                parse_mode=None,
            )
            return
        plan_row = await DB.fetchone("SELECT id FROM plans WHERE is_gift=1 LIMIT 1")
        if not plan_row:
            plan_row = await DB.fetchone(
                "SELECT id FROM plans WHERE is_active=1 AND is_gift=0 LIMIT 1"
            )
        plan_row_d = _row_to_dict(plan_row)
        plan_id = plan_row_d.get('id') if plan_row_d else None
        if plan_id is None:
            await _safe_edit_or_send(update, context,
                                     "❌ لا توجد خطط", parse_mode=None)
            return
        success = await DB.grant_subscription_days(
            target_id, days, plan_id=plan_id, provider='manual'
        )
        if success:
            try:
                await DB.invalidate_subscription_cache(target_id)
            except Exception:
                pass
            lang = await _get_lang(user_id)
            msg = await _trans('grant_success_with_id', lang,
                               "✅ تم منح {days} يوم للمستخدم <code>{user_id}</code>")
            try:
                msg = msg.format(days=days, user_id=_mask_id(target_id))
            except (KeyError, IndexError):
                pass
            await _safe_edit_or_send(update, context, msg, parse_mode='HTML')
            if user_cache is not None:
                try:
                    await user_cache.invalidate(target_id)
                except Exception:
                    pass

            try:
                _spawn_notify_dev_log(
                    context,
                    f"🎁 <b>منح اشتراك يدوي</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"👤 <b>المستلم:</b> <code>{target_id}</code>\n"
                    f"🛡️ <b>المُنِح:</b> <code>{user_id}</code>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"⏱️ <b>المدة:</b> {days} يوم\n"
                    f"📅 <b>الوقت:</b> {TimeUtils.mecca_iso()}",
                )
            except Exception as e:
                logger.warning(f"spawn notify dev log (grant): {e}", exc_info=True)
        else:
            lang = await _get_lang(user_id)
            await _safe_edit_or_send(
                update, context,
                await _trans('grant_failed', lang, "❌ فشل المنح"),
                parse_mode=None,
            )

    @staticmethod
    async def gift_plans(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        lang = await _get_lang(user_id)
        plans = await DB.get_gift_plans()
        if not plans:
            await _safe_edit_or_send(
                update, context,
                await _trans('no_gift_plans', lang, "📭 لا توجد خطط هدايا"),
                parse_mode=None,
            )
            return
        kb = []
        for plan in plans:
            p_d = _row_to_dict(plan)
            p_id = p_d.get('id')
            p_days = p_d.get('days', '?')
            p_price = p_d.get('price', '?')
            if p_id is None:
                continue
            kb.append([InlineKeyboardButton(
                f"🎁 {p_days} يوم - {p_price} ⭐",
                callback_data=f"buy_gift:{p_id}"
            )])
        back_text = KeyboardFactory.get_text("back", lang) or "🔙"
        kb.append([InlineKeyboardButton(back_text, callback_data=CB.BACK)])
        await _safe_edit_or_send(
            update, context,
            await _trans('gift_plans_text', lang, "💎 اختر خطة هدية:"),
            reply_markup=InlineKeyboardMarkup(kb), parse_mode=None,
        )

    @staticmethod
    async def redeem_gift(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        lang = await _get_lang(user_id)
        args = context.args or []
        if not args:
            await _safe_edit_or_send(
                update, context,
                await _trans('send_code', lang,
                             "📝 أرسل الكود: /redeem_gift <الكود>"),
                parse_mode=None,
            )
            return
        code = args[0].strip()
        if len(code) < 4 or len(code) > 50:
            await _safe_edit_or_send(
                update, context,
                await _trans('invalid_code', lang, "❌ كود غير صالح"),
                parse_mode=None,
            )
            return
        result = await DB.redeem_gift_code(user_id, code)
        if isinstance(result, tuple):
            success, days = result
        else:
            success, days = (bool(result), 0)

        try:
            days_int = int(days)
        except (TypeError, ValueError):
            days_int = 0

        if success and days_int > 0:
            try:
                await DB.invalidate_subscription_cache(user_id)
            except Exception:
                pass
            msg = await _trans('gift_redeemed', lang,
                               "🎉 تم تفعيل اشتراك {days} يوم")
            try:
                msg = msg.format(days=days_int)
            except (KeyError, IndexError):
                pass
            await _safe_edit_or_send(update, context, msg, parse_mode=None)
            if user_cache is not None:
                try:
                    await user_cache.invalidate(user_id)
                except Exception:
                    pass

            try:
                uname = update.effective_user.username or ""
                fname = update.effective_user.first_name or ""
                username_display = f"@{uname}" if uname else "❌ لا يوجد"
                _spawn_notify_dev_log(
                    context,
                    f"🎁 <b>استخدام كود هدية</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"👤 <b>الاسم:</b> {escape(str(fname or '—'))}\n"
                    f"🔗 <b>المعرف:</b> {escape(username_display)}\n"
                    f"🆔 <b>الرقم التعريفي:</b> <code>{user_id}</code>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"🎟️ <b>الكود:</b> <code>{escape(code)}</code>\n"
                    f"⏱️ <b>المدة المُمنوحة:</b> {days_int} يوم\n"
                    f"📅 <b>الوقت:</b> {TimeUtils.mecca_iso()}",
                )
            except Exception as e:
                logger.warning(f"spawn notify dev log (gift): {e}", exc_info=True)

        elif success and days_int == 0:
            try:
                await DB.invalidate_subscription_cache(user_id)
            except Exception:
                pass
            msg = await _trans('gift_redeemed_no_days', lang,
                               "✅ تم قبول الكود (بدون أيام مضافة)")
            await _safe_edit_or_send(update, context, msg, parse_mode=None)
            if user_cache is not None:
                try:
                    await user_cache.invalidate(user_id)
                except Exception:
                    pass

            logger.info(
                f"redeem_gift: (True, 0) — user={user_id}, code={code[:6]}..."
            )
            try:
                _spawn_notify_dev_log(
                    context,
                    f"⚠️ <b>redeem_gift: (True, 0)</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"👤 <b>المستخدم:</b> <code>{user_id}</code>\n"
                    f"🎟️ <b>الكود:</b> <code>{escape(code)}</code>\n"
                    f"📅 <b>الوقت:</b> {TimeUtils.mecca_iso()}\n"
                    f"<i>يستحق التحقيق — نجاح بدون أيام</i>",
                )
            except Exception as e:
                logger.warning(f"spawn notify dev log (gift 0): {e}", exc_info=True)

        elif not success and days_int == -1:
            await _safe_edit_or_send(
                update, context,
                await _trans('own_code', lang, "❌ لا يمكنك استخدام كودك الخاص"),
                parse_mode=None,
            )
        else:
            await _safe_edit_or_send(
                update, context,
                await _trans('invalid_code', lang, "❌ كود غير صالح"),
                parse_mode=None,
            )

    @staticmethod
    async def db_diag(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        if not CONFIG.is_developer(user_id):
            return

        target_chat = _resolve_target_id(update, context, prefer_chat=True)
        if target_chat is None:
            return

        ok = await _safe_edit_or_send(
            update, context,
            "⏳ <b>جاري التشخيص...</b>\n\n"
            "<i>قد يستغرق 5-10 ثواني</i>",
            parse_mode='HTML',
        )
        if not ok:
            logger.warning(
                f"db_diag: initial message failed (user={user_id}), "
                f"continuing anyway"
            )

        try:
            import db_diagnostics as _db_diagnostics
            diagnose_db_split = getattr(
                _db_diagnostics, "diagnose_db_split", None
            )
            diagnose_db = getattr(_db_diagnostics, "diagnose_db", None)
            from diagnostic_runner import (
                DiagnosticBusyError, run_bounded_diagnostic,
            )
            if not callable(diagnose_db):
                raise ImportError("diagnose_db is unavailable")
        except ImportError:
            await _safe_send_message(
                context.bot, target_chat,
                "❌ ملف التشخيص أو مشغّل التشخيص غير متاح.",
                parse_mode='HTML',
            )
            return

        async def _run_split_or_fallback():
            if callable(diagnose_db_split):
                try:
                    parts = await diagnose_db_split()
                    return ("split", parts)
                except Exception as split_error:
                    logger.error(
                        "db_diag split failed; using legacy report: %s",
                        split_error, exc_info=True,
                    )
            return ("legacy", await diagnose_db())

        try:
            report_kind, report = await run_bounded_diagnostic(
                "db-diag", _run_split_or_fallback, timeout=25.0,
            )
        except (DiagnosticBusyError, asyncio.TimeoutError) as exc:
            logger.warning("db_diag rejected or timed out: %s", exc)
            await _safe_send_message(
                context.bot, target_chat,
                "⏳ يوجد فحص قاعدة بيانات آخر قيد التنفيذ، أو تجاوز الفحص المهلة. "
                "لم يبدأ فحص متزامن جديد؛ حاول لاحقاً.",
            )
            return
        except Exception as exc:
            logger.error("db_diag: %s", exc, exc_info=True)
            await _safe_send_message(
                context.bot, target_chat,
                f"❌ فشل التشخيص: <code>{escape(str(exc)[:200])}</code>",
                parse_mode='HTML',
            )
            return

        if report_kind == "split":
            if not report:
                await _safe_send_message(
                    context.bot, target_chat,
                    "⚠️ التقرير فارغ.",
                )
                return

            merged = "\n\n".join(report)
            sent = await _send_long_report(
                context, target_chat, merged,
                parse_mode='HTML',
                limit=TELEGRAM_MESSAGE_LIMIT,
                split_delay=DB_DIAG_SPLIT_DELAY,
            )
            if sent == 0:
                await _safe_send_message(
                    context.bot, target_chat,
                    "⚠️ فشل إرسال التقرير.",
                )
            logger.info("✅ db_diag split: أُرسِلت %s أجزاء", sent)
            return


        try:
            sent = await _send_long_report(
                context, target_chat, report,
                parse_mode='HTML',
                limit=TELEGRAM_MESSAGE_LIMIT,
                split_delay=DB_DIAG_SPLIT_DELAY,
            )
            if sent == 0:
                await _safe_send_message(
                    context.bot, target_chat,
                    "⚠️ فشل إرسال التقرير.",
                )
        except Exception as e:
            logger.error(f"db_diag send: {e}", exc_info=True)
            await _safe_send_message(
                context.bot, target_chat,
                f"❌ فشل الإرسال: <code>{escape(str(e)[:150])}</code>",
                parse_mode='HTML',
            )

    @staticmethod
    async def db_vacuum(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        if not CONFIG.is_developer(user_id):
            return

        target_chat = _resolve_target_id(update, context, prefer_chat=True)
        if target_chat is None:
            return

        ok = await _safe_edit_or_send(
            update, context,
            "⏳ <b>جاري تنظيف قاعدة البيانات...</b>\n\n"
            "<i>قد يستغرق 30-60 ثانية. البوت سيبقى مستجيباً.</i>",
            parse_mode='HTML',
        )
        if not ok:
            logger.warning(
                f"db_vacuum: initial message failed (user={user_id}), "
                f"continuing anyway"
            )

        try:
            from db_diagnostics import vacuum_analyze_tables
        except ImportError:
            await _safe_send_message(
                context.bot, target_chat,
                "❌ ملف <code>db_diagnostics.py</code> غير موجود",
                parse_mode='HTML',
            )
            return

        try:
            result = await vacuum_analyze_tables()
        except Exception as e:
            logger.error(f"db_vacuum: {e}", exc_info=True)
            await _safe_send_message(
                context.bot, target_chat,
                f"❌ فشل التنظيف: <code>{escape(str(e)[:200])}</code>",
                parse_mode='HTML',
            )
            return

        await _send_long_report(
            context, target_chat, result,
            parse_mode='HTML',
            limit=TELEGRAM_MESSAGE_LIMIT,
            split_delay=DB_DIAG_SPLIT_DELAY,
        )


__all__ = [
    'CommandHandlers',
    '_notify_dev_log',
    '_spawn_notify_dev_log',
    '_safe_send_message',
    '_safe_edit_or_send',
    '_invalidate_force_sub_cache',
    '_invalidate_user_caches',
    '_invalidate_groups_caches',
    '_trans',
    '_get_lang',
    '_check_force_sub_via_ud',
    '_Timed',
    'user_cache',
]


# ═══════════════════════════════════════════════════════════════════
# LOAD BEACON
# ═══════════════════════════════════════════════════════════════════
try:
    logger.info(
        "📋 handlers_command.py v7.7.10 "
        "INTEGRATION-ALIGNED loaded | "
        "ALIGN-1=bot-v5.6.32+analytics-v1.3.2+db_diag-v7.2.20 | "
        "AUDIT-1=13-points-clean | "
        "FIX-GC-10=groups_count-via-count_user_groups | "
        "FIX-GC-9=groups_count-via-get_user_groups | "
        "FIX-GC-2=syncgroup-invalidate-user-cache | "
        "FIX-GC-3=unified-invalidator | "
        "FIX-GC-5=renamed-to-_invalidate_user_caches | "
        "FIX-GC-6=alias-_invalidate_groups_caches | "
        "FIX-GC-7=protected-imports | "
        "FIX-GC-8=beacon-update | "
        "FIX-10=invalidate-banned-words-imported | "
        "FIX-11=contest-ud-cleanup-all-paths | "
        "FIX-12=timedelta-top-import | "
        "FIX-13=contest-empty-text-reject | "
        "FIX-1=cancel-no-none | "
        "FIX-2=args-split | "
        "FIX-3=contest-sig-check | "
        "FIX-4=contest-type-strict | "
        "FIX-5=pin-perms-check | "
        "FIX-6=broadcast-honest-fail | "
        "FIX-7=keyword-kind-split | "
        "FIX-8=contest-duration-float | "
        "Timing=✅(start) | ForceSubUD=✅(TTL=%ds) | "
        "ForceChCache=✅(%ds) | Timed=✅ | "
        "GroupsCount=via-count_user_groups | "
        "user_cache_import=%s | "
        "async_invalidator=%s",
        _FORCE_SUB_UD_TTL,
        _FORCE_CHANNEL_CACHE_TTL,
        "yes" if user_cache is not None else "no",
        "yes" if _invalidate_user_cache_async is not None else "no",
    )
except Exception:
    pass